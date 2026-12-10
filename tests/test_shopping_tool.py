"""Tests for the LLM's add_to_shopping_list tool, against a fake Home Assistant."""

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "services"))

import web_search_mcp  # noqa: E402


@pytest.fixture
def tool(monkeypatch):
    """tool(items, fail_at=n) -> (result, items Home Assistant was asked to add)"""

    def run(items, fail_at=None):
        calls = []

        def fake_home_assistant(request):
            body = json.loads(request.content)
            assert request.url.path == "/api/services/todo/add_item"
            assert body["entity_id"] == ["todo.shopping_list"]
            calls.append(body["item"])
            return httpx.Response(500 if len(calls) == fail_at else 200, json=[])

        monkeypatch.setattr(
            web_search_mcp,
            "_home_assistant",
            lambda: httpx.AsyncClient(base_url="http://ha.test", transport=httpx.MockTransport(fake_home_assistant)),
        )
        return asyncio.run(web_search_mcp.add_to_shopping_list(items)), calls

    return run


def test_each_item_is_added_with_its_own_call(tool):
    result, calls = tool(["cauliflower", "mint", "pistachios", "goat cheese"])
    assert calls == ["cauliflower", "mint", "pistachios", "goat cheese"]
    assert result == "Added cauliflower, mint, pistachios and goat cheese."


def test_a_whole_spoken_list_in_one_string_is_split(tool):
    result, calls = tool(["eggs, vanilla ice cream, gouda cheese, and ice scraper."])
    assert calls == ["eggs", "vanilla ice cream", "gouda cheese", "ice scraper"]
    assert result == "Added eggs, vanilla ice cream, gouda cheese and ice scraper."


def test_a_single_item_with_and_stays_whole(tool):
    _, calls = tool(["fish and chips", "half and half"])
    assert calls == ["fish and chips", "half and half"]


def test_a_failure_stops_and_says_what_was_not_added(tool):
    result, calls = tool(["milk", "eggs", "bread"], fail_at=2)
    assert calls == ["milk", "eggs"]  # nothing after the failure
    assert result == "I added milk, but I could not confirm adding eggs and bread."


def test_nothing_to_add(tool):
    result, calls = tool(["", " . "])
    assert calls == []
    assert result.startswith("Nothing was added")


def test_the_tool_is_offered_to_the_llm():
    tools = {t.name: t for t in asyncio.run(web_search_mcp.server.list_tools())}
    schema = tools["add_to_shopping_list"].input_schema
    assert schema["properties"]["items"]["type"] == "array"
    assert schema["required"] == ["items"]
