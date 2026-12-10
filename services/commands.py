"""Deterministic parsing of spoken smart-home commands and matching of spoken
names to Home Assistant entities.

Pure functions with no I/O, so the behaviour can be unit-tested. The rule
throughout is: act only on an unambiguous match, otherwise return None so the
caller can hand the utterance to something smarter. A missed command costs a
few seconds; a wrong device switched is worse.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

# Domains that homeassistant.turn_on / turn_off / toggle can act on sensibly.
SWITCHABLE_DOMAINS = {"light", "switch", "fan", "input_boolean", "media_player", "humidifier"}

BRIGHTNESS_STEP_PCT = 25

_FILLER_WORDS = {"the", "a", "an", "my", "our", "that", "this", "s"}
_LIGHT_WORDS = {"light", "lights", "lamp", "lamps"}
_GENERIC = "light"

# Fuzzy matching is the last resort, for speech-to-text slips such as
# "no gucci" for "Noguchi". It must be clearly better than the runner-up.
_FUZZY_MIN_RATIO = 0.84
_FUZZY_MIN_MARGIN = 0.10
_FUZZY_MIN_LENGTH_RATIO = 0.80


@dataclass(frozen=True)
class Entity:
    entity_id: str
    name: str
    area: str | None = None
    aliases: tuple[str, ...] = ()
    available: bool = True
    can_switch: bool = True  # False for e.g. a speaker with no on/off
    device_class: str | None = None  # "temperature", "humidity", ... for sensors

    @property
    def domain(self) -> str:
        return self.entity_id.split(".", 1)[0]


@dataclass(frozen=True)
class Command:
    action: str  # "on", "off", "toggle", "brightness", "dim", "brighten"
    target: str  # the spoken target phrase, normalized
    value: int | None = None  # brightness percent for "brightness"
    strict: bool = False  # only exact name matches may satisfy this command


@dataclass(frozen=True)
class ReadingQuery:
    measures: tuple[str, ...]  # "temperature" and/or "humidity", in the order asked
    area: str | None  # None: the room the question was asked in


@dataclass(frozen=True)
class Resolution:
    command: Command
    entities: tuple[Entity, ...]
    unavailable: tuple[Entity, ...] = ()


# --------------------------------------------------------------------------
# Text normalization
# --------------------------------------------------------------------------


def normalize(text: str) -> str:
    """Lowercase ASCII words separated by single spaces."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    text = text.replace("%", " percent ")
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return " ".join(text.split())


def _tokens(text: str) -> tuple[str, ...]:
    """Canonical tokens: fillers dropped, every light/lamp word made the same."""
    out = []
    for word in normalize(text).split():
        if word in _FILLER_WORDS:
            continue
        out.append(_GENERIC if word in _LIGHT_WORDS else word)
    return tuple(out)


def _key(tokens: tuple[str, ...]) -> str:
    # Joined without spaces so "counter top" equals "countertop".
    return "".join(tokens)


def _core(tokens: tuple[str, ...]) -> tuple[str, ...]:
    """Tokens without a trailing light/lamp word: 'noguchi lamp' -> 'noguchi'."""
    if len(tokens) > 1 and tokens[-1] == _GENERIC:
        return tokens[:-1]
    return tokens


_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19,
}  # fmt: skip
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90,
}  # fmt: skip


def parse_percent(text: str) -> int | None:
    """'50', 'fifty', 'twenty five', 'one hundred', 'half' -> 0..100, else None."""
    text = text.strip()
    if text.isdigit():
        value = int(text)
    elif text in ("hundred", "a hundred", "one hundred", "full", "max", "maximum"):
        value = 100
    elif text == "half":
        value = 50
    else:
        words = text.split()
        if not words or len(words) > 2:
            return None
        if len(words) == 1 and words[0] in _UNITS:
            value = _UNITS[words[0]]
        elif words[0] in _TENS and (len(words) == 1 or words[1] in _UNITS and _UNITS[words[1]] < 10):
            value = _TENS[words[0]] + (_UNITS[words[1]] if len(words) == 2 else 0)
        else:
            return None
    return value if 0 <= value <= 100 else None


# --------------------------------------------------------------------------
# Command grammar
# --------------------------------------------------------------------------

_LEADING_POLITENESS = re.compile(
    r"^(?:(?:hey|ok|okay|please|kindly|just|now|and|can you|could you|would you|will you|"
    r"i want you to|i need you to|i would like you to|i d like you to|go ahead and) )+"
)
_TRAILING_POLITENESS = re.compile(r"(?: (?:please|thanks|thank you|for me|now|right now))+$")

# A question is never a command; "is the lamp on" must not switch the lamp on.
_QUESTION_START = re.compile(
    r"^(?:is|are|was|were|what|whats|which|who|whos|when|where|why|how|do|does|did|"
    r"can|could|will|would|should|has|have|tell me|let me know)\b"
)

_NUM = r"\d{1,3}|[a-z]+(?: [a-z]+)?"
_VERB = r"(?:turn|switch|flip|put|power)"

# Tried in order against the whole utterance. (action, pattern, strict)
_PATTERNS: tuple[tuple[str, re.Pattern, bool], ...] = tuple(
    (action, re.compile(pattern), strict)
    for action, pattern, strict in (
        ("brightness", rf"(?:set|change|adjust) (?:the )?brightness (?:of|for|on|in) (?P<target>.+?) (?:to|at) (?P<value>{_NUM})(?: percent)?", False),
        ("brightness", rf"(?:set|change|adjust|turn|put|dim|brighten|make|bring) (?P<target>.+?) (?:brightness )?(?:down |up )?(?:to|at) (?P<value>{_NUM})(?: percent)?(?: brightness)?", False),
        ("brightness", rf"(?P<target>.+?) (?:to|at) (?P<value>{_NUM}) percent(?: brightness)?", True),
        ("dim", r"(?:dim|darken) (?P<target>.+)", False),
        ("dim", r"(?:make|turn) (?P<target>.+) (?:dimmer|darker|down)", False),
        ("brighten", r"brighten (?P<target>.+)", False),
        ("brighten", r"(?:make|turn) (?P<target>.+) (?:brighter|up)", False),
        ("onoff", rf"{_VERB} (?P<state>on|off) (?P<target>.+)", False),
        ("onoff", rf"{_VERB} (?P<target>.+) (?P<state>on|off)", False),
        ("off", r"(?:shut|power) (?:off|down) (?P<target>.+)", False),
        ("off", r"shut (?P<target>.+) (?:off|down)", False),
        ("off", r"kill (?P<target>.+)", False),
        ("toggle", r"toggle (?P<target>.+)", False),
        # Bare "table lamp off": no verb to anchor on, so require an exact name.
        ("onoff", r"(?P<target>.+) (?P<state>on|off)", True),
    )
)  # fmt: skip

_COMPOUND_SPLIT = re.compile(r" (?:and then|and also|then|and) ")
_TARGET_SPLIT = re.compile(r" (?:and|plus) ")


def _parse_single(text: str) -> Command | None:
    for action, pattern, strict in _PATTERNS:
        match = pattern.fullmatch(text)
        if not match:
            continue
        target = match.group("target").strip()
        if action == "brightness":
            # The greedy number group can swallow a trailing unit word.
            value = parse_percent(re.sub(r"(?: percent| brightness)+$", "", match.group("value")))
            if value is None:
                continue
            return Command("brightness", target, value, strict)
        if action == "onoff":
            return Command(match.group("state"), target, strict=strict)
        return Command(action, target, strict=strict)
    return None


def parse(utterance: str) -> list[Command] | None:
    """Parse an utterance into commands, or None if it is not clearly a command."""
    text = normalize(utterance)
    text = _LEADING_POLITENESS.sub("", text)
    text = _TRAILING_POLITENESS.sub("", text)
    if not text or _QUESTION_START.match(text):
        return None

    # "turn off the lamp and turn on the fan": every part must stand alone.
    parts = _COMPOUND_SPLIT.split(text)
    if len(parts) > 1:
        commands = [_parse_single(_LEADING_POLITENESS.sub("", part)) for part in parts]
        if all(commands):
            return commands  # type: ignore[return-value]

    command = _parse_single(text)
    return [command] if command else None


# --------------------------------------------------------------------------
# Name resolution
# --------------------------------------------------------------------------


def _is_light_like(entity: Entity) -> bool:
    """Lights, plus switches whose name says they are one ('Countertop light')."""
    if entity.domain == "light":
        return True
    tokens = _tokens(entity.name)
    return entity.domain == "switch" and bool(tokens) and tokens[-1] == _GENERIC


def _name_variants(entity: Entity) -> set[tuple[str, ...]]:
    """Every way an entity may be referred to, as canonical token tuples."""
    raw = [entity.name, *entity.aliases]
    # "Artemide Tolomeo Mega (Living Room Floor Lamp)" is known by either part.
    for name in list(raw):
        match = re.fullmatch(r"\s*(.*?)\s*\((.+)\)\s*", name)
        if match:
            raw.extend(part for part in match.groups() if part)
    variants = {_tokens(name) for name in raw}
    # "Office floor lamp" in the Office is also just "floor lamp" there.
    if entity.area:
        area = _tokens(entity.area)
        for tokens in list(variants):
            if len(tokens) > len(area) and tokens[: len(area)] == area:
                variants.add(tokens[len(area) :])
    variants.discard(())
    return variants


def _match_name(phrase: str, candidates: list[Entity], strict: bool) -> list[Entity]:
    """Entities the phrase names, best tier only. More than one means ambiguous."""
    tokens = _tokens(phrase)
    if not tokens or tokens == (_GENERIC,):
        return []
    key, core = _key(tokens), _key(_core(tokens))
    says_light = _core(tokens) != tokens
    variants = {entity.entity_id: _name_variants(entity) for entity in candidates}

    def matching(predicate) -> list[Entity]:
        return [e for e in candidates if any(predicate(e, v) for v in variants[e.entity_id])]

    def light_word_optional(entity: Entity, variant: tuple[str, ...]) -> bool:
        # "the noguchi lamp" may mean a light called "Noguchi", but
        # "the humidifier light" must not mean the humidifier.
        return not says_light or _core(variant) != variant or entity.domain == "light"

    def same_but_for_light_word(entity: Entity, variant: tuple[str, ...]) -> bool:
        return _key(_core(variant)) == core and light_word_optional(entity, variant)

    # 1. The name as given.  2. The name give or take a trailing "light"/"lamp".
    for hits in (matching(lambda e, v: _key(v) == key), matching(same_but_for_light_word)):
        if hits:
            return hits
    if strict:
        return []

    # 3. A distinctive part of exactly one name: "tolomeo", "wife's bedside lamp".
    distinctive = set(tokens) - {_GENERIC}
    if distinctive:
        hits = matching(lambda e, v: set(tokens) <= set(v))
        if hits:
            return hits

    # 4. Close spelling, clearly ahead of every other entity.
    scored = []
    for entity in candidates:
        best = 0.0
        for variant in variants[entity.entity_id]:
            pairs = [(key, _key(variant))]
            if light_word_optional(entity, variant):
                pairs.append((core, _key(_core(variant))))
            for ours, theirs in pairs:
                shorter, longer = sorted((len(ours), len(theirs)))
                if longer and shorter / longer >= _FUZZY_MIN_LENGTH_RATIO:
                    best = max(best, SequenceMatcher(None, ours, theirs).ratio())
        scored.append((best, entity))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    if scored and scored[0][0] >= _FUZZY_MIN_RATIO:
        runner_up = scored[1][0] if len(scored) > 1 else 0.0
        if scored[0][0] - runner_up >= _FUZZY_MIN_MARGIN:
            return [scored[0][1]]
    return []


def _find_area(spoken: tuple[str, ...], areas: list[str]) -> str | None:
    """The room these tokens name, allowing a clear near miss ('leaving room')."""
    key = _key(spoken)
    scored = []
    for area in areas:
        theirs = _key(_tokens(area))
        if theirs == key:
            return area
        shorter, longer = sorted((len(key), len(theirs)))
        if longer and shorter / longer >= _FUZZY_MIN_LENGTH_RATIO:
            scored.append((SequenceMatcher(None, key, theirs).ratio(), area))
    scored.sort(reverse=True)
    if scored and scored[0][0] >= _FUZZY_MIN_RATIO:
        if len(scored) == 1 or scored[0][0] - scored[1][0] >= _FUZZY_MIN_MARGIN:
            return scored[0][1]
    return None


def _room_meant(phrase: str, areas: list[str]) -> str | None:
    """The room, if the phrase is a room or that room's lights and nothing more."""
    tokens = _tokens(phrase)
    match = re.fullmatch(r"(?:lights?|lamps?) (?:in|at|of|from|for) (?P<area>.+)", phrase)
    if match:
        return _find_area(_tokens(match.group("area")), areas)
    return _find_area(_core(tokens), areas)


def _split_area(phrase: str, areas: list[str]) -> tuple[str | None, str]:
    """Pull a room out of 'kitchen countertop light' or 'countertop light in the kitchen'."""
    by_length = sorted(areas, key=len, reverse=True)
    for area in by_length:
        spoken = normalize(area)
        match = re.fullmatch(rf"(?P<rest>.+?) (?:in|at|of|from|for) (?:the )?{re.escape(spoken)}", phrase)
        if match:
            return area, match.group("rest")
        if phrase.startswith(spoken + " "):
            return area, phrase[len(spoken) + 1 :]
    return None, phrase


def _lights(entities: list[Entity]) -> list[Entity] | None:
    """The lights of a group. Offline ones are skipped, not reported every time."""
    lights = [e for e in entities if _is_light_like(e)]
    return [e for e in lights if e.available] or lights or None


def _resolve_target(
    phrase: str, candidates: list[Entity], areas: list[str], default_area: str | None, strict: bool
) -> list[Entity] | None:
    """Entities one target phrase refers to, or None if unknown or ambiguous."""
    words = phrase.split()
    everything = False
    while words and words[0] in ("all", "every", "both", "of", *_FILLER_WORDS):
        everything = everything or words[0] in ("all", "every", "both")
        words.pop(0)
    phrase = " ".join(words)
    if not phrase:
        return None

    # "the lights": this room's if we know the room, the whole home if "all".
    if _tokens(phrase) == (_GENERIC,):
        if everything:
            return _lights(candidates)
        if default_area:
            return _lights([e for e in candidates if e.area == default_area])
        return None

    # "the living room" or "the living room lights" means that room's lights,
    # even when a speaker is also called "Living Room". Only a light with
    # exactly that name takes precedence over the room.
    room = _room_meant(phrase, areas)
    if room:
        key = _key(_tokens(phrase))
        named = [e for e in candidates if _is_light_like(e) and any(_key(v) == key for v in _name_variants(e))]
        return named if len(named) == 1 else _lights([e for e in candidates if e.area == room])

    # A full name wins over reading its first words as a room, so that
    # "office floor lamp" is the lamp of that name, not a search in the Office.
    hits = _match_name(phrase, candidates, strict)
    if len(hits) == 1:
        return hits
    if len(hits) > 1:
        lights = [e for e in hits if e.domain == "light"]
        if everything and len(lights) > 1:
            return lights  # "both bedside lamps", leaving helper switches alone
        local = [e for e in hits if default_area and e.area == default_area]
        if len(local) == 1:
            return local
        # Of two "floor lamps", the one that is offline cannot be the one meant.
        working = [e for e in hits if e.available]
        return working if len(working) == 1 else None

    area, rest = _split_area(phrase, areas)
    if area is None:
        return None
    hits = _match_name(rest, [e for e in candidates if e.area == area], strict)
    return hits if len(hits) == 1 else None


def resolve(
    command: Command, entities: list[Entity], areas: list[str], default_area: str | None = None
) -> Resolution | None:
    """Match a command's target to entities, or None if it cannot be done safely."""
    if command.action in ("brightness", "dim", "brighten"):
        candidates = [e for e in entities if e.domain == "light"]
    else:
        candidates = [e for e in entities if e.domain in SWITCHABLE_DOMAINS and e.can_switch]

    # Try the phrase whole first, in case a name itself contains "and".
    found = _resolve_target(command.target, candidates, areas, default_area, command.strict)
    if found is None:
        parts = _TARGET_SPLIT.split(command.target)
        if len(parts) < 2:
            return None
        found = []
        for part in parts:
            part_found = _resolve_target(part, candidates, areas, default_area, command.strict)
            if part_found is None:
                return None
            found.extend(part_found)

    unique = list({e.entity_id: e for e in found}.values())
    return Resolution(
        command,
        tuple(e for e in unique if e.available),
        tuple(e for e in unique if not e.available),
    )


# --------------------------------------------------------------------------
# Room readings: "what's the temperature and humidity in the bedroom"
# --------------------------------------------------------------------------

_MEASURE_WORDS = {
    "temperature": {"temperature", "temperatures", "temp", "warm", "hot", "cold", "cool", "chilly", "degrees"},
    "humidity": {"humidity", "humid", "dry", "damp", "muggy"},
}

# Words such a question is built from. Whatever is left over must be a room;
# anything else ("lisbon", "oven", "thermostat") means it is not ours to answer.
_READING_SCAFFOLD = {
    "what", "whats", "which", "is", "are", "was", "s", "the", "a", "an", "in", "at", "of", "for",
    "inside", "it", "its", "how", "and", "also", "plus", "with", "right", "now", "currently", "current",
    "moment", "tell", "me", "give", "us", "please", "can", "could", "you", "do", "does", "we", "have",
    "like", "feel", "feels", "there", "about", "level", "levels", "reading", "readings", "check",
    "my", "our", "i", "would", "to", "know", "hey", "ok", "okay", "many", "much", "percent",
}  # fmt: skip
_HERE_WORDS = {"here", "this", "room"}

# Outdoor and forecast questions belong to the weather tool, not a room sensor.
_NOT_A_ROOM_READING = {
    "outside", "outdoors", "outdoor", "weather", "forecast", "today", "tonight", "tomorrow",
    "yesterday", "week", "weekend", "monday", "tuesday", "wednesday", "thursday", "friday",
    "saturday", "sunday",
}  # fmt: skip
_SETTING_START = re.compile(r"^(?:set|change|turn|raise|lower|increase|decrease|make|put|adjust|keep|bring)\b")


def parse_reading(utterance: str, areas: list[str]) -> ReadingQuery | None:
    """Recognize a question about a room's temperature and/or humidity."""
    text = _LEADING_POLITENESS.sub("", normalize(utterance))
    words = text.split()
    if not words or _SETTING_START.match(text) or _NOT_A_ROOM_READING & set(words):
        return None

    measures = []
    for word in words:
        for measure, vocabulary in _MEASURE_WORDS.items():
            if word in vocabulary and measure not in measures:
                measures.append(measure)
    if not measures:
        return None

    asked_about = set().union(*_MEASURE_WORDS.values())
    rest = [w for w in words if w not in asked_about and w not in _READING_SCAFFOLD]
    if not rest or set(rest) <= _HERE_WORDS:
        return ReadingQuery(tuple(measures), None)
    area = _find_area(_tokens(" ".join(rest)), areas)
    return ReadingQuery(tuple(measures), area) if area else None


def sensors_for(query: ReadingQuery, area: str, entities: list[Entity]) -> dict[str, list[Entity]]:
    """The room's sensors for each measure asked about (possibly none)."""
    return {
        measure: [
            e
            for e in entities
            if e.domain == "sensor" and e.device_class == measure and e.area == area and e.available
        ]
        for measure in query.measures
    }


def describe_reading(area: str, values: dict[str, float | None]) -> str:
    """One spoken sentence. values maps each measure asked about to its reading,
    or to None when the room has no working sensor for it."""
    room = area.lower()
    temperature, humidity = values.get("temperature"), values.get("humidity")
    missing = [measure for measure, value in values.items() if value is None]

    if temperature is not None and humidity is not None:
        said = f"The {room} is {round(temperature)} degrees with {round(humidity)} percent humidity."
    elif temperature is not None:
        said = f"The {room} is {round(temperature)} degrees."
    elif humidity is not None:
        said = f"The {room} humidity is {round(humidity)} percent."
    else:
        return f"There is no {' or '.join(missing)} sensor in the {room}."
    if missing:
        said += f" There is no {missing[0]} sensor there."
    return said


# --------------------------------------------------------------------------
# Shopping list
# --------------------------------------------------------------------------

# Single products with "and" in their name. Anything not here is split, so add
# to it when something you buy is wrongly cut in two. Lowercase, with "and"
# ("&" and "n" are matched too).
KEEP_TOGETHER = (
    "half and half",
    "mac and cheese",
    "macaroni and cheese",
    "salt and vinegar",
    "salt and pepper chips",
    "sour cream and onion",
    "sweet and sour",
    "cookies and cream",
    "bread and butter pickles",
    "pork and beans",
    "ben and jerry",
    "arm and hammer",
    "head and shoulders",
    "m and m",
)

# These work on the text as transcribed, not on normalize()d text: its commas
# separate the items, and names keep their accents and apostrophes.
# Speech-to-text writes "groceries" as "grocery's" or "groceries'" too.
_LIST_NAME = r"(?:the |my |our )?(?:(?:shopping|grocer(?:y|ies)(?:['’]s?)?)[ -]list|groceries)"
_LIST_LEAD = (
    r"\W*(?:(?:hey|ok|okay|please|kindly|just|now|and|can you|could you|would you|will you|"
    r"i want you to|i need you to|i would like you to|i['\u2019]d like you to|go ahead and)\W+)*"
)
_LIST_TAIL = r"(?:[\s,]+(?:please|thanks|thank you|for me|now|right now))*[\s.!?]*"
_LIST_ADD = tuple(
    re.compile(_LIST_LEAD + pattern + _LIST_TAIL, re.IGNORECASE)
    for pattern in (
        rf"(?:add|put) (?P<items>.+?),? (?:to|on|onto|in) {_LIST_NAME}",
        rf"(?:add|put) (?:to|on|onto|in) {_LIST_NAME}[:,]? (?P<items>.+?)",
    )
)
# "add milk to the shopping list and add eggs to the shopping list"
_LIST_REPEAT = re.compile(
    rf",? (?:to|on|onto|in) {_LIST_NAME},? (?:and |then |also )*(?:add|put) ", re.IGNORECASE
)
_LIST_KEEP = re.compile(
    r"\b(?:" + "|".join(re.escape(k).replace(r"\ and\ ", r" (?:and|&|n) ") for k in KEEP_TOGETHER) + r")",
    re.IGNORECASE,
)
# A comma between digits is part of a number.
_LIST_SPLIT = re.compile(r"\s*[,;](?!\d)\s*|\s+(?:and|plus|&)\s+", re.IGNORECASE)
_LIST_SPLIT_PUNCTUATION = re.compile(r"\s*[,;](?!\d)\s*")
_LIST_ITEM_LEAD = re.compile(r"^(?:(?:and|plus|also|some|the|a|an)\s+)+", re.IGNORECASE)


def split_items(spoken: str, at_and: bool = True) -> list[str]:
    """"milk, eggs and half and half" -> ["milk", "eggs", "half and half"].
    With at_and False only commas and semicolons separate items."""
    # Hide the spaces of names that must survive the split.
    spoken = _LIST_KEEP.sub(lambda m: m.group().replace(" ", "\0"), spoken)
    items = []
    for part in (_LIST_SPLIT if at_and else _LIST_SPLIT_PUNCTUATION).split(spoken):
        item = _LIST_ITEM_LEAD.sub("", part.replace("\0", " ").strip(" .!?:\"")).strip()
        if item:
            items.append(item)
    return items


def join_names(names: list[str]) -> str:
    """["milk", "eggs", "bread"] -> "milk, eggs and bread", as it is spoken."""
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def parse_list_add(utterance: str) -> list[str] | None:
    """The items to put on the shopping list, or None if that is not the request."""
    text = " ".join(utterance.split())
    match = next((m for m in (p.fullmatch(text) for p in _LIST_ADD) if m), None)
    if not match:
        return None
    items = split_items(_LIST_REPEAT.sub(", ", match.group("items")))
    # A leftover mention of a list means the sentence was not understood.
    if not items or any(re.search(r"\blist\b", item, re.IGNORECASE) for item in items):
        return None
    return items
