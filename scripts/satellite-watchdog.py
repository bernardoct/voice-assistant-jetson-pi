"""Restart the satellite when its connection to Home Assistant is gone.

It catches two ways the satellite fails without noticing:

- linux-voice-assistant can be left believing it is disconnected after Home
  Assistant drops and reopens its connection: the socket is up again, but wake
  words are ignored until the process restarts.
- When the network drops (the router restarting, Wi-Fi lost), the satellite
  can go on believing it is connected: nothing is sent while it is idle, so the
  dead connection goes unnoticed. A wake word then plays the chime and streams
  the command into the dead connection, and since no reply ever comes the
  satellite ignores every later wake word until it restarts.

Once a minute this asks the satellite's local peripheral API
(ws://127.0.0.1:6055) whether it is connected, and checks that Home Assistant
(HA_URL) accepts a TCP connection. After several minutes in a row of either
failing it restarts va-satellite. While Home Assistant itself is down this
restarts the satellite at that pace too, which is harmless: it waits for the
network and reconnects when Home Assistant is back.

While the board itself has no network (no default route, as when Wi-Fi is
lost), restarting cannot help, so it does not; once the network is back it
restarts the satellite once, since its old connection did not survive.

It also follows the satellite's events. When a wake word gets nothing back
from Home Assistant within RESPONSE_SECONDS (no transcript, error or end of the
run), it plays a short falling tone, so the command is known not to have gone
through, and restarts the satellite at once.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import struct
import subprocess
import wave
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import urlsplit

import websockets

URL = "ws://127.0.0.1:6055"
CHECK_SECONDS = 60
RESTART_AFTER = 3  # consecutive failed checks
RESPONSE_SECONDS = 30  # Home Assistant stops listening after 15 s of no speech
RECONNECT_SECONDS = 5
TONE = Path(__file__).resolve().parent.parent / "state" / "no-response.wav"
ROUTE_FILE = Path("/proc/net/route")

# Events that only come from Home Assistant's side of a run (or end it), so any
# of them after a wake word means the connection works. "listening" does not
# count: the satellite sends it itself once the chime has played.
RESPONSE_EVENTS = {
    "stt_text",
    "thinking",
    "tts_text",
    "tts_speaking",
    "tts_finished",
    "pipeline_error",
    "idle",
    "disconnected",
    "muted",
}

log = logging.getLogger("watchdog")


def ha_address(url: str | None) -> tuple[str, int] | None:
    """Host and port of HA_URL, or None if it is not set."""
    if not url:
        return None
    parts = urlsplit(url)
    if not parts.hostname:
        return None
    return parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


def has_network(route_file: Path = ROUTE_FILE) -> bool:
    """Whether the board has a default route, which it loses when Wi-Fi drops."""
    try:
        lines = route_file.read_text().splitlines()[1:]
    except OSError:
        return True  # cannot tell, so do not hold back restarts
    for line in lines:
        fields = line.split()
        # Destination 0.0.0.0, with the route up (RTF_UP).
        if len(fields) > 3 and fields[1] == "00000000" and int(fields[3], 16) & 0x1:
            return True
    return False


async def ha_reachable(address: tuple[str, int] | None, timeout: float = 5) -> bool:
    if address is None:
        return True  # nothing to check against
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(*address), timeout)
    except (OSError, asyncio.TimeoutError) as exc:
        log.debug("Home Assistant not reachable: %s", exc)
        return False
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    return True


async def connected(url: str = URL) -> bool:
    try:
        async with websockets.connect(url, open_timeout=5) as ws:
            while True:
                message = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if message.get("event") == "snapshot":
                    return bool(message["data"].get("ha_connected"))
    except Exception as exc:  # satellite starting, restarting or stopped
        log.debug("Satellite not reachable: %s", exc)
        return False


async def watch_responses(
    on_no_response: Callable[[], Awaitable[None]],
    url: str = URL,
    response_seconds: float = RESPONSE_SECONDS,
    reconnect_seconds: float = RECONNECT_SECONDS,
) -> None:
    """Follow the satellite's events; await on_no_response() when a wake word goes unanswered."""
    loop = asyncio.get_running_loop()
    while True:
        try:
            async with websockets.connect(url, open_timeout=5) as ws:
                deadline: float | None = None
                while True:
                    timeout = None if deadline is None else max(0.0, deadline - loop.time())
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout)
                    except asyncio.TimeoutError:
                        deadline = None
                        await on_no_response()
                        continue
                    event = json.loads(raw).get("event")
                    if event == "wake_word_detected":
                        deadline = loop.time() + response_seconds
                    elif event in RESPONSE_EVENTS:
                        deadline = None
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # satellite starting, restarting or stopped
            log.debug("Not following satellite events: %s", exc)
        await asyncio.sleep(reconnect_seconds)


def write_tone(path: Path) -> None:
    """A short falling two-note tone, after a little silence so a Bluetooth speaker can wake."""
    rate = 22050
    samples: list[int] = [0] * int(rate * 0.3)
    for frequency in (660, 440):
        length = int(rate * 0.18)
        for i in range(length):
            fade = min(1.0, i / (rate * 0.01), (length - i) / (rate * 0.02))
            samples.append(int(0.4 * 32767 * fade * math.sin(2 * math.pi * frequency * i / rate)))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(struct.pack(f"<{len(samples)}h", *samples))


def restart_satellite() -> None:
    log.warning("Restarting va-satellite")
    subprocess.run(["systemctl", "--user", "restart", "va-satellite"], check=False)


async def no_response() -> None:
    log.warning("A wake word got no response from Home Assistant in %d s", RESPONSE_SECONDS)
    # PulseAudio's default output, which va-speaker keeps on the Bluetooth speaker.
    await asyncio.to_thread(subprocess.run, ["paplay", str(TONE)], check=False, timeout=10)
    # With no network, check_connection restarts the satellite once it is back.
    if has_network():
        await asyncio.to_thread(restart_satellite)


async def check_connection(
    address: tuple[str, int] | None,
    check_seconds: float = CHECK_SECONDS,
    network: Callable[[], bool] = has_network,
    satellite_connected: Callable[[], Awaitable[bool]] = connected,
    restart: Callable[[], None] = restart_satellite,
) -> None:
    failures = 0
    offline = False
    while True:
        await asyncio.sleep(check_seconds)
        if not network():
            if not offline:
                log.warning("The board has no network; not restarting the satellite until it is back")
                offline = True
            failures = 0
            continue
        if offline:
            # The satellite's connection to Home Assistant did not survive the
            # outage, even if the satellite still believes it did.
            log.info("The network is back; restarting the satellite")
            offline = False
            await asyncio.to_thread(restart)
            continue
        if not await satellite_connected():
            problem = "Satellite is not connected to Home Assistant"
        elif not await ha_reachable(address):
            problem = "Satellite reports a connection, but Home Assistant is not reachable"
        else:
            if failures:
                log.info("Satellite is connected to Home Assistant again")
            failures = 0
            continue
        failures += 1
        log.info("%s (%d of %d)", problem, failures, RESTART_AFTER)
        if failures >= RESTART_AFTER:
            await asyncio.to_thread(restart)
            failures = 0


async def main() -> None:
    write_tone(TONE)
    address = ha_address(os.environ.get("HA_URL"))
    if address is None:
        log.warning("HA_URL is not set; only the satellite's own connection state is checked")
    await asyncio.gather(check_connection(address), watch_responses(no_response))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    asyncio.run(main())
