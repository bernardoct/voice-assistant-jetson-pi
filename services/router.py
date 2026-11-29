#!/usr/bin/env python3
"""Command router: an OpenAI-compatible endpoint that Home Assistant talks to
instead of talking to the LLM directly.

Each new utterance is triaged in order, stopping at the first stage that
handles it:

  1. list     - "add milk, eggs and bread to the shopping list": each item is
                added separately (Home Assistant would add them as one).
     direct   - commands.py parses it and matches the device by name; the
                device is switched through Home Assistant's API and the reply
                is empty, so nothing is spoken.
     sensor   - a room's temperature and/or humidity, read from its sensors.
  2. builtin  - Home Assistant's own sentence matcher (media, lists, state
                questions, ...). Successful device actions are also silent.
  3. llm      - everything else is forwarded unchanged to llama-server.

Only entities exposed to Assist in Home Assistant are ever matched by name. The
shopping list is fixed (SHOPPING_LIST); Home Assistant's own sentences can
already add to it.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import time
import uuid

import httpx
import uvicorn
import websockets
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from commands import (
    BRIGHTNESS_STEP_PCT,
    Entity,
    Resolution,
    describe_reading,
    parse,
    parse_list_add,
    parse_reading,
    resolve,
    sensors_for,
)

_LOGGER = logging.getLogger("router")

REFRESH_SECONDS = 60
BUILTIN_AGENT = "conversation.home_assistant"
SHOPPING_LIST = "todo.shopping_list"


class Home:
    """Cached view of the entities exposed to Assist, refreshed periodically."""

    def __init__(self, url: str, token: str, satellite_name: str) -> None:
        self._ws_url = url.replace("http", "ws", 1) + "/api/websocket"
        self._token = token
        self._satellite_name = satellite_name
        self.entities: list[Entity] = []
        self.areas: list[str] = []
        self.default_area: str | None = None
        self.loaded = False

    async def _fetch(self) -> None:
        async with websockets.connect(self._ws_url, max_size=None) as ws:
            await ws.recv()
            await ws.send(json.dumps({"type": "auth", "access_token": self._token}))
            if json.loads(await ws.recv()).get("type") != "auth_ok":
                raise RuntimeError("Home Assistant rejected the token")

            counter = 0

            async def call(**message):
                nonlocal counter
                counter += 1
                await ws.send(json.dumps({"id": counter, **message}))
                while True:
                    reply = json.loads(await ws.recv())
                    if reply.get("id") == counter:
                        if not reply.get("success"):
                            raise RuntimeError(f"{message['type']}: {reply.get('error')}")
                        return reply["result"]

            exposed = await call(type="homeassistant/expose_entity/list")
            exposed_ids = sorted(
                entity_id
                for entity_id, assistants in exposed["exposed_entities"].items()
                if assistants.get("conversation")
            )
            areas = {a["area_id"]: a["name"] for a in await call(type="config/area_registry/list")}
            devices = {d["id"]: d for d in await call(type="config/device_registry/list")}
            states = {s["entity_id"]: s for s in await call(type="get_states")}
            # The bulk registry listing omits aliases; this one has them.
            registry = await call(type="config/entity_registry/get_entries", entity_ids=exposed_ids)

        entities = []
        for entity_id in exposed_ids:
            state, entry = states.get(entity_id), registry.get(entity_id) or {}
            if state is None or entry.get("disabled_by"):
                continue  # exposed but no longer backed by a device
            device = devices.get(entry.get("device_id") or "", {})
            area_id = entry.get("area_id") or device.get("area_id")
            name = state["attributes"].get("friendly_name") or entry.get("name") or entity_id
            aliases = tuple(a for a in (entry.get("aliases") or []) if isinstance(a, str))
            can_switch = True
            if entity_id.startswith("media_player."):
                # MediaPlayerEntityFeature.TURN_ON | TURN_OFF; a Sonos has neither.
                can_switch = bool(state["attributes"].get("supported_features", 0) & (128 | 256))
            entities.append(
                Entity(
                    entity_id,
                    name,
                    areas.get(area_id),
                    aliases,
                    state["state"] != "unavailable",
                    can_switch,
                    state["attributes"].get("device_class"),
                )
            )

        satellite = next(
            (d for d in devices.values() if (d.get("name_by_user") or d.get("name")) == self._satellite_name),
            None,
        )
        self.entities = entities
        self.areas = list(areas.values())
        self.default_area = areas.get(satellite.get("area_id")) if satellite else None
        if not self.loaded:
            _LOGGER.info(
                "Loaded %d exposed entities in %d areas; satellite area: %s",
                len(entities), len(areas), self.default_area or "not set",
            )  # fmt: skip
        self.loaded = True

    async def keep_fresh(self) -> None:
        while True:
            try:
                await self._fetch()
            except Exception as err:  # keep serving the last good snapshot
                _LOGGER.warning("Could not refresh entities from Home Assistant: %s", err)
            await asyncio.sleep(REFRESH_SECONDS)


def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


class Router:
    def __init__(self, args: argparse.Namespace) -> None:
        self.api_key = os.environ["LLAMA_API_KEY"]
        self.home = Home(os.environ["HA_URL"], os.environ["HA_TOKEN"], args.satellite_name)
        self.ha = httpx.AsyncClient(
            base_url=os.environ["HA_URL"],
            headers={"Authorization": f"Bearer {os.environ['HA_TOKEN']}"},
            timeout=15,
        )
        self.llm = httpx.AsyncClient(base_url=args.llm_url, timeout=None)

    # ---- stage 1: shopping list --------------------------------------------

    async def try_list(self, text: str) -> tuple[str, str] | None:
        items = parse_list_add(text)
        if not items:
            return None
        added: list[str] = []
        try:
            for item in items:  # one at a time, to keep the spoken order
                await self._call_service("todo", "add_item", [SHOPPING_LIST], item=item)
                added.append(item)
        except httpx.HTTPError as err:
            # Never pass this on: a later stage would add the items again.
            _LOGGER.warning("Could not add %r to the shopping list: %s", items[len(added)], err)
            done = f"I added {_join(added)}, but" if added else "Sorry,"
            return f"{done} I could not confirm adding {_join(items[len(added):])}.", f"added {added} of {items}"
        # Spoken back, unlike a light: a misheard item is otherwise unnoticed.
        return f"Added {_join(added)}.", f"added {added}"

    # ---- stage 1: direct ---------------------------------------------------

    async def _call_service(self, domain: str, service: str, entity_ids: list[str], **data) -> None:
        response = await self.ha.post(
            f"/api/services/{domain}/{service}", json={"entity_id": entity_ids, **data}
        )
        response.raise_for_status()

    async def _execute(self, resolution: Resolution) -> None:
        action, ids = resolution.command.action, [e.entity_id for e in resolution.entities]
        if action in ("on", "off"):
            await self._call_service("homeassistant", f"turn_{action}", ids)
        elif action == "toggle":
            await self._call_service("homeassistant", "toggle", ids)
        elif action == "brightness":
            if resolution.command.value == 0:
                await self._call_service("light", "turn_off", ids)
            else:
                await self._call_service("light", "turn_on", ids, brightness_pct=resolution.command.value)
        else:
            step = BRIGHTNESS_STEP_PCT if action == "brighten" else -BRIGHTNESS_STEP_PCT
            await self._call_service("light", "turn_on", ids, brightness_step_pct=step)

    async def try_direct(self, text: str) -> tuple[str, str] | None:
        """Returns (spoken reply, log detail), or None if this stage passes."""
        if not self.home.loaded:
            return None
        commands = parse(text)
        if not commands:
            return None
        resolutions = [
            resolve(c, self.home.entities, self.home.areas, self.home.default_area) for c in commands
        ]
        # All or nothing: never carry out half of a request.
        if not all(resolutions):
            return None

        unavailable = [e for r in resolutions for e in r.unavailable]
        try:
            for resolution in resolutions:
                if resolution.entities:
                    await self._execute(resolution)
        except httpx.HTTPError as err:
            _LOGGER.warning("Home Assistant refused a service call: %s", err)
            return "Sorry, Home Assistant did not accept that.", "service call failed"

        detail = "; ".join(
            f"{r.command.action}"
            f"{'' if r.command.value is None else ' ' + str(r.command.value) + '%'}"
            f" {[e.entity_id for e in r.entities]}"
            for r in resolutions
        )
        if unavailable:
            verb = "is" if len(unavailable) == 1 else "are"
            return f"{_join([e.name for e in unavailable])} {verb} unavailable.", detail + f" unavailable {len(unavailable)}"
        return "", detail

    # ---- stage 1b: room readings -------------------------------------------

    async def _read(self, entity: Entity) -> float | None:
        """A sensor's value right now; the cached snapshot may be a minute old."""
        try:
            response = await self.ha.get(f"/api/states/{entity.entity_id}")
            response.raise_for_status()
            return float(response.json()["state"])
        except (httpx.HTTPError, KeyError, ValueError):
            return None  # unreachable, or "unknown" / "unavailable"

    async def try_reading(self, text: str) -> tuple[str, str] | None:
        if not self.home.loaded:
            return None
        query = parse_reading(text, self.home.areas)
        area = query and (query.area or self.home.default_area)
        if not area:
            return None
        values: dict[str, float | None] = {}
        for measure, sensors in sensors_for(query, area, self.home.entities).items():
            readings = [v for v in await asyncio.gather(*map(self._read, sensors)) if v is not None]
            values[measure] = sum(readings) / len(readings) if readings else None
        detail = f"{area}: " + ", ".join(f"{m}={'none' if v is None else round(v, 1)}" for m, v in values.items())
        return describe_reading(area, values), detail

    # ---- stage 2: Home Assistant's built-in agent --------------------------

    async def try_builtin(self, text: str) -> tuple[str, str] | None:
        try:
            response = await self.ha.post(
                "/api/conversation/process",
                json={"text": text, "language": "en", "agent_id": BUILTIN_AGENT},
            )
            response.raise_for_status()
            result = response.json()["response"]
        except (httpx.HTTPError, KeyError, ValueError) as err:
            _LOGGER.warning("Built-in agent call failed: %s", err)
            return None

        kind = result.get("response_type")
        speech = (result.get("speech") or {}).get("plain", {}).get("speech", "")
        changed = (result.get("data") or {}).get("success") or []
        if kind == "action_done":
            # Something was switched: the change is its own confirmation.
            # Otherwise the words are the answer ("what time is it").
            return ("", f"action on {len(changed)} target(s)") if changed else (speech, "answer")
        if kind == "query_answer":
            return speech, "answer"
        return None  # no match, or an error the LLM may still recover from

    # ---- HTTP --------------------------------------------------------------

    def _authorized(self, request: Request) -> bool:
        return request.headers.get("authorization") == f"Bearer {self.api_key}"

    async def chat_completions(self, request: Request) -> Response:
        if not self._authorized(request):
            return JSONResponse({"error": {"message": "Invalid API key", "type": "authentication_error"}}, 401)
        raw = await request.body()
        try:
            body = json.loads(raw)
            text = _new_user_text(body.get("messages") or [])
        except (ValueError, AttributeError):
            body, text = {}, None

        if text:
            start = time.monotonic()
            stages = (
                ("list", self.try_list),
                ("direct", self.try_direct),
                ("sensor", self.try_reading),
                ("builtin", self.try_builtin),
            )
            for stage, handler in stages:
                outcome = await handler(text)
                if outcome is not None:
                    reply, detail = outcome
                    _LOGGER.info(
                        "%s %d ms | %r -> %s | says %r",
                        stage, (time.monotonic() - start) * 1000, text, detail, reply,
                    )  # fmt: skip
                    return _completion(body, reply)
            _LOGGER.info("llm | %r", text)
        return await self._forward(request, raw)

    async def passthrough(self, request: Request) -> Response:
        return await self._forward(request, await request.body())

    async def _forward(self, request: Request, raw: bytes) -> Response:
        headers = {
            k: v for k, v in request.headers.items() if k in ("authorization", "content-type", "accept")
        }
        upstream = self.llm.build_request(
            request.method, request.url.path, params=request.query_params, content=raw, headers=headers
        )
        try:
            response = await self.llm.send(upstream, stream=True)
        except httpx.HTTPError as err:
            _LOGGER.error("LLM server unreachable: %s", err)
            return JSONResponse({"error": {"message": "LLM server unreachable", "type": "server_error"}}, 502)
        return StreamingResponse(
            response.aiter_raw(),
            status_code=response.status_code,
            media_type=response.headers.get("content-type"),
            background=BackgroundTask(response.aclose),
        )


async def _explain(home: Home, utterances: list[str]) -> None:
    """Dry run of the direct stage against the live entity list."""
    await home._fetch()
    for text in utterances:
        items = parse_list_add(text)
        if items:
            print(f"{text!r}: add to {SHOPPING_LIST} -> {items}")
            continue
        query = parse_reading(text, home.areas)
        if query and (query.area or home.default_area):
            area = query.area or home.default_area
            found = {m: [e.entity_id for e in s] for m, s in sensors_for(query, area, home.entities).items()}
            print(f"{text!r}: read {area} -> {found}")
            continue
        commands = parse(text)
        resolutions = [resolve(c, home.entities, home.areas, home.default_area) for c in commands or []]
        if not commands or not all(resolutions):
            why = "not a direct command" if not commands else "target unknown or ambiguous"
            print(f"{text!r}: {why}; goes to Home Assistant's matcher, then the LLM")
            continue
        for r in resolutions:
            value = "" if r.command.value is None else f" {r.command.value}%"
            targets = [f"{e.name} ({e.entity_id})" for e in r.entities]
            skipped = [f"{e.name} (unavailable)" for e in r.unavailable]
            print(f"{text!r}: {r.command.action}{value} -> {targets + skipped}")


def _new_user_text(messages: list) -> str | None:
    """The utterance to triage: only when the user spoke last. A trailing tool
    result means the LLM is mid-turn and must get the request back."""
    if not messages or messages[-1].get("role") != "user":
        return None
    content = messages[-1].get("content")
    if isinstance(content, list):
        content = " ".join(part.get("text", "") for part in content if part.get("type") == "text")
    return content.strip() if isinstance(content, str) and content.strip() else None


def _completion(body: dict, text: str) -> Response:
    """Answer in the OpenAI chat format, streamed or not as the caller asked."""
    ident, created, model = f"chatcmpl-{uuid.uuid4().hex}", int(time.time()), body.get("model", "router")
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    if not body.get("stream"):
        return JSONResponse(
            {
                "id": ident, "object": "chat.completion", "created": created, "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
                "usage": usage,
            }
        )  # fmt: skip

    def chunk(delta: dict | None, finish: str | None = None, **extra) -> str:
        choices = [] if delta is None else [{"index": 0, "delta": delta, "finish_reason": finish}]
        payload = {"id": ident, "object": "chat.completion.chunk", "created": created, "model": model, "choices": choices, **extra}
        return f"data: {json.dumps(payload)}\n\n"

    async def events():
        yield chunk({"role": "assistant", "content": text})
        yield chunk({}, "stop")
        if (body.get("stream_options") or {}).get("include_usage"):
            yield chunk(None, usage=usage)
        yield "data: [DONE]\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--llm-url", default="http://127.0.0.1:8090", help="llama-server base URL")
    parser.add_argument(
        "--satellite-name",
        default="Jetson Voice",
        help="Home Assistant device whose area decides what 'the lights' means",
    )
    parser.add_argument(
        "--explain",
        metavar="TEXT",
        action="append",
        help="show how the direct stage would read TEXT, without doing anything, and exit",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    router = Router(args)
    if args.explain:
        asyncio.run(_explain(router.home, args.explain))
        return
    methods = ["GET", "POST", "PUT", "DELETE", "OPTIONS"]

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        refresher = asyncio.create_task(router.home.keep_fresh())
        yield
        refresher.cancel()

    app = Starlette(
        routes=[
            Route("/v1/chat/completions", router.chat_completions, methods=["POST"]),
            Route("/{path:path}", router.passthrough, methods=methods),
        ],
        lifespan=lifespan,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
