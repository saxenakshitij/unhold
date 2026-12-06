"""Customer journeys: the real problems each specialist must solve.

``specs/journeys/<agent>.yaml``, written before any prompt or specification. Specs name the
journeys they serve and eval cases are written per journey and language, so a specialist is
measured against what callers actually say rather than against the names of its tools.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

import yaml

from cms.core.config import BASE_DIR

JOURNEYS_DIR = BASE_DIR / "specs" / "journeys"
LANGUAGE_KEYS = ("en", "hi", "hinglish")
#: pseudo-intents the coordinator handles itself
SPECIAL_CODES = {"GREETING", "GENERAL", "CLOSING", "HUMAN"}
_ID = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")


@lru_cache(maxsize=None)
def load(agent: str) -> dict[str, dict[str, Any]]:
    path = JOURNEYS_DIR / f"{agent}.yaml"
    if not path.is_file():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {j["id"]: j for j in raw.get("journeys", [])}


def reload() -> None:
    load.cache_clear()


def agents() -> list[str]:
    return sorted(p.stem for p in JOURNEYS_DIR.glob("*.yaml"))


def all_ids() -> set[str]:
    return {jid for agent in agents() for jid in load(agent)}


def problems(agent: str) -> list[str]:
    from cms.domain.catalogue import BY_CODE
    from cms.domain.request_specs import owners

    found: list[str] = []
    journeys = load(agent)
    if not journeys:
        return [f"{agent}: no journeys"]
    owned = {c for c, sheet in owners().items() if sheet.agent_id == agent}
    for jid, j in journeys.items():
        if not _ID.match(jid) or not jid.startswith(agent.split("_")[0] + "."):
            found.append(f"{jid}: id must look like {agent.split('_')[0]}.something")
        for key in ("title", "signals", "codes", "steps", "must", "must_not", "outcome"):
            if not j.get(key):
                found.append(f"{jid}: missing {key}")
        said = j.get("said") or {}
        for lang in LANGUAGE_KEYS:
            if not said.get(lang):
                found.append(f"{jid}: no example in {lang}")
        for code in j.get("codes", []):
            if agent == "coordinator":                 # it routes: any catalogue code, or a special one
                if code not in BY_CODE and code not in SPECIAL_CODES:
                    found.append(f"{jid}: unknown code {code}")
            elif code not in BY_CODE:
                found.append(f"{jid}: unknown code {code}")
            elif code not in owned and BY_CODE[code].category != "COMPLAINT":
                found.append(f"{jid}: {code} is not owned by {agent}")
    return found
