#!/usr/bin/env python3
"""MCP server with the assistant's outside-world tools: `web_search` (Tavily)
and `get_weather` (Home Assistant's weather entity, Open-Meteo for other places).

Home Assistant's Model Context Protocol integration connects to
http://<jetson>:8765/mcp and offers the tool to the conversation agent.
Results are kept short on purpose: the local LLM reads them at a few hundred
tokens per second, so every extra snippet is audible delay.
"""

import argparse
import datetime
import logging
import os

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from weather import Weather

_LOGGER = logging.getLogger("web_search")

TAVILY_URL = "https://api.tavily.com/search"
MAX_RESULTS = 2
SNIPPET_CHARS = 200

server = MCPServer(
    "web-search",
    instructions="Search the web for current or factual information.",
)


@server.tool()
async def web_search(query: str) -> str:
    """Search the web for current events, news, sports, prices, or facts you are
    not sure about. Returns a short answer and sources. Not for weather: use
    get_weather for that.
    """
    api_key = os.environ.get("TAVILY_API_KEY", "")
    if not api_key:
        return "Web search is not configured: TAVILY_API_KEY is missing."

    # Neither Tavily nor the local model knows the date, and without it
    # "latest" and "tomorrow" questions come back months stale.
    today = datetime.date.today().strftime("%A, %B %-d, %Y")
    payload = {
        "query": f"{query} (today is {today})",
        "search_depth": "basic",
        "include_answer": True,
        "max_results": MAX_RESULTS,
    }
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                TAVILY_URL,
                json=payload,
                headers={"Authorization": f"Bearer {api_key}"},
            )
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPStatusError as err:
        _LOGGER.warning("Tavily returned %s for %r", err.response.status_code, query)
        return f"Web search failed with HTTP {err.response.status_code}."
    except httpx.HTTPError as err:
        _LOGGER.warning("Tavily request failed for %r: %s", query, err)
        return "Web search failed: could not reach the search service."

    lines = [f"Today is {today}."]
    if data.get("answer"):
        lines.append(f"Answer: {data['answer']}")
    for result in data.get("results", [])[:MAX_RESULTS]:
        snippet = " ".join((result.get("content") or "").split())[:SNIPPET_CHARS]
        lines.append(f"- {result.get('title', '')}: {snippet}")
    _LOGGER.info("%r -> %d results", query, len(data.get("results", [])))
    return "\n".join(lines) if len(lines) > 1 else "No results found."


_weather = Weather()


@server.tool()
async def get_weather(location: str = "") -> str:
    """Get the current weather and the forecast for the next days. Use this for
    every question about weather, temperature, rain or snow, today or later.
    location: a town such as "Hawthorne, New Jersey". Leave empty for home.
    """
    try:
        result = await _weather.forecast(location)
    except (httpx.HTTPError, KeyError, ValueError) as err:
        _LOGGER.warning("Weather lookup failed for %r: %s", location, err)
        return "The weather service could not be reached."
    _LOGGER.info("weather %r -> %s", location, result.splitlines()[0])
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if not os.environ.get("TAVILY_API_KEY"):
        _LOGGER.warning("TAVILY_API_KEY is not set; searches will return an error message")

    server.run(
        "streamable-http",
        host=args.host,
        port=args.port,
        stateless_http=True,
        json_response=True,
        # Home Assistant reaches this by LAN IP, which the default
        # localhost-only Host check would reject.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


if __name__ == "__main__":
    main()
