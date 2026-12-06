"""Transcript retention.

Purged after ``CMS_TRANSCRIPT_RETENTION_DAYS``: turns, tool-call traces, spans, and
expired customer memory.

Kept: the session itself (summary, outcome, totals), ``voice_action`` (the dashboard
footprint), ``operation`` and every CMS record. Foreign keys are designed for this:
traces cascade with their turn, while ``voice_action.tool_call_id`` and
``customer_memory.source_session_id`` are ``SET NULL`` so a purge can never fail on,
or take with it, a record that must survive.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete
from sqlalchemy.orm import Session

from cms.core.config import settings
from cms.models import VoiceTurn
from cms.models_agent import AgentSpan, AgentToolCall, CustomerMemory


def purge_expired(session: Session, *, now: datetime | None = None,
                  days: int | None = None) -> dict[str, int]:
    """Delete expired conversation detail. Returns how many rows went."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=settings.transcript_retention_days if days is None else days)

    spans = session.execute(delete(AgentSpan).where(AgentSpan.started_at < cutoff)).rowcount
    calls = session.execute(delete(AgentToolCall).where(AgentToolCall.started_at < cutoff)).rowcount
    turns = session.execute(delete(VoiceTurn).where(VoiceTurn.spoken_at < cutoff)).rowcount
    memory = session.execute(delete(CustomerMemory).where(
        CustomerMemory.expires_at.is_not(None), CustomerMemory.expires_at < now)).rowcount
    session.flush()
    return {"spans": spans or 0, "tool_calls": calls or 0, "turns": turns or 0,
            "memories": memory or 0}
