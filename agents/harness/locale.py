"""Locale packs: everything language-specific lives in data, not code.

A locale is a folder under ``agents/locales/<id>/``:

* ``locale.yaml``       id, name, script, fallback, speech codes, number words, calendar
* ``phrases.yaml``      fixed replies (used when a model is unavailable or time is up) and the
                        outcome sentences; ``{placeholders}`` are filled by the harness
* ``request_names.yaml`` spoken names of each request, for read-backs and outcomes
* ``glossary.yaml``     preferred spoken terms for domain concepts (shown to the agents)
* any other ``*.yaml``  extra tables (e.g. ``readbacks.yaml``, added with the request specs)

Adding a language is a new folder plus a persona prompt component plus passing
``problems()``; no code changes. English (India) is the reference: every other locale must
have every key it has, with the same placeholders. A missing key falls back along the
locale's ``fallback`` chain and is logged, and a release with gaps is refused.

Behavioural instructions stay English and shared; this module is only for what a caller
reads or hears: wording, names, numbers, dates.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import string
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

LOCALES_DIR = Path(__file__).resolve().parents[1] / "locales"
REFERENCE = "en-IN"

#: The tables every locale must carry, besides locale.yaml.
REQUIRED_TABLES = ("phrases", "request_names", "glossary")


@dataclass(frozen=True)
class Locale:
    id: str
    name: str
    script: str
    fallback: str | None
    stt: str
    tts: str
    numbers: dict[str, Any]
    calendar: dict[str, Any]
    tables: dict[str, dict[str, str]]
    hash: str = ""
    aliases: tuple[str, ...] = field(default_factory=tuple)

    def table(self, name: str) -> dict[str, str]:
        return self.tables.get(name, {})


def _load(directory: Path) -> Locale:
    meta = yaml.safe_load((directory / "locale.yaml").read_text(encoding="utf-8")) or {}
    tables: dict[str, dict[str, str]] = {}
    for path in sorted(directory.glob("*.yaml")):
        if path.name != "locale.yaml":
            tables[path.stem] = {str(k): str(v) for k, v in
                                 (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).items()}
    speech = meta.get("speech") or {}
    digest = hashlib.sha256(json.dumps(
        {"meta": meta, "tables": tables}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return Locale(
        id=meta["id"], name=meta.get("name", meta["id"]), script=meta.get("script", ""),
        fallback=meta.get("fallback"), stt=speech.get("stt", meta["id"]),
        tts=speech.get("tts", meta["id"]), numbers=meta.get("numbers") or {},
        calendar=meta.get("calendar") or {}, tables=tables, hash=digest,
        aliases=tuple(meta.get("aliases") or ()))


@lru_cache(maxsize=1)
def registry() -> dict[str, Locale]:
    found = {}
    for directory in sorted(LOCALES_DIR.iterdir()):
        if (directory / "locale.yaml").is_file():
            loc = _load(directory)
            found[loc.id] = loc
    return found


def reload() -> None:
    """Forget the cached packs (tests, or after an edit in a running process)."""
    registry.cache_clear()
    _WARNED.clear()


def ids() -> tuple[str, ...]:
    return tuple(registry())


def get(locale_id: str) -> Locale:
    return registry().get(normalise(locale_id)) or registry()[REFERENCE]


def normalise(language: str | None) -> str:
    """A language tag the registry knows, else the reference locale."""
    reg = registry()
    if language in reg:
        return language  # type: ignore[return-value]
    text = (language or "").strip()
    for loc in reg.values():
        if text.lower() == loc.id.lower() or text.lower() in {a.lower() for a in loc.aliases}:
            return loc.id
    base = text.split("-")[0].lower()
    for loc in reg.values():
        if base and loc.id.split("-")[0].lower() == base:
            return loc.id
    return REFERENCE


#: ISO 15924 script code -> the word Unicode uses in character names.
_SCRIPT_WORDS = {"Deva": "DEVANAGARI", "Beng": "BENGALI", "Taml": "TAMIL", "Telu": "TELUGU",
                 "Gujr": "GUJARATI", "Knda": "KANNADA", "Mlym": "MALAYALAM", "Guru": "GURMUKHI",
                 "Orya": "ORIYA", "Arab": "ARABIC"}


def locale_for_script(text: str) -> str | None:
    """The locale a caller is speaking, when their words are written in a script only one locale
    uses (Devanagari is always Hindi here). None for Latin text: English and Hinglish share it,
    so a model decides. Deterministic where it can be: a wrong guess changes every word the
    caller hears."""
    # letters and the vowel signs that Indic scripts write as combining marks
    letters = [ch for ch in text if unicodedata.category(ch)[0] in "LM"]
    if not letters:
        return None
    counts: dict[str, int] = {}
    for ch in letters:
        word = unicodedata.name(ch, "").split(" ")[0]
        counts[word] = counts.get(word, 0) + 1
    counts.pop("LATIN", None)
    if not counts:
        return None
    word, n = max(counts.items(), key=lambda kv: kv[1])
    # Hindi is often spoken with English words in it, so a third of the letters is enough
    if n < len(letters) * 0.3:
        return None
    matches = [loc.id for loc in registry().values() if _SCRIPT_WORDS.get(loc.script) == word]
    return matches[0] if len(matches) == 1 else None


def pack_hash(locale_id: str) -> str:
    return get(locale_id).hash


# ---------------------------------------------------------------------------
# lookup with fallback
# ---------------------------------------------------------------------------
_WARNED: set[tuple[str, str, str]] = set()


def _chain(locale_id: str) -> list[Locale]:
    chain, seen = [], set()
    loc: Locale | None = get(locale_id)
    while loc is not None and loc.id not in seen:
        chain.append(loc)
        seen.add(loc.id)
        loc = registry().get(loc.fallback) if loc.fallback else None
    if REFERENCE not in seen:
        chain.append(registry()[REFERENCE])
    return chain


def lookup(table: str, key: str, locale_id: str) -> str | None:
    """The text for ``key`` in ``locale_id``, falling back (and logging once) when the pack
    has a gap. ``None`` if no locale in the chain has it."""
    chain = _chain(locale_id)
    for position, loc in enumerate(chain):
        value = loc.table(table).get(key)
        if value is not None:
            if position:
                mark = (table, key, chain[0].id)
                if mark not in _WARNED:
                    _WARNED.add(mark)
                    logger.warning("locale %s has no %s.%s; using %s", chain[0].id, table, key,
                                   loc.id)
            return value
    return None


def text(key: str, locale_id: str = REFERENCE, **fmt: Any) -> str:
    value = lookup("phrases", key, locale_id)
    if value is None:
        raise KeyError(f"no phrase {key}")
    return value.format(**fmt) if fmt else value


def request_name(code: str, locale_id: str = REFERENCE, default: str = "") -> str:
    return lookup("request_names", code, locale_id) or default or code.replace("_", " ").title()


def term(concept: str, locale_id: str = REFERENCE) -> str:
    return lookup("glossary", concept, locale_id) or concept.replace("_", " ")


# ---------------------------------------------------------------------------
# number rendering (what a caller hears read out)
# ---------------------------------------------------------------------------
def indian_group(value: int) -> str:
    """12,34,567 style grouping."""
    digits = str(abs(int(value)))
    if len(digits) <= 3:
        out = digits
    else:
        head, tail = digits[:-3], digits[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        out = ",".join(parts + [tail])
    return ("-" if int(value) < 0 else "") + out


def _grouped(value: int, loc: Locale) -> str:
    return indian_group(value) if loc.numbers.get("grouping", "indian") == "indian" else f"{value:,}"


def amount(paise: int, locale_id: str = REFERENCE) -> str:
    """4,52,050 paise -> '4,520 rupees and 50 paise' (words from the locale)."""
    loc = get(locale_id)
    sign = "minus " if paise < 0 and loc.id == REFERENCE else ""
    rupees, paisa = divmod(abs(int(paise)), 100)
    one, many = loc.numbers.get("rupee", ["rupee", "rupees"])
    p_one, p_many = loc.numbers.get("paise", ["paisa", "paise"])
    out = f"{sign}{_grouped(rupees, loc)} {one if rupees == 1 else many}"
    if paisa:
        out += f" {loc.numbers.get('and', 'and')} {paisa} {p_one if paisa == 1 else p_many}"
    return out


def percent(value: Decimal | float | int | str, locale_id: str = REFERENCE) -> str:
    loc = get(locale_id)
    number = Decimal(str(value)).normalize()
    shown = f"{number:f}"
    return f"{shown} {loc.numbers.get('percent', 'percent')}"


def spoken_date(day: date, locale_id: str = REFERENCE, today: date | None = None) -> str:
    """'5 December' within the current year, '5 December 2027' otherwise."""
    loc = get(locale_id)
    months = loc.calendar.get("months") or get(REFERENCE).calendar["months"]
    month = months[day.month - 1]
    show_year = today is not None and day.year != today.year
    pattern = loc.calendar.get("date_with_year" if show_year else "date") or "{day} {month} {year}"
    return pattern.format(day=day.day, month=month, year=day.year)


def duration_hours(hours: int, locale_id: str = REFERENCE) -> str:
    """4 -> '4 hours'; 48 -> '2 days' (whole days from a day up, in the locale's words)."""
    loc = get(locale_id)
    if hours >= 24 and hours % 24 == 0:
        count, (one, many) = hours // 24, loc.numbers.get("day", ["day", "days"])
    else:
        count, (one, many) = hours, loc.numbers.get("hour", ["hour", "hours"])
    return f"{count} {one if count == 1 else many}"


def digits(value: str, locale_id: str = REFERENCE) -> str:
    """'4242' -> '4 2 4 2' so speech reads digits, not 'four thousand two hundred...'."""
    sep = get(locale_id).numbers.get("digit_separator", " ")
    return sep.join(ch for ch in str(value) if ch.isalnum())


def reference(ref: str | int, locale_id: str = REFERENCE) -> str:
    """A request number read out in groups of four, with a pause between groups."""
    raw = re.sub(r"[^0-9A-Za-z]", "", str(ref))
    groups = [raw[i:i + 4] for i in range(0, len(raw), 4)]
    return ", ".join(digits(g, locale_id) for g in groups)


# ---------------------------------------------------------------------------
# completeness: a pack with gaps is never released
# ---------------------------------------------------------------------------
_FIELDS = string.Formatter()


def _fields(template: str) -> set[str]:
    return {name for _, name, _, _ in _FIELDS.parse(template) if name}


def required_request_codes() -> list[str]:
    from cms.domain.catalogue import BY_CODE

    return sorted(c for c, e in BY_CODE.items() if e.category != "QUERY")


def problems(locale_id: str) -> list[str]:
    """Everything missing or inconsistent in one pack, against the reference locale."""
    reg = registry()
    loc = reg.get(locale_id)
    if loc is None:
        return [f"unknown locale {locale_id}"]
    ref = reg[REFERENCE]
    found: list[str] = []
    if loc.fallback is not None and loc.fallback not in reg:
        found.append(f"fallback {loc.fallback} is not a known locale")
    months = loc.calendar.get("months") or []
    if len(months) != 12:
        found.append("calendar.months must list 12 names")
    for name in ("date", "date_with_year"):
        if not loc.calendar.get(name):
            found.append(f"calendar.{name} is missing")
    for word in ("rupee", "paise", "and", "percent", "hour", "day"):
        if not loc.numbers.get(word):
            found.append(f"numbers.{word} is missing")
    for table in set(ref.tables) | set(REQUIRED_TABLES):
        mine, theirs = loc.table(table), ref.table(table)
        for key in sorted(set(theirs) - set(mine)):
            found.append(f"{table}.{key} is missing")
        if loc.id != REFERENCE:
            for key in sorted(set(mine) - set(theirs)):
                found.append(f"{table}.{key} is not in the reference locale")
        for key in sorted(set(mine) & set(theirs)):
            if _fields(mine[key]) != _fields(theirs[key]):
                found.append(f"{table}.{key} uses placeholders {sorted(_fields(mine[key]))}, "
                             f"expected {sorted(_fields(theirs[key]))}")
    for code in required_request_codes():
        if code not in loc.table("request_names"):
            found.append(f"request_names.{code} is missing")
    return found


def all_problems() -> dict[str, list[str]]:
    return {i: p for i in registry() if (p := problems(i))}


def language_modes() -> tuple[str, ...]:
    return ids()
