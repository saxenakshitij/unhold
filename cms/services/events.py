"""Event outbox for CMS -> Unhold at-least-once event delivery."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.core.ids import new
from cms.models import EventOutbox


class EventService:
    def __init__(self, session: Session):
        self.session = session

    def emit(
        self,
        event_type: str,
        *,
        dedupe_key: str,
        account_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> EventOutbox:
        existing = self.session.scalar(
            select(EventOutbox).where(EventOutbox.dedupe_key == dedupe_key)
        )
        if existing:
            return existing
        evt = EventOutbox(
            event_id=new("event"),
            event_type=event_type,
            dedupe_key=dedupe_key,
            account_id=account_id,
            payload=payload or {},
            status="PENDING",
        )
        self.session.add(evt)
        self.session.flush()
        return evt

    def list(
        self,
        *,
        account_id: str | None = None,
        event_type: str | None = None,
        limit: int = 50,
    ) -> list[EventOutbox]:
        stmt = select(EventOutbox)
        if account_id:
            stmt = stmt.where(EventOutbox.account_id == account_id)
        if event_type:
            stmt = stmt.where(EventOutbox.event_type == event_type)
        return list(
            self.session.scalars(
                stmt.order_by(EventOutbox.occurred_at.desc()).limit(limit)
            )
        )
