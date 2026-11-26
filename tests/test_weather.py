"""Tests for choosing among same-named towns."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "services"))

from weather import pick_place  # noqa: E402

NEW_YORK_AREA = (40.7, -74.0)


def place(name, admin1, country, code, lat, lon, population):
    return {"name": name, "admin1": admin1, "country": country, "country_code": code,
            "latitude": lat, "longitude": lon, "population": population}  # fmt: skip


HAWTHORNES = [
    place("Hawthorne", "California", "United States", "US", 33.92, -118.35, 88451),
    place("Hawthorne", "New Jersey", "United States", "US", 40.95, -74.15, 19074),
]
LISBONS = [
    place("Lisbon", "Lisbon District", "Portugal", "PT", 38.72, -9.13, 517802),
    place("Lisbon", "Connecticut", "United States", "US", 41.60, -72.01, 4300),
]


def test_state_or_country_decides():
    assert pick_place(HAWTHORNES, "New Jersey", None)["admin1"] == "New Jersey"
    assert pick_place(HAWTHORNES, "NJ", None)["admin1"] == "New Jersey"
    assert pick_place(LISBONS, "Portugal", NEW_YORK_AREA)["country_code"] == "PT"
    assert pick_place(LISBONS, "Connecticut", NEW_YORK_AREA)["admin1"] == "Connecticut"
    assert pick_place(HAWTHORNES, "Texas", None) is None


def test_bare_name_prefers_a_local_town_then_the_largest():
    assert pick_place(HAWTHORNES, "", NEW_YORK_AREA)["admin1"] == "New Jersey"
    assert pick_place(HAWTHORNES, "", None)["admin1"] == "California"
    # Connecticut's Lisbon is the nearest, but not local: the capital wins.
    assert pick_place(LISBONS, "", NEW_YORK_AREA)["country_code"] == "PT"
