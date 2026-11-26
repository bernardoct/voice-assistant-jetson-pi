#!/usr/bin/env python3
"""Send a typed question through the Home Assistant voice pipeline and time it.

    .venv/bin/python scripts/ask.py "is the table lamp on"

Skips the microphone and speech-to-text, so it isolates the intent/LLM and
text-to-speech stages. Reads HA_URL and HA_TOKEN from .env.
"""

import argparse
import asyncio
import json
import time
from pathlib import Path

import websockets

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def load_env() -> dict:
    env = {}
    for line in ENV_FILE.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
    return env


async def ask(text: str, pipeline_name: str, speak: bool) -> None:
    env = load_env()
    url = env["HA_URL"].replace("http", "ws", 1) + "/api/websocket"
    async with websockets.connect(url, max_size=None) as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "auth", "access_token": env["HA_TOKEN"]}))
        await ws.recv()

        await ws.send(json.dumps({"id": 1, "type": "assist_pipeline/pipeline/list"}))
        pipelines = json.loads(await ws.recv())["result"]["pipelines"]
        pipeline = next((p for p in pipelines if p["name"] == pipeline_name), None)
        if pipeline is None:
            raise SystemExit(f"No pipeline named {pipeline_name!r}")

        start = time.monotonic()
        await ws.send(
            json.dumps(
                {
                    "id": 2,
                    "type": "assist_pipeline/run",
                    "start_stage": "intent",
                    "end_stage": "tts" if speak else "intent",
                    "input": {"text": text},
                    "pipeline": pipeline["id"],
                }
            )
        )
        first_delta = None
        while True:
            message = json.loads(await ws.recv())
            if message.get("type") == "result" and not message.get("success"):
                raise SystemExit(f"Pipeline refused: {message.get('error')}")
            if message.get("type") != "event":
                continue
            event = message["event"]
            elapsed = time.monotonic() - start
            kind, data = event["type"], event.get("data") or {}
            if kind == "intent-progress":
                delta = data.get("chat_log_delta") or {}
                if delta.get("tool_calls"):
                    for call in delta["tool_calls"]:
                        print(f"[{elapsed:5.2f}s] tool call: {call.get('tool_name')} {call.get('tool_args')}")
                if delta.get("content") and first_delta is None:
                    first_delta = elapsed
                    print(f"[{elapsed:5.2f}s] first words of the reply")
            elif kind == "intent-end":
                output = data.get("intent_output", {})
                response = output.get("response", {})
                speech = response.get("speech", {}).get("plain", {}).get("speech")
                print(f"[{elapsed:5.2f}s] reply: {speech!r}" if speech else f"[{elapsed:5.2f}s] done, nothing spoken")
            elif kind == "tts-end":
                print(f"[{elapsed:5.2f}s] speech audio ready: {data.get('tts_output', {}).get('url')}")
            elif kind == "error":
                print(f"[{elapsed:5.2f}s] ERROR {data.get('code')}: {data.get('message')}")
            elif kind == "run-end":
                break


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("text")
    parser.add_argument("--pipeline", default="Jetson Voice")
    parser.add_argument("--no-tts", action="store_true", help="stop after the reply text")
    args = parser.parse_args()
    asyncio.run(ask(args.text, args.pipeline, not args.no_tts))
