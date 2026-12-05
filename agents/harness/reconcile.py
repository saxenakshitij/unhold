"""Reconcile a write whose outcome was lost (a timeout, a dead worker).

The ``operation`` table, keyed by the idempotency key, is the authority. A trace row
showing a write *started* proves nothing about whether it *completed*, and the absence of
a trace is never read as "nothing happened". Four caller-facing outcomes:

=============  =====================================================================
COMPLETED      an ``operation`` row for the key is COMPLETED: report it, never redo it
PROCESSING     the write was committed as IN_PROGRESS and is still inside its time limit
FAILED_RETRY   the attempt finished in an error and no operation exists: safe to retry,
               under the same key, so a late commit by a stuck worker cannot duplicate
UNCERTAIN      anything else (stuck past its limit, the record is gone): no automatic
               retry; hand the call to a human with the key
=============  =====================================================================
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agents.tools.registry import contract_for
from cms.models import Operation, ServiceRequest
from cms.models_agent import AgentToolCall

#: How long past its contract timeout an IN_PROGRESS write may still be assumed running.
GRACE_S = 30
FAILED_STATUSES = frozenset({"ERROR", "DENIED", "TIMEOUT", "NOT_ALLOWED", "UNVERIFIED"})

COMPLETED, PROCESSING, FAILED_RETRY, UNCERTAIN = (
    "COMPLETED", "PROCESSING", "FAILED_RETRY", "UNCERTAIN")


@dataclass
class Reconciled:
    kind: str
    operation_id: str | None = None
    service_request_id: str | None = None
    request_number: int | None = None
    detail: str = ""


def check(session: Session, uncertain: dict[str, Any], *, now: datetime | None = None) -> Reconciled:
    now = now or datetime.now(timezone.utc)
    key = uncertain.get("idempotency_key")
    session_id = uncertain.get("session_id")

    op = session.scalar(select(Operation).where(Operation.idempotency_key == key)) if key else None
    if op is not None and op.status == "COMPLETED":
        sr_id = (op.result or {}).get("service_request_id")
        sr = session.get(ServiceRequest, sr_id) if sr_id else None
        return Reconciled(COMPLETED, op.operation_id, sr_id,
                          sr.request_number if sr is not None else None)

    call = None
    if uncertain.get("tool_call_id"):
        call = session.get(AgentToolCall, uncertain["tool_call_id"])
    if call is None and key:
        call = session.scalar(select(AgentToolCall).where(
            AgentToolCall.idempotency_key == key,
            *([AgentToolCall.session_id == session_id] if session_id else []))
            .order_by(AgentToolCall.started_at.desc()).limit(1))
    if call is None:
        return Reconciled(UNCERTAIN, detail="no record of the attempt")

    if call.status == "IN_PROGRESS":
        limit = contract_for(call.tool_name).timeout_ms / 1000 + GRACE_S
        started = call.started_at if call.started_at.tzinfo else call.started_at.replace(
            tzinfo=timezone.utc)
        if now - started <= timedelta(seconds=limit):
            return Reconciled(PROCESSING)
        return Reconciled(UNCERTAIN, detail="stuck past its time limit")
    if call.status in FAILED_STATUSES:
        return Reconciled(FAILED_RETRY, detail=call.error_code or call.status)
    return Reconciled(UNCERTAIN, detail=f"finished as {call.status} without a completed operation")
