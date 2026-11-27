"""Restart the satellite when it stays disconnected from Home Assistant.

linux-voice-assistant can be left believing it is disconnected after Home
Assistant drops and reopens its connection: the socket is up again, but wake
words are ignored until the process restarts. This asks the satellite's local
peripheral API (ws://127.0.0.1:6055) for its state once a minute and restarts
va-satellite after several minutes in a row of "not connected". While Home
Assistant itself is down this restarts the satellite at that pace too, which is
harmless: it waits for the network and reconnects when Home Assistant is back.
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess

import websockets

URL = "ws://127.0.0.1:6055"
CHECK_SECONDS = 60
RESTART_AFTER = 3  # consecutive failed checks

log = logging.getLogger("watchdog")


async def connected() -> bool:
    try:
        async with websockets.connect(URL, open_timeout=5) as ws:
            while True:
                message = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if message.get("event") == "snapshot":
                    return bool(message["data"].get("ha_connected"))
    except Exception as exc:  # satellite starting, restarting or stopped
        log.debug("Satellite not reachable: %s", exc)
        return False


async def main() -> None:
    failures = 0
    while True:
        await asyncio.sleep(CHECK_SECONDS)
        if await connected():
            if failures:
                log.info("Satellite is connected to Home Assistant again")
            failures = 0
            continue
        failures += 1
        log.info("Satellite is not connected to Home Assistant (%d of %d)", failures, RESTART_AFTER)
        if failures >= RESTART_AFTER:
            log.warning("Restarting va-satellite")
            subprocess.run(["systemctl", "--user", "restart", "va-satellite"], check=False)
            failures = 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    asyncio.run(main())
