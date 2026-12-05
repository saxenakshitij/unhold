"""Rolling summary and memory written at the end of a call."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from cms.core.ids import new
from cms.models import ServiceRequest, VoiceAction, VoiceSession
from cms.models_agent import CustomerMemory

SUMMARY_CAP = 600
LANGUAGE_TTL_DAYS = 180
TOPIC_GRACE_DAYS = 7


def append_summary(existing: str | None, line: str, *, cap: int = SUMMARY_CAP) -> str:
    """Deterministic rolling summary: one line per finished task, oldest dropped first."""
    lines = [l for l in (existing or "").split("\n") if l.strip()] + [line.strip()]
    while len("\n".join(lines)) > cap and len(lines) > 1:
        lines.pop(0)
    return "\n".join(lines)[-cap:]


def write_close_memory(session: Session, voice_session_id: str, *,
                       now: datetime | None = None) -> dict[str, int]:
    """Preferred language, and an open topic for every request still waiting on a team."""
    now = now or datetime.now(timezone.utc)
    vs = session.get(VoiceSession, voice_session_id)
    if vs is None or not vs.customer_id:
        return {"language": 0, "topics": 0}
    written = {"language": 0, "topics": 0}
    if vs.language:
        session.execute(delete(CustomerMemory).where(
            CustomerMemory.customer_id == vs.customer_id,
            CustomerMemory.memory_key == "PREFERRED_LANGUAGE"))
        session.add(CustomerMemory(
            memory_id=new("customer_memory"), customer_id=vs.customer_id,
            account_id=vs.account_id, memory_key="PREFERRED_LANGUAGE", value=vs.language,
            origin="CONVERSATION", confirmed=False, importance=1,
            source_session_id=voice_session_id, observed_at=now,
            expires_at=now + timedelta(days=LANGUAGE_TTL_DAYS)))
        written["language"] = 1
    refs = [r for r in session.scalars(select(VoiceAction.reference_id).where(
        VoiceAction.session_id == voice_session_id, VoiceAction.reference_type == "SERVICE_REQUEST"))
        if r]
    for sr in session.scalars(select(ServiceRequest).where(
            ServiceRequest.service_request_id.in_(refs or [""]),
            ServiceRequest.service_request_status.in_(("OPEN", "PENDING_APPROVAL")))):
        due = sr.sla_due_at if sr.sla_due_at else now
        session.add(CustomerMemory(
            memory_id=new("customer_memory"), customer_id=vs.customer_id,
            account_id=vs.account_id, memory_key="OPEN_TOPIC",
            value={"code": sr.catalogue_code, "request_number": sr.request_number,
                   "status": sr.service_request_status},
            origin="CMS", confirmed=True, importance=2, source_session_id=voice_session_id,
            observed_at=now, expires_at=due + timedelta(days=TOPIC_GRACE_DAYS)))
        written["topics"] += 1
    session.flush()
    return written
