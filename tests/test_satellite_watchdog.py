"""Tests for the satellite watchdog, against a fake satellite peripheral API."""

import asyncio
import importlib.util
import json
import wave
from pathlib import Path

from websockets.asyncio.server import serve

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "satellite-watchdog.py"
spec = importlib.util.spec_from_file_location("satellite_watchdog", SCRIPT)
watchdog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watchdog)


def unanswered(events, response_seconds=0.2, wait=0.6):
    """Send events to a watcher from a fake satellite; return how many times it gave up on a reply."""
    calls = []

    async def go():
        async def satellite(ws):
            await ws.send(json.dumps({"event": "snapshot", "data": {"ha_connected": True}}))
            for event in events:
                await ws.send(json.dumps({"event": event, "data": {}}))
                await asyncio.sleep(0.05)
            await asyncio.sleep(wait)

        async def no_response():
            calls.append(1)

        async with serve(satellite, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            watcher = asyncio.create_task(
                watchdog.watch_responses(no_response, f"ws://127.0.0.1:{port}", response_seconds, reconnect_seconds=10)
            )
            await asyncio.sleep(wait)
            watcher.cancel()

    asyncio.run(go())
    return len(calls)


def test_wake_word_with_no_reply_is_noticed():
    assert unanswered(["wake_word_detected", "listening"]) == 1


def test_wake_word_with_a_transcript_is_fine():
    assert unanswered(["wake_word_detected", "listening", "stt_text", "thinking"]) == 0


def test_wake_word_with_an_error_is_fine():
    assert unanswered(["wake_word_detected", "listening", "pipeline_error", "idle"]) == 0


def test_no_wake_word_no_alarm():
    assert unanswered(["volume_changed", "idle"]) == 0


def test_ha_address():
    assert watchdog.ha_address("http://homeassistant.local:8123") == ("homeassistant.local", 8123)
    assert watchdog.ha_address("https://ha.example") == ("ha.example", 443)
    assert watchdog.ha_address("") is None
    assert watchdog.ha_address(None) is None


def test_ha_reachable():
    async def go():
        server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        up = await watchdog.ha_reachable(("127.0.0.1", port))
        server.close()
        await server.wait_closed()
        down = await watchdog.ha_reachable(("127.0.0.1", port), timeout=2)
        return up, down

    assert asyncio.run(go()) == (True, False)
    assert asyncio.run(watchdog.ha_reachable(None)) is True


def test_tone_is_a_short_wav(tmp_path):
    path = tmp_path / "tone.wav"
    watchdog.write_tone(path)
    with wave.open(str(path)) as tone:
        assert 0.5 < tone.getnframes() / tone.getframerate() < 1.0


ROUTES_HEADER = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"


def test_has_network(tmp_path):
    routes = tmp_path / "route"
    routes.write_text(
        ROUTES_HEADER
        + "wlP1p1s0\t00000000\t0101A8C0\t0003\t0\t0\t600\t00000000\t0\t0\t0\n"
        + "wlP1p1s0\t0001A8C0\t00000000\t0001\t0\t0\t600\t00FFFFFF\t0\t0\t0\n"
    )
    assert watchdog.has_network(routes) is True

    # Wi-Fi lost: only a local bridge route is left.
    routes.write_text(ROUTES_HEADER + "docker0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n")
    assert watchdog.has_network(routes) is False

    assert watchdog.has_network(tmp_path / "missing") is True


class Done(Exception):
    pass


def restarts(network_states, satellite_up=True):
    """Run check_connection over a sequence of network states; return how many restarts it asked for."""
    calls = []
    states = iter(network_states)

    def network():
        try:
            return next(states)
        except StopIteration:
            raise Done from None

    async def satellite_connected():
        return satellite_up

    async def go():
        try:
            await watchdog.check_connection(
                None, check_seconds=0, network=network,
                satellite_connected=satellite_connected, restart=lambda: calls.append(1),
            )
        except Done:
            pass

    asyncio.run(go())
    return len(calls)


def test_no_restarts_while_offline():
    # The satellite is disconnected the whole time, but the board has no network.
    assert restarts([False] * 10, satellite_up=False) == 0


def test_one_restart_when_the_network_returns():
    assert restarts([True, False, False, False, True, True, True]) == 1


def test_disconnected_satellite_is_restarted_with_network():
    assert restarts([True] * 3, satellite_up=False) == 1
