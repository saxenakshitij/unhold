"""What a model sees of the conversation so far.

History comes from our own ``voice_turn`` table, already masked at write time. Only the
utterance being answered right now is passed raw, because the coordinator must read a
date of birth and the specialist may need digits the caller just dictated.
"""
from __future__ import annotations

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


def user_message(history: str, current: str, *extra: str) -> str:
    parts = []
    if history:
        parts.append(f"RECENT CONVERSATION (oldest first):\n{history}")
    parts.extend(line for line in extra if line)
    parts.append(f"THE CALLER JUST SAID:\n{current}")
    return "\n\n".join(parts)
