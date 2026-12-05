"""Fixed replies for when a model is unavailable or time is up, and the outcome sentences.

The wording lives in ``agents/locales/<id>/phrases.yaml`` (one file per language, checked for
completeness by ``locale.problems``); this module is the single way the harness reads it.
"""
from __future__ import annotations

from agents.harness import locale


def say(key: str, mode: str = "en-IN", **fmt: str) -> str:
    return locale.text(key, mode, **fmt)
