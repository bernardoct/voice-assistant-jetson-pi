#!/usr/bin/env python3
"""Relay an MCP server that speaks streamable HTTP over stdio instead.

llama-server (--mcp-servers-config) only starts MCP servers as child processes
talking JSON-RPC on stdin/stdout. This passes each message on to an HTTP MCP
server and writes back its reply, so the chat page at https://llm.local gets
the same tools as voice: this repo's web_search_mcp.py and Home Assistant's
own MCP server (/api/mcp, the Assist device tools).

    mcp_stdio_bridge.py URL [--token-env NAME] [--cache FILE] [--hide TOOL ...]

URL may name environment variables ("$HA_URL/api/mcp"). The token, if any,
is read from the environment variable NAME and sent as a bearer token. Tools
named with --hide are left out of the list and refused if called.

llama-server lists the tools once, when it starts. If the HTTP server is not
up yet (Home Assistant still booting), the list from --cache is offered, so
the tools are there once it is; calls made while it is down return an error
the model can report.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import urllib.error
import urllib.request

_LOGGER = logging.getLogger("mcp_stdio_bridge")

# llama-server gives up on a tool call after 30 s; answer before it does.
TIMEOUT_SECONDS = 25
FALLBACK_PROTOCOL = "2025-06-18"


class Upstream:
    def __init__(self, url: str, token: str) -> None:
        self.url = url
        self.headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if token:
            self.headers["Authorization"] = f"Bearer {token}"

    def post(self, message: dict) -> list[dict]:
        """The JSON-RPC messages the server sent back (none for a notification)."""
        request = urllib.request.Request(
            self.url, data=json.dumps(message).encode(), headers=self.headers, method="POST"
        )
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            if session := response.headers.get("Mcp-Session-Id"):
                self.headers["Mcp-Session-Id"] = session
            body = response.read().decode()
            if response.status == 202 or not body.strip():
                return []
            if response.headers.get_content_type() == "text/event-stream":
                return _sse_messages(body)
            reply = json.loads(body)
            return reply if isinstance(reply, list) else [reply]


def _sse_messages(body: str) -> list[dict]:
    messages, data = [], []
    for line in body.splitlines() + [""]:
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
        elif not line and data:
            messages.append(json.loads("\n".join(data)))
            data = []
    return messages


def _fallback(message: dict, cache: str | None, why: str) -> dict | None:
    """A reply for when the server cannot be reached."""
    ident, method = message.get("id"), message.get("method")
    if ident is None:
        return None
    if method == "initialize":
        version = (message.get("params") or {}).get("protocolVersion") or FALLBACK_PROTOCOL
        result = {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "mcp-stdio-bridge", "version": "1"},
        }
        return {"jsonrpc": "2.0", "id": ident, "result": result}
    if method == "tools/list" and cache:
        try:
            with open(cache) as f:
                return {"jsonrpc": "2.0", "id": ident, "result": json.load(f)}
        except (OSError, ValueError):
            pass
    if method == "tools/call":
        text = f"The tool could not be run: {why}."
        return {"jsonrpc": "2.0", "id": ident, "result": {"content": [{"type": "text", "text": text}], "isError": True}}
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32603, "message": why}}


def _without(reply: dict, hidden: list[str]) -> dict:
    """The reply, with hidden tools taken out if it is a tool list."""
    tools = (reply.get("result") or {}).get("tools")
    if not hidden or not isinstance(tools, list):
        return reply
    result = {**reply["result"], "tools": [t for t in tools if t.get("name") not in hidden]}
    return {**reply, "result": result}


def _save(cache: str, result: dict) -> None:
    try:
        os.makedirs(os.path.dirname(cache) or ".", exist_ok=True)
        with open(cache + ".tmp", "w") as f:
            json.dump(result, f)
        os.replace(cache + ".tmp", cache)
    except OSError as err:
        _LOGGER.warning("Could not save the tool list to %s: %s", cache, err)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("url")
    parser.add_argument("--token-env", metavar="NAME", help="environment variable holding a bearer token")
    parser.add_argument("--cache", metavar="FILE", help="where to keep the last tool list")
    parser.add_argument("--hide", metavar="TOOL", action="append", default=[], help="a tool not to offer")
    args = parser.parse_args()
    # stdout carries the protocol; everything else goes to stderr.
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(name)s %(levelname)s %(message)s")

    url = os.path.expandvars(args.url)
    upstream = Upstream(url, os.environ.get(args.token_env, "") if args.token_env else "")

    def send(reply: dict) -> None:
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()

    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            _LOGGER.warning("Ignoring a line that is not JSON")
            continue
        if message.get("method") == "tools/call" and (message.get("params") or {}).get("name") in args.hide:
            send(_fallback(message, None, "this tool is not offered here"))
            continue
        try:
            replies = upstream.post(message)
        except (urllib.error.URLError, OSError, ValueError) as err:
            # HTTPError is a URLError: a refused token lands here too.
            why = f"{url} could not be reached ({err})"
            _LOGGER.warning("%s: %s", message.get("method"), why)
            reply = _fallback(message, args.cache, why)
            if reply is not None:
                send(_without(reply, args.hide))
            continue
        for reply in replies:
            if message.get("method") == "tools/list" and args.cache and "result" in reply:
                _save(args.cache, reply["result"])
            send(_without(reply, args.hide))


if __name__ == "__main__":
    main()
