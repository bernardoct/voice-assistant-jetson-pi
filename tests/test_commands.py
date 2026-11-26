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

from commands import Command, Entity, parse, parse_percent, resolve  # noqa: E402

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
