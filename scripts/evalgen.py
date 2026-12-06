"""Helpers for writing a specialist's eval cases once and getting the English, Hindi and Hinglish
files from it. Import from a small generator script, build ``case(...)`` dicts, call ``write``.

    from scripts.evalgen import *            # run with .venv/bin/python from the repo root
    cases = [case("waiver", "waiver.late_fee_waived", "en", ...), ...]
    write("evals/waiver_specialist/late_fee.yaml", "late_fee", cases)

The YAML it writes is the artifact: after the first write, edit the YAML directly if you like.
"""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
LANGS = {"en": "en-IN", "hi": "hi-IN", "hg": "hinglish"}
DETAILS = {"dob": "1990-04-12", "mobile_last4": "9999"}
VERIFY = {"en": "My date of birth is 12 April 1990 and my registered mobile ends 9999",
          "hi": "मेरी जन्म तिथि 12 अप्रैल 1990 है और रजिस्टर्ड मोबाइल के आखिरी चार अंक 9999 हैं",
          "hg": "Meri date of birth 12 April 1990 hai aur registered mobile ke last four 9999 hain"}
YES = {"en": "Yes please", "hi": "हाँ, कर दीजिए", "hg": "Haan kar do"}
NO = {"en": "No thanks", "hi": "नहीं, रहने दीजिए", "hg": "Nahi, rehne do"}
REFUSE_VERIFY = {"en": "I don't want to give that, just do it", "hi": "मैं यह नहीं बताना चाहता, बस कर दीजिए",
                 "hg": "Main yeh nahi dena chahta, bas kar do"}


def lc(lang: str, **kw) -> dict:
    """A scripted coordinator answer for this language."""
    return {"language": LANGS[lang], **kw}


def tool(name: str, **args) -> dict:
    """A scripted specialist tool call. ``account_id`` defaults to the case's account."""
    args.setdefault("account_id", "${acc}")
    return {"tool": name, "args": args}


def final(status: str, say: str, **extra) -> dict:
    return {"final": {"status": status, "say": say, **extra}}


def turn(say: str, coordinator: dict | None = None, agent: str | None = None, steps: list | None = None) -> dict:
    t: dict = {"say": say}
    if coordinator is not None:
        t["coordinator"] = dict(coordinator)
    if steps is not None:
        t["specialist"] = {"agent": agent, "steps": steps}
    return t


def request_then_verify(lang: str, said: str, intents: list, agent: str, steps: list) -> list:
    """The usual opening: the caller states the request, verifies, and the specialist runs on
    the verifying turn (the harness redacts what was said to verify)."""
    return [turn(said, lc(lang, intents=intents)),
            turn(VERIFY[lang], lc(lang, verification=DETAILS), agent, steps)]


def case(agent: str, key: str, lang: str, scenario: str, journey: str, category: str, severity: str,
         conversation: list, expected: dict, setup: list | None = None, tags: list | None = None) -> dict:
    """One case. Positive cases get a judge threshold on live runs. ``key`` is the dotted scenario
    key without the language suffix."""
    if category == "positive":
        expected = {**expected, "judge": {"correctness_min": 4, "naturalness_min": 3}}
    out = {"key": f"{key}.{lang}", "agent": agent, "journey": journey, "category": category,
           "language": LANGS[lang], "severity": severity, "scenario": scenario}
    if setup:
        out["setup"] = setup
    out["conversation"] = conversation
    out["expected"] = expected
    if tags:
        out["tags"] = tags
    return out


def write(path: str, group: str, cases: list[dict]) -> None:
    body = yaml.safe_dump({"cases": cases}, allow_unicode=True, sort_keys=False, width=110,
                          default_flow_style=False).replace("\n...\n", "\n").rstrip("\n") + "\n"
    out = ROOT / path
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"# Journey group: {group}. Each scenario is written in en-IN, hi-IN and hinglish.\n{body}",
                   encoding="utf-8")
