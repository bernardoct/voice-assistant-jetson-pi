"""Weather forecasts for the assistant's `get_weather` tool.

Home weather comes from Home Assistant's own weather entity, so nothing new
leaves the house. A named place is looked up with Open-Meteo (free, no key):
only the place name the user spoke, and that town's coordinates, are sent.

The result is plain text with each day labelled Today / Tomorrow / weekday, so
a small language model never has to do date arithmetic.
"""

from __future__ import annotations

import datetime
import math
import os
import re

import httpx

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
DAYS = 6
LOCAL_KM = 100  # a same-named town this close to home is the one meant

# https://open-meteo.com/en/docs (WMO weather interpretation codes)
_WMO = {
    0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "cloudy",
    45: "foggy", 48: "foggy",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    56: "freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain",
    66: "freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
    80: "light showers", 81: "showers", 82: "heavy showers",
    85: "snow showers", 86: "heavy snow showers",
    95: "thunderstorms", 96: "thunderstorms with hail", 99: "thunderstorms with hail",
}  # fmt: skip

_HA_CONDITIONS = {
    "clear-night": "clear", "partlycloudy": "partly cloudy", "rainy": "rain",
    "pouring": "heavy rain", "snowy": "snow", "snowy-rainy": "sleet",
    "lightning": "thunderstorms", "lightning-rainy": "thunderstorms with rain",
    "fog": "foggy", "hail": "hail", "windy-variant": "windy and cloudy",
    "exceptional": "unusual conditions",
}  # fmt: skip

_US_STATES = {
    "al": "alabama", "ak": "alaska", "az": "arizona", "ar": "arkansas", "ca": "california",
    "co": "colorado", "ct": "connecticut", "de": "delaware", "dc": "district of columbia",
    "fl": "florida", "ga": "georgia", "hi": "hawaii", "id": "idaho", "il": "illinois",
    "in": "indiana", "ia": "iowa", "ks": "kansas", "ky": "kentucky", "la": "louisiana",
    "me": "maine", "md": "maryland", "ma": "massachusetts", "mi": "michigan", "mn": "minnesota",
    "ms": "mississippi", "mo": "missouri", "mt": "montana", "ne": "nebraska", "nv": "nevada",
    "nh": "new hampshire", "nj": "new jersey", "nm": "new mexico", "ny": "new york",
    "nc": "north carolina", "nd": "north dakota", "oh": "ohio", "ok": "oklahoma", "or": "oregon",
    "pa": "pennsylvania", "ri": "rhode island", "sc": "south carolina", "sd": "south dakota",
    "tn": "tennessee", "tx": "texas", "ut": "utah", "vt": "vermont", "va": "virginia",
    "wa": "washington", "wv": "west virginia", "wi": "wisconsin", "wy": "wyoming",
}  # fmt: skip

_HOME_WORDS = {"", "home", "here", "my home", "my house", "my location", "current location", "local"}


def _clean(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", text.lower()).split())


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(a))


def pick_place(candidates: list[dict], qualifier: str, home: tuple[float, float] | None) -> dict | None:
    """Choose among same-named towns: by the state or country given, else a
    local one if there is one, else the largest (bare "Lisbon" is Portugal's,
    not the nearest village of that name)."""
    qualifier = _clean(qualifier)
    qualifier = _US_STATES.get(qualifier, qualifier)
    if qualifier:
        candidates = [
            c
            for c in candidates
            if qualifier in (_clean(c.get("admin1") or ""), _clean(c.get("country") or ""), (c.get("country_code") or "").lower())
        ]
    if not candidates:
        return None
    if home:
        nearest = min(candidates, key=lambda c: _distance_km(*home, c["latitude"], c["longitude"]))
        if _distance_km(*home, nearest["latitude"], nearest["longitude"]) <= LOCAL_KM:
            return nearest
    return max(candidates, key=lambda c: c.get("population") or 0)


def _day_label(day: datetime.date, today: datetime.date) -> str:
    name = {0: "Today", 1: "Tomorrow"}.get((day - today).days, day.strftime("%A"))
    return f"{name} ({day.strftime('%A, %B %-d')})"


def _format(place: str, unit: str, now: str | None, days: list[dict], today: datetime.date) -> str:
    """days: dicts with date, condition, high, low and optional rain_chance / rain_mm."""
    unit_name = "Fahrenheit" if "F" in unit else "Celsius"
    lines = [f"Weather for {place}. Temperatures are in degrees {unit_name}."]
    if now:
        lines.append(f"Right now: {now}.")
    for day in days:
        text = f"{_day_label(day['date'], today)}: {day['condition']}, high {round(day['high'])}, low {round(day['low'])}"
        if day.get("rain_chance") is not None:
            text += f", {round(day['rain_chance'])}% chance of precipitation"
        elif day.get("rain_mm"):
            text += f", {day['rain_mm']:.1f} mm of precipitation"
        lines.append(text + ".")
    return "\n".join(lines)


class Weather:
    def __init__(self) -> None:
        self._ha_url = os.environ.get("HA_URL", "")
        self._ha_headers = {"Authorization": f"Bearer {os.environ.get('HA_TOKEN', '')}"}
        self._config: dict | None = None

    async def _ha_config(self, client: httpx.AsyncClient) -> dict:
        if self._config is None and self._ha_url:
            response = await client.get(f"{self._ha_url}/api/config", headers=self._ha_headers)
            response.raise_for_status()
            self._config = response.json()
        return self._config or {}

    async def forecast(self, location: str) -> str:
        async with httpx.AsyncClient(timeout=15) as client:
            config = await self._ha_config(client)
            unit = (config.get("unit_system") or {}).get("temperature", "°C")
            zone = datetime.datetime.now().astimezone().tzinfo
            if _clean(location) in _HOME_WORDS:
                return await self._home(client, config, unit, zone)
            return await self._place(client, config, unit, location)

    async def _home(self, client: httpx.AsyncClient, config: dict, unit: str, zone) -> str:
        states = await client.get(f"{self._ha_url}/api/states", headers=self._ha_headers)
        states.raise_for_status()
        entity = next((s for s in states.json() if s["entity_id"].startswith("weather.")), None)
        if entity is None:
            return "Home Assistant has no weather entity, so there is no home forecast. Ask for a named town instead."
        response = await client.post(
            f"{self._ha_url}/api/services/weather/get_forecasts?return_response",
            headers=self._ha_headers,
            json={"entity_id": entity["entity_id"], "type": "daily"},
        )
        response.raise_for_status()
        forecast = response.json()["service_response"][entity["entity_id"]]["forecast"]
        days = [
            {
                "date": datetime.datetime.fromisoformat(f["datetime"]).astimezone(zone).date(),
                "condition": _HA_CONDITIONS.get(f.get("condition"), f.get("condition") or "unknown"),
                "high": f["temperature"],
                "low": f.get("templow", f["temperature"]),
                "rain_chance": f.get("precipitation_probability"),
                "rain_mm": f.get("precipitation"),
            }
            for f in forecast[:DAYS]
        ]
        condition = _HA_CONDITIONS.get(entity["state"], entity["state"])
        now = f"{condition}, {round(entity['attributes'].get('temperature', 0))} degrees"
        place = f"home ({config.get('location_name', 'Home')})"
        return _format(place, unit, now, days, datetime.datetime.now(zone).date())

    async def _place(self, client: httpx.AsyncClient, config: dict, unit: str, location: str) -> str:
        home = None
        if config.get("latitude") is not None:
            home = (config["latitude"], config["longitude"])

        # "Hawthorne, NJ" splits at the comma. Without one, try "Hawthorne New
        # Jersey" as name "Hawthorne New" + "Jersey", then "Hawthorne" + "New Jersey".
        if "," in location:
            name, qualifier = location.split(",", 1)
            splits = [(name.strip(), qualifier.split(",")[0].strip())]
        else:
            words = location.split()
            splits = [(" ".join(words[:i]), " ".join(words[i:])) for i in range(len(words), 0, -1)]
        place = None
        for name, qualifier in splits[:4]:
            response = await client.get(GEOCODE_URL, params={"name": name, "count": 10, "language": "en"})
            response.raise_for_status()
            place = pick_place(response.json().get("results") or [], qualifier, home)
            if place:
                break
        if place is None:
            return f"No place called {location!r} was found."

        response = await client.get(
            FORECAST_URL,
            params={
                "latitude": place["latitude"],
                "longitude": place["longitude"],
                "current": "temperature_2m,weather_code",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "temperature_unit": "fahrenheit" if "F" in unit else "celsius",
                "timezone": "auto",
                "forecast_days": DAYS,
            },
        )
        response.raise_for_status()
        data = response.json()
        daily = data["daily"]
        days = [
            {
                "date": datetime.date.fromisoformat(daily["time"][i]),
                "condition": _WMO.get(daily["weather_code"][i], "unknown"),
                "high": daily["temperature_2m_max"][i],
                "low": daily["temperature_2m_min"][i],
                "rain_chance": daily["precipitation_probability_max"][i],
            }
            for i in range(len(daily["time"]))
        ]
        current = data.get("current") or {}
        now = None
        if "temperature_2m" in current:
            now = f"{_WMO.get(current.get('weather_code'), 'unknown')}, {round(current['temperature_2m'])} degrees"
        label = ", ".join(part for part in (place.get("name"), place.get("admin1"), place.get("country")) if part)
        return _format(label, unit, now, days, days[0]["date"])
