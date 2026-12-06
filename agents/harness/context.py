"""What a model sees of the conversation so far.

History comes from our own ``voice_turn`` table, already masked at write time. Only the
utterance being answered right now is passed raw, because the coordinator must read a
date of birth and the specialist may need digits the caller just dictated.
"""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.models import VoiceTurn

COORDINATOR_TURNS = 6
SPECIALIST_TURNS = 10
_SPEAKER = {"CUSTOMER": "Caller", "AGENT": "Assistant", "SYSTEM": "System"}


def history_block(session: Session, voice_session_id: str, *, exclude_turn_id: str | None,
                  max_turns: int, since_seq: int | None = None) -> str:
    stmt = select(VoiceTurn).where(VoiceTurn.session_id == voice_session_id)
    if exclude_turn_id:
        stmt = stmt.where(VoiceTurn.turn_id != exclude_turn_id)
    if since_seq is not None:
        stmt = stmt.where(VoiceTurn.sequence_no >= since_seq)
    rows = list(session.scalars(stmt.order_by(VoiceTurn.sequence_no.desc()).limit(max_turns)))
    rows.reverse()
    return "\n".join(f"{_SPEAKER.get(r.speaker, r.speaker)}: {r.text}" for r in rows)


DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_FOUR = re.compile(r"(?<!\d)\d{4}(?!\d)")


def four_digit_mentions(session: Session, voice_session_id: str, *, since_seq: int | None,
                        exclude_turn_id: str | None, current: str | None = None,
                        ignore: set[str] | None = None) -> list[str]:
    """The four-digit numbers in the caller's *newest* utterance that has any (for a card:
    probably its last four digits). Newest wins, so a correction replaces what was said before.
    A lookup key, never a fact: ``list_cards`` still has to find a card that matches. Years are
    skipped, and what was said to verify never gets here (it is not stored, nor passed in)."""
    stmt = select(VoiceTurn.text).where(VoiceTurn.session_id == voice_session_id,
                                        VoiceTurn.speaker == "CUSTOMER")
    if exclude_turn_id:
        stmt = stmt.where(VoiceTurn.turn_id != exclude_turn_id)
    if since_seq is not None:
        stmt = stmt.where(VoiceTurn.sequence_no >= since_seq)
    texts = list(session.scalars(stmt.order_by(VoiceTurn.sequence_no)))
    if current:
        texts.append(current)
    for text in reversed(texts):
        found: list[str] = []
        for number in _FOUR.findall((text or "").translate(DEVANAGARI_DIGITS)):
            if (not 1900 <= int(number) <= 2100 and number not in found
                    and number not in (ignore or ())):
                found.append(number)
        if found:
            return found
    return []


def user_message(history: str, current: str, *extra: str) -> str:
    parts = []
    if history:
        parts.append(f"RECENT CONVERSATION (oldest first):\n{history}")
    parts.extend(line for line in extra if line)
    parts.append(f"THE CALLER JUST SAID:\n{current}")
    return "\n\n".join(parts)
