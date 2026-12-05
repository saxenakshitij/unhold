"""Turn serialisation in the database.

A per-process lock cannot stop two workers handling the same call at once. The lease is a
single conditional UPDATE (identical in SQLite and Postgres): it succeeds for exactly one
caller, and expires so a crashed worker cannot lock a call forever. The final state write
is conditional on the lease owner *and* the session version, so a worker whose lease was
taken over cannot overwrite a newer turn.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import or_, update

from cms.core.db import session_scope
from cms.core.errors import Conflict
from cms.models import VoiceSession


def _now() -> datetime:
    return datetime.now(timezone.utc)


def acquire(voice_session_id: str, ttl_s: float, *, now: datetime | None = None) -> tuple[str, int]:
    """Take the turn. Returns (token, version). Raises 409 TURN_IN_PROGRESS otherwise."""
    now = now or _now()
    token = f"lease_{uuid.uuid4().hex[:24]}"
    with session_scope() as db:
        won = db.execute(
            update(VoiceSession)
            .where(VoiceSession.voice_session_id == voice_session_id,
                   or_(VoiceSession.turn_lease_until.is_(None),
                       VoiceSession.turn_lease_until < now))
            .values(turn_lease_owner=token, turn_lease_until=now + timedelta(seconds=ttl_s))
        ).rowcount
        if not won:
            raise Conflict("another turn on this call is still being processed",
                           code="TURN_IN_PROGRESS",
                           details={"voice_session_id": voice_session_id})
        version = db.get(VoiceSession, voice_session_id, populate_existing=True).version
    return token, version


def commit(voice_session_id: str, token: str, expected_version: int,
           fields: dict[str, Any]) -> bool:
    """Write the turn's final state and release the lease, only if this worker still owns
    the lease and no other turn has committed since. False means: do not trust this turn."""
    with session_scope() as db:
        won = db.execute(
            update(VoiceSession)
            .where(VoiceSession.voice_session_id == voice_session_id,
                   VoiceSession.turn_lease_owner == token,
                   VoiceSession.version == expected_version)
            .values(**fields, version=expected_version + 1, turn_lease_owner=None,
                    turn_lease_until=None)
        ).rowcount
    return bool(won)


def release(voice_session_id: str, token: str) -> None:
    """Give the lease back without committing state (an aborted turn)."""
    with session_scope() as db:
        db.execute(
            update(VoiceSession)
            .where(VoiceSession.voice_session_id == voice_session_id,
                   VoiceSession.turn_lease_owner == token)
            .values(turn_lease_owner=None, turn_lease_until=None))
