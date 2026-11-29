"""Tests for the router's shopping list stage, against a fake Home Assistant."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest
from starlette.requests import Request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "services"))

from router import Router  # noqa: E402


@pytest.fixture
def ask(monkeypatch):
    """ask(text, fail_at=n) -> (reply, calls made to Home Assistant)"""
    monkeypatch.setenv("LLAMA_API_KEY", "test-key")
    monkeypatch.setenv("HA_URL", "http://ha.test")
    monkeypatch.setenv("HA_TOKEN", "test-token")

    def run(text, fail_at=None):
        calls = []

        def fake_home_assistant(request):
            calls.append((request.url.path, json.loads(request.content)))
            return httpx.Response(500 if len(calls) == fail_at else 200, json=[])

        async def go():
            router = Router(argparse.Namespace(satellite_name="x", llm_url="http://llm.test"))
            router.ha = httpx.AsyncClient(
                base_url="http://ha.test", transport=httpx.MockTransport(fake_home_assistant)
            )
            body = json.dumps({"messages": [{"role": "user", "content": text}]}).encode()

            async def receive():
                return {"type": "http.request", "body": body, "more_body": False}

            scope = {"type": "http", "method": "POST", "headers": [(b"authorization", b"Bearer test-key")]}
            return await router.chat_completions(Request(scope, receive))

        response = asyncio.run(go())
        return json.loads(response.body)["choices"][0]["message"]["content"], calls

    return run


def add(item):
    return ("/api/services/todo/add_item", {"entity_id": ["todo.shopping_list"], "item": item})


def test_each_item_is_added_separately_and_read_back(ask):
    reply, calls = ask("Add milk, bananas, vanilla extract and prosciutto to the shopping list.")
    assert calls == [add("milk"), add("bananas"), add("vanilla extract"), add("prosciutto")]
    assert reply == "Added milk, bananas, vanilla extract and prosciutto."


def test_failure_part_way_stops_and_says_what_was_added(ask):
    # No further calls: the built-in stage would add everything again.
    reply, calls = ask("Add milk, eggs and bread to the shopping list", fail_at=2)
    assert calls == [add("milk"), add("eggs")]
    assert reply == "I added milk, but I could not confirm adding eggs and bread."


def test_failure_on_the_first_item(ask):
    reply, calls = ask("Add milk to the shopping list", fail_at=1)
    assert calls == [add("milk")]
    assert reply == "Sorry, I could not confirm adding milk."
