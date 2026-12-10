"""Tests for the stdio relay that gives llama-server's chat page the MCP tools,
run as a child process the way llama-server runs it, against a fake MCP server."""

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

BRIDGE = Path(__file__).resolve().parent.parent / "services" / "mcp_stdio_bridge.py"
TOOLS = [{"name": "HassTurnOn", "inputSchema": {}}, {"name": "HassBroadcast", "inputSchema": {}}]


class FakeMCP(BaseHTTPRequestHandler):
    """Answers like a stateless MCP server; replies as SSE when the path says so."""

    seen: list[dict] = []

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeMCP.seen.append({"auth": self.headers.get("Authorization"), **message})
        if "id" not in message:
            self.send_response(202)
            self.end_headers()
            return
        if message["method"] == "tools/list":
            result = {"tools": TOOLS}
        else:
            result = {"content": [{"type": "text", "text": f"ran {message['params']['name']}"}]}
        body = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result})
        sse = self.path.endswith("/sse")
        if sse:
            body = f"event: message\ndata: {body}\n\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if sse else "application/json")
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    FakeMCP.seen = []
    httpd = HTTPServer(("127.0.0.1", 0), FakeMCP)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def run(url, *messages, args=(), env=None):
    lines = "".join(json.dumps(m) + "\n" for m in messages)
    out = subprocess.run(
        [sys.executable, str(BRIDGE), url, *args],
        input=lines, capture_output=True, text=True, timeout=30, env=env,
    )
    return [json.loads(line) for line in out.stdout.splitlines()]


INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
NOTE = {"jsonrpc": "2.0", "method": "notifications/initialized"}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}


def call(name):
    return {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": name, "arguments": {}}}


@pytest.mark.parametrize("path", ["/mcp", "/sse"])
def test_relays_requests_and_skips_notification_replies(server, path):
    replies = run(server + path, INIT, NOTE, LIST, call("HassTurnOn"))
    assert [r["id"] for r in replies] == [1, 2, 3]
    assert [t["name"] for t in replies[1]["result"]["tools"]] == ["HassTurnOn", "HassBroadcast"]
    assert replies[2]["result"]["content"][0]["text"] == "ran HassTurnOn"


def test_token_from_environment_and_url_variables(server):
    env = {"PATH": "", "MCP_TEST_URL": server, "MCP_TEST_TOKEN": "secret"}
    run("$MCP_TEST_URL/mcp", LIST, args=["--token-env", "MCP_TEST_TOKEN"], env=env)
    assert FakeMCP.seen[0]["auth"] == "Bearer secret"


def test_hidden_tools_are_not_listed_or_run(server):
    args = ["--hide", "HassBroadcast"]
    replies = run(server + "/mcp", LIST, call("HassBroadcast"), args=args)
    assert [t["name"] for t in replies[0]["result"]["tools"]] == ["HassTurnOn"]
    assert replies[1]["result"]["isError"] is True
    assert [m["method"] for m in FakeMCP.seen] == ["tools/list"]  # never sent on


def test_offers_cached_tools_while_the_server_is_down(server, tmp_path):
    cache = str(tmp_path / "tools.json")
    run(server + "/mcp", LIST, args=["--cache", cache, "--hide", "HassBroadcast"])

    down = "http://127.0.0.1:9/mcp"
    args = ["--cache", cache, "--hide", "HassBroadcast"]
    replies = run(down, INIT, NOTE, LIST, call("HassTurnOn"), args=args)
    assert [r["id"] for r in replies] == [1, 2, 3]
    assert replies[0]["result"]["protocolVersion"] == "2025-06-18"
    assert [t["name"] for t in replies[1]["result"]["tools"]] == ["HassTurnOn"]
    assert replies[2]["result"]["isError"] is True
