"""Caller confirmation for agent writes.

Lifecycle of a ``tool_confirmation`` row::

    PENDING --(caller says yes to THIS row)--> CONFIRMED --(tool runs)--> CONSUMED
       |                                          |
       +--(no / new request / topic switch)--> CANCELLED
       +--(time runs out)------------------------> EXPIRED

Rules this module enforces:

* One open (PENDING or CONFIRMED) confirmation per session; a new request cancels
  the previous one, so an old "yes" can never authorise a later, different action.
* ``confirm`` takes the id of the row that is *currently* pending. It never infers
  the action from the latest model reply.
* ``check`` lets a tool run only with the exact tool name and argument hash that
  were read back, in the same session, before expiry.
* A CONSUMED row still matches its own tool and arguments, so a retry of the same
  confirmed intent replays its stored result instead of failing.

Every status change is a conditional UPDATE (``WHERE status = <expected>``) whose row
count is checked, so two workers racing on the same confirmation cannot both win.
``exec_args`` (the exact call to run after the yes) is cleared whenever a row is closed.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from cms.core.config import settings
from cms.core.errors import Conflict, IllegalState, NotFound
from cms.core.ids import new
from cms.core.pii import mask_json
from cms.models_agent import ToolConfirmation

OPEN = ("PENDING", "CONFIRMED")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


class ConfirmationService:
    def __init__(self, session: Session):
        self.session = session

    def _open(self, session_id: str) -> list[ToolConfirmation]:
        return list(self.session.scalars(select(ToolConfirmation).where(
            ToolConfirmation.session_id == session_id,
            ToolConfirmation.status.in_(OPEN))))

    def _close(self, row: ToolConfirmation, status: str, note: str, now: datetime) -> None:
        row.status, row.resolved_at, row.resolution_note = status, now, note[:120]
        row.exec_args = None                      # never keep the unmasked call once closed

    def _cas(self, confirmation_id: str, expected: str, **values: Any) -> bool:
        """Move a row from ``expected`` to the given values; False if someone else did."""
        result = self.session.execute(
            update(ToolConfirmation)
            .where(ToolConfirmation.confirmation_id == confirmation_id,
                   ToolConfirmation.status == expected)
            .values(**values).execution_options(synchronize_session="fetch"))
        return bool(result.rowcount)

    def expire_stale(self, session_id: str, *, now: datetime | None = None) -> int:
        now = now or _now()
        count = 0
        for row in self._open(session_id):
            if _utc(row.expires_at) <= now:
                self._close(row, "EXPIRED", "time ran out", now)
                count += 1
        self.session.flush()
        return count

    # -- the three moves ------------------------------------------------------
    def request(self, *, session_id: str, agent_code: str, tool_name: str,
                canonical_args: dict[str, Any], args_hash: str, read_back: str,
                origin_turn_id: str | None = None, agent_version_id: str | None = None,
                task_ref: str | None = None, exec_args: dict[str, Any] | None = None,
                now: datetime | None = None) -> ToolConfirmation:
        """Open a confirmation, cancelling any other open one in this session."""
        now = now or _now()
        for row in self._open(session_id):
            self._close(row, "CANCELLED", "superseded by a new request", now)
        row = ToolConfirmation(
            confirmation_id=new("confirmation"), session_id=session_id,
            origin_turn_id=origin_turn_id, agent_code=agent_code,
            agent_version_id=agent_version_id, task_ref=task_ref, tool_name=tool_name,
            canonical_args=mask_json(canonical_args), args_hash=args_hash,
            exec_args=exec_args, read_back=read_back[:1000], status="PENDING",
            expires_at=now + timedelta(seconds=settings.confirmation_ttl_seconds))
        self.session.add(row)
        self.session.flush()
        return row

    def pending(self, session_id: str, *, now: datetime | None = None) -> ToolConfirmation | None:
        """The one confirmation a caller's "yes" can apply to right now."""
        self.expire_stale(session_id, now=now)
        return self.session.scalar(select(ToolConfirmation).where(
            ToolConfirmation.session_id == session_id, ToolConfirmation.status == "PENDING"))

    def confirm(self, session_id: str, confirmation_id: str, *,
                turn_id: str | None = None, now: datetime | None = None) -> ToolConfirmation:
        """Record the caller's yes. Only the currently pending row can be confirmed."""
        now = now or _now()
        current = self.pending(session_id, now=now)
        if current is None or current.confirmation_id != confirmation_id:
            raise IllegalState("nothing with this id is waiting for the caller's answer",
                               code="CONFIRMATION_NOT_PENDING",
                               details={"confirmation_id": confirmation_id})
        if not self._cas(confirmation_id, "PENDING", status="CONFIRMED",
                         confirmed_turn_id=turn_id):
            raise IllegalState("this confirmation was already answered",
                               code="CONFIRMATION_NOT_PENDING",
                               details={"confirmation_id": confirmation_id})
        self.session.refresh(current)
        return current

    def cancel(self, session_id: str, *, reason: str = "caller declined",
               now: datetime | None = None) -> int:
        """The caller said no, or the conversation moved on. Closes every open row."""
        now = now or _now()
        rows = self._open(session_id)
        for row in rows:
            self._close(row, "CANCELLED", reason, now)
        self.session.flush()
        return len(rows)

    # -- used by the tool checkpoint ---------------------------------------------
    def check(self, *, session_id: str, confirmation_id: str, tool_name: str,
              args_hash: str, now: datetime | None = None) -> ToolConfirmation:
        """The confirmation that authorises this exact call, or an error."""
        now = now or _now()
        row = self.session.get(ToolConfirmation, confirmation_id)
        if row is None or row.session_id != session_id:
            raise NotFound("no such confirmation on this call", code="CONFIRMATION_NOT_FOUND",
                           details={"confirmation_id": confirmation_id})
        if row.tool_name != tool_name or row.args_hash != args_hash:
            raise Conflict("the confirmed action was different", code="CONFIRMATION_MISMATCH",
                           details={"confirmation_id": confirmation_id,
                                    "confirmed_tool": row.tool_name})
        if row.status == "CONSUMED":
            return row                                   # a retry of the same intent
        if row.status in OPEN and _utc(row.expires_at) <= now:
            self._close(row, "EXPIRED", "time ran out", now)
            self.session.flush()
        if row.status == "EXPIRED":
            raise IllegalState("the caller's confirmation has expired",
                               code="CONFIRMATION_EXPIRED")
        if row.status == "CANCELLED":
            raise IllegalState("this confirmation was cancelled", code="CONFIRMATION_CANCELLED")
        if row.status != "CONFIRMED":
            raise IllegalState("the caller has not confirmed this yet",
                               code="CONFIRMATION_NOT_CONFIRMED")
        return row

    def consume(self, confirmation_id: str, *, now: datetime | None = None) -> bool:
        """CONFIRMED -> CONSUMED exactly once. False if it was not CONFIRMED any more."""
        won = self._cas(confirmation_id, "CONFIRMED", status="CONSUMED",
                        resolved_at=now or _now(), resolution_note="action executed",
                        exec_args=None)
        self.session.flush()
        return won

    def executable(self, confirmation_id: str) -> ToolConfirmation | None:
        """The CONFIRMED row whose exact call the harness may now run, or None."""
        row = self.session.get(ToolConfirmation, confirmation_id)
        return row if row is not None and row.status == "CONFIRMED" and row.exec_args else None
