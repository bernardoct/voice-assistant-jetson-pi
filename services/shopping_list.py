"""Adding to Home Assistant's shopping list, one item at a time.

Home Assistant's todo.add_item takes one item per call, and its own sentence
matcher and list tool store "milk, eggs and bread" as a single entry. The
router's list stage and the LLM's add_to_shopping_list tool both add through
here, so they add and report the same way.
"""

from __future__ import annotations

import logging

import httpx

from commands import join_names

SHOPPING_LIST = "todo.shopping_list"

_LOGGER = logging.getLogger("shopping_list")


async def add_items(ha: httpx.AsyncClient, items: list[str]) -> list[str]:
    """Add the items in order and return the ones that were added. Stops at the
    first failure: Home Assistant may or may not have stored that item, and
    adding the rest would leave gaps the reply could not explain."""
    added: list[str] = []
    for item in items:  # one at a time, to keep the spoken order
        try:
            response = await ha.post(
                "/api/services/todo/add_item", json={"entity_id": [SHOPPING_LIST], "item": item}
            )
            response.raise_for_status()
        except httpx.HTTPError as err:
            _LOGGER.warning("Could not add %r to the shopping list: %s", item, err)
            break
        added.append(item)
    return added


def describe(items: list[str], added: list[str]) -> str:
    """What to say once add_items() is done. Items are read back: a misheard
    one would otherwise go unnoticed."""
    if len(added) == len(items):
        return f"Added {join_names(items)}."
    done = f"I added {join_names(added)}, but" if added else "Sorry,"
    return f"{done} I could not confirm adding {join_names(items[len(added):])}."
