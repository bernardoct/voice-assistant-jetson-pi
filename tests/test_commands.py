"""Tests for the deterministic command parser and name matcher.

    .venv/bin/python -m pytest tests

The fixture mirrors the shape of a real home: odd product names, two similar
bedside lamps, a "light" that is really a switch, and helper switches that
must never be swept up in a "lights" group.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "services"))

from commands import (  # noqa: E402
    Command,
    Entity,
    ReadingQuery,
    describe_reading,
    parse,
    parse_list_add,
    parse_percent,
    parse_reading,
    resolve,
    sensors_for,
)

AREAS = ["Living Room", "Office", "Kitchen", "Bedroom"]

ENTITIES = [
    Entity("light.table_lamp", "Table Lamp", "Office"),
    Entity("light.computer_lamp", "Computer Lamp", "Office"),
    Entity("light.office_floor_lamp", "Office floor lamp", "Office", available=False),
    Entity("light.noguchi", "Noguchi", "Living Room"),
    Entity("light.tolomeo", "Artemide Tolomeo Mega (Living Room Floor Lamp)", "Living Room"),
    Entity("light.wine_cooler", "Wine Cooler Lamp", "Kitchen"),
    Entity("switch.counter_light", "Countertop light", "Kitchen"),
    Entity("switch.counter_light_child_lock", "Countertop light Child lock", "Kitchen"),
    Entity("light.bedside_wife", "Bedside Lamp My Beautiful Awesome Loving Wife", "Bedroom"),
    Entity("light.bedside_be", "Bedside Lamp Bê", "Bedroom"),
    Entity("switch.bedside_be_button", "Bedside Lamp Bê Remote Button 1", "Bedroom"),
    Entity("switch.humidifier", "Humidifier", "Bedroom", aliases=("the mister",)),
    Entity("media_player.living_room", "Living Room", "Living Room", can_switch=False),
    Entity("media_player.tv", "TV", "Living Room"),
    Entity("climate.heater", "Heater", "Office"),
]


def run(utterance, default_area=None):
    """(action, value, sorted entity ids) per command, or None if not handled."""
    commands = parse(utterance)
    if commands is None:
        return None
    out = []
    for command in commands:
        resolution = resolve(command, ENTITIES, AREAS, default_area)
        if resolution is None:
            return None
        ids = sorted(e.entity_id for e in resolution.entities + resolution.unavailable)
        out.append((command.action, command.value, ids))
    return out


def one(utterance, default_area=None):
    result = run(utterance, default_area)
    assert result is not None and len(result) == 1, f"{utterance!r} -> {result}"
    return result[0]


@pytest.mark.parametrize(
    "utterance, action, entity_id",
    [
        ("Turn off the table lamp.", "off", "light.table_lamp"),
        ("turn the table lamp off", "off", "light.table_lamp"),
        ("Table lamp off", "off", "light.table_lamp"),
        ("Could you please switch on the table lamp?", "on", "light.table_lamp"),
        ("Hey, turn on the table lamp please", "on", "light.table_lamp"),
        ("shut off the computer lamp", "off", "light.computer_lamp"),
        ("kill the noguchi", "off", "light.noguchi"),
        ("toggle the humidifier", "toggle", "switch.humidifier"),
        # Trailing light/lamp is interchangeable and optional.
        ("turn off the wine cooler light", "off", "light.wine_cooler"),
        ("turn off the wine cooler", "off", "light.wine_cooler"),
        ("turn on the noguchi lamp", "on", "light.noguchi"),
        ("turn off the countertop", "off", "switch.counter_light"),
        # Spacing, plurals and room prefixes.
        ("turn off the counter top light", "off", "switch.counter_light"),
        ("turn off the countertop lights", "off", "switch.counter_light"),
        ("Turn off the kitchen countertop light.", "off", "switch.counter_light"),
        ("turn off the countertop light in the kitchen", "off", "switch.counter_light"),
        # Names with a parenthetical, and distinctive single words.
        ("turn on the living room floor lamp", "on", "light.tolomeo"),
        ("turn on the tolomeo", "on", "light.tolomeo"),
        ("turn on my wife's bedside lamp", "on", "light.bedside_wife"),
        ("turn on bedside lamp be", "on", "light.bedside_be"),
        # Aliases and accents.
        ("turn on the mister", "on", "switch.humidifier"),
        # Speech-to-text slips.
        ("turn off the no gucci", "off", "light.noguchi"),
        ("turn off the wine color lamp", "off", "light.wine_cooler"),
    ],
)
def test_single_target(utterance, action, entity_id):
    assert one(utterance) == (action, None, [entity_id])


def test_unavailable_entity_is_still_identified():
    command = parse("turn on the office floor lamp")[0]
    resolution = resolve(command, ENTITIES, AREAS)
    assert resolution.entities == ()
    assert [e.entity_id for e in resolution.unavailable] == ["light.office_floor_lamp"]


@pytest.mark.parametrize(
    "utterance, value",
    [
        ("set the table lamp to 50 percent", 50),
        ("Set the table lamp to 50%.", 50),
        ("set the table lamp to fifty percent", 50),
        ("dim the table lamp to twenty five", 25),
        ("set the brightness of the table lamp to 80", 80),
        ("table lamp to thirty percent", 30),
        ("turn the table lamp to one hundred percent", 100),
    ],
)
def test_brightness(utterance, value):
    assert one(utterance) == ("brightness", value, ["light.table_lamp"])


def test_relative_brightness():
    assert one("dim the table lamp") == ("dim", None, ["light.table_lamp"])
    assert one("make the noguchi brighter") == ("brighten", None, ["light.noguchi"])


def test_brightness_never_targets_a_switch():
    assert run("set the countertop light to 50 percent") is None
    assert run("set the humidifier to 50 percent") is None


def test_room_groups_include_light_switches_but_not_helpers():
    assert one("turn off the kitchen lights") == ("off", None, ["light.wine_cooler", "switch.counter_light"])
    assert one("turn off the lights in the kitchen") == ("off", None, ["light.wine_cooler", "switch.counter_light"])
    assert one("turn off all the bedroom lights") == ("off", None, ["light.bedside_be", "light.bedside_wife"])


def test_a_room_means_its_lights_even_if_a_speaker_shares_the_name():
    living_room = ["light.noguchi", "light.tolomeo"]
    for utterance in (
        "Turn off the living room lights.",
        "Turn off the living room.",
        "turn off the lights in the living room",
        "turn off all the living room lamps",
        "Turn off the leaving room.",  # as the speech-to-text heard it
        "turn off the leaving room lights",
        "living room off",
    ):
        assert one(utterance) == ("off", None, living_room), utterance
    assert one("set the living room to 40 percent") == ("brightness", 40, living_room)
    assert one("turn off the tv") == ("off", None, ["media_player.tv"])


def test_offline_lights_are_skipped_in_groups():
    assert one("turn off the office lights") == ("off", None, ["light.computer_lamp", "light.table_lamp"])
    assert one("turn off the office") == ("off", None, ["light.computer_lamp", "light.table_lamp"])


def test_light_word_does_not_turn_other_things_into_lights():
    assert run("turn on the humidifier light") is None
    assert one("turn on the humidifier") == ("on", None, ["switch.humidifier"])


def test_all_lights():
    action, _, ids = one("turn off all the lights")
    assert action == "off"
    assert "switch.counter_light" in ids and "light.table_lamp" in ids
    assert not any("child_lock" in i or "button" in i or i.startswith(("media_player", "climate")) for i in ids)


def test_the_lights_needs_a_known_room():
    assert run("turn off the lights") is None
    assert one("turn off the lights", default_area="Kitchen") == ("off", None, ["light.wine_cooler", "switch.counter_light"])
    assert one("lights off", default_area="Kitchen")[2] == ["light.wine_cooler", "switch.counter_light"]


def test_multiple_targets_and_compound_commands():
    assert one("turn off the table lamp and the noguchi") == ("off", None, ["light.noguchi", "light.table_lamp"])
    assert run("turn off the table lamp and turn on the noguchi") == [
        ("off", None, ["light.table_lamp"]),
        ("on", None, ["light.noguchi"]),
    ]
    # One bad half sinks the whole thing rather than doing half a request.
    assert run("turn off the table lamp and the chandelier") is None


def test_ambiguous_names_are_refused():
    assert run("turn on the bedside lamp") is None
    # Two floor lamps, but only one is online, so that is the one meant.
    assert one("turn on the floor lamp")[2] == ["light.tolomeo"]
    both_online = [e if e.entity_id != "light.office_floor_lamp" else Entity(e.entity_id, e.name, e.area) for e in ENTITIES]
    assert resolve(parse("turn on the floor lamp")[0], both_online, AREAS) is None
    assert resolve(parse("turn on the floor lamp")[0], both_online, AREAS, "Living Room").entities[0].entity_id == "light.tolomeo"
    assert one("turn on both bedside lamps")[2] == ["light.bedside_be", "light.bedside_wife"]


@pytest.mark.parametrize(
    "utterance",
    [
        "is the table lamp on",
        "Is the table lamp on?",
        "what lights are on",
        "can you tell me if the noguchi is on",
        "how do I turn on the table lamp",
        "what's going on",
        "who won the race",
        "turn it off",
        "turn off the chandelier",
        "turn on the heater",  # climate is not a simple on/off target
        "set a timer for five minutes",
        "set the thermostat to 20",
        "set the table lamp to blue",
        "turn up the volume",
        "lower the volume",
        "play some music in the living room",
        "turn off everything",
        "put the kettle on",
        "tell me a joke about a lamp",
        "",
    ],
)
def test_not_handled(utterance):
    assert run(utterance) is None


def test_bare_form_requires_an_exact_name():
    # "tolomeo" alone is fine after a verb, but not in the verbless form.
    assert run("tolomeo off") is None
    assert one("noguchi lamp off") == ("off", None, ["light.noguchi"])


@pytest.mark.parametrize(
    "text, value",
    [("50", 50), ("0", 0), ("100", 100), ("fifty", 50), ("twenty five", 25), ("nineteen", 19),
     ("one hundred", 100), ("half", 50), ("101", None), ("blue", None), ("five minutes", None)],
)  # fmt: skip
def test_parse_percent(text, value):
    assert parse_percent(text) == value


def test_command_dataclass_defaults():
    assert Command("on", "lamp") == Command("on", "lamp", None, False)


# ---- room readings ---------------------------------------------------------

SENSORS = [
    Entity("sensor.bedroom_t", "Bedroom Temperature", "Bedroom", device_class="temperature"),
    Entity("sensor.bedroom_h", "Bedroom Humidity", "Bedroom", device_class="humidity"),
    Entity("sensor.bedroom_co2", "Bedroom CO2", "Bedroom", device_class="carbon_dioxide"),
    Entity("sensor.office_t", "Office Temperature", "Office", device_class="temperature"),
    Entity("sensor.office_h", "Office Humidity", "Office", device_class="humidity", available=False),
]

T, H = "temperature", "humidity"


@pytest.mark.parametrize(
    "utterance, measures, area",
    [
        ("What's the temperature in the bedroom?", (T,), "Bedroom"),
        ("What is the temperature and humidity in the living room?", (T, H), "Living Room"),
        ("What's the humidity and temperature in the office", (H, T), "Office"),
        ("How humid is the office?", (H,), "Office"),
        ("how warm is it in the kitchen", (T,), "Kitchen"),
        ("is it cold in the bedroom right now", (T,), "Bedroom"),
        ("tell me the bedroom's temperature", (T,), "Bedroom"),
        ("Could you tell me how humid it is in the bedroom?", (H,), "Bedroom"),
        ("bedroom temperature", (T,), "Bedroom"),
        ("is it humid in the leaving room", (H,), "Living Room"),
        # No room named: the room the question was asked in.
        ("What's the temperature?", (T,), None),
        ("what's the temperature and humidity in here", (T, H), None),
        ("how warm is this room", (T,), None),
    ],
)
def test_reading_questions(utterance, measures, area):
    assert parse_reading(utterance, AREAS) == ReadingQuery(measures, area)


@pytest.mark.parametrize(
    "utterance",
    [
        "what's the temperature in Lisbon",
        "what's the temperature outside",
        "what will the temperature be tomorrow",
        "how hot will it be on Friday in the bedroom",
        "set the temperature in the office to 20",
        "turn the temperature up in the bedroom",
        "how hot is the oven",
        "what temperature should I set the thermostat to",
        "what's the temperature of the heater",
        "what's the humidity like on Mars",
        "turn on the table lamp",
        "is the table lamp on",
        "",
    ],
)
def test_not_a_room_reading(utterance):
    assert parse_reading(utterance, AREAS) is None


def test_sensors_for_picks_by_room_and_kind():
    found = sensors_for(ReadingQuery((T, H), "Bedroom"), "Bedroom", SENSORS)
    assert {m: [e.entity_id for e in s] for m, s in found.items()} == {T: ["sensor.bedroom_t"], H: ["sensor.bedroom_h"]}
    # An offline sensor counts as no sensor.
    found = sensors_for(ReadingQuery((T, H), "Office"), "Office", SENSORS)
    assert [e.entity_id for e in found[T]] == ["sensor.office_t"] and found[H] == []
    assert sensors_for(ReadingQuery((T,), "Kitchen"), "Kitchen", SENSORS) == {T: []}


def test_describe_reading():
    assert describe_reading("Bedroom", {T: 18.34, H: 51.38}) == "The bedroom is 18 degrees with 51 percent humidity."
    assert describe_reading("Living Room", {T: 20.6}) == "The living room is 21 degrees."
    assert describe_reading("Bedroom", {H: 51.38}) == "The bedroom humidity is 51 percent."
    assert describe_reading("Office", {T: 21.0, H: None}) == "The office is 21 degrees. There is no humidity sensor there."
    assert describe_reading("Kitchen", {T: None}) == "There is no temperature sensor in the kitchen."
    assert describe_reading("Kitchen", {T: None, H: None}) == "There is no temperature or humidity sensor in the kitchen."


@pytest.mark.parametrize(
    "utterance, items",
    [
        # As transcribed by Parakeet; Home Assistant made this one item.
        (
            "Add milk, bananas, vanilla extract and prosciutto to the shopping list.",
            ["milk", "bananas", "vanilla extract", "prosciutto"],
        ),
        ("Add eggs to the shopping list.", ["eggs"]),
        ("add milk and eggs to my grocery list", ["milk", "eggs"]),
        ("Put milk, eggs, and bread on the groceries list", ["milk", "eggs", "bread"]),
        ("Hey, can you please add some milk and a dozen eggs to our shopping list, please?", ["milk", "dozen eggs"]),
        ("I'd like you to add milk to the shopping list", ["milk"]),
        ("Add to the shopping list: milk, eggs plus bread.", ["milk", "eggs", "bread"]),
        ("Add milk to the shopping list and add eggs to the shopping list.", ["milk", "eggs"]),
        # "Groceries" as Parakeet spells it; these went to the LLM, which said
        # "Added ..." without adding anything
        (
            "Add to the grocery's list eggs, vanilla ice cream, gouda cheese, and ice scraper.",
            ["eggs", "vanilla ice cream", "gouda cheese", "ice scraper"],
        ),
        ("Add mint to the groceries’ list", ["mint"]),
        ("Add mint and pistachios to the grocery-list", ["mint", "pistachios"]),
        ("Add mint to my groceries", ["mint"]),
        ("Add to groceries: mint, pistachios", ["mint", "pistachios"]),
        # One product, even with "and" in its name
        ("Add half and half and eggs to the shopping list", ["half and half", "eggs"]),
        ("Add milk, mac & cheese and bread to the shopping list", ["milk", "mac & cheese", "bread"]),
        ("Add Ben and Jerry's and salt and vinegar chips to the shopping list", ["Ben and Jerry's", "salt and vinegar chips"]),
        ("Add salt and pepper to the shopping list", ["salt", "pepper"]),
        # Names are kept as transcribed
        ("Add jalape\u00f1os, 2% milk and M&Ms to the shopping list", ["jalape\u00f1os", "2% milk", "M&Ms"]),
        ("Add 1,000 napkins and hot sauce to the shopping list", ["1,000 napkins", "hot sauce"]),
        ("Add candy and sandwiches to the shopping list", ["candy", "sandwiches"]),
    ],
)  # fmt: skip
def test_list_add(utterance, items):
    assert parse_list_add(utterance) == items


@pytest.mark.parametrize(
    "utterance",
    [
        "What is on the shopping list?",
        "Did you add milk to the shopping list?",
        "Don't add milk to the shopping list",
        "Remove milk from the shopping list",
        "Add call the dentist to my to-do list",
        "Add milk to the shopping list and turn off the lamp",
        "Add milk to my to-do list and eggs to the shopping list",
        "Add to the shopping list",
        "Turn off the kitchen lights",
        "",
    ],
)
def test_not_a_list_add(utterance):
    assert parse_list_add(utterance) is None
