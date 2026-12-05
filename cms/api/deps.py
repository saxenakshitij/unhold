"""Shared API dependencies: session, actor, idempotency."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, Header
from sqlalchemy.orm import Session

from cms.core.db import get_session
from cms.core.ids import new
from cms.models import Operation
from cms.services.ledger import OperationService


def db(session: Session = Depends(get_session)) -> Session:
    return session


def actor(
    x_actor: str | None = Header(default=None, alias="X-Actor"),
    x_actor_signature: str | None = Header(default=None, alias="X-Actor-Signature"),
) -> str:
    """The caller, signature-checked when CMS_ACTOR_SECRET is configured."""
    from cms.core.security import authenticate

    return authenticate(x_actor=x_actor, x_actor_signature=x_actor_signature)


def idempotency_key(
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key",
        description="Replaying the same key with the same body returns the "
                    "original result instead of mutating twice")) -> str | None:
    return idempotency_key


def run_operation(
    session: Session,
    *,
    operation_type: str,
    key: str | None,
    payload: dict[str, Any],
    actor_name: str,
    account_id: str | None,
    fn: Callable[[Operation], dict[str, Any]],
) -> dict[str, Any]:
    """Wrap a mutation in an idempotent operation with a readable result."""
    ops = OperationService(session)
    op, previous = ops.begin(operation_type, key, payload, actor_name, account_id)
    if previous is not None:
        session.commit()
        return {**previous, "replayed": True}

    try:
        result = fn(op)
    except Exception:
        session.rollback()
        # The operation row is rolled back with the work: a failed attempt must
        # not poison the idempotency key.
        raise

    ops.complete(op, result)
    resolved_account_id = account_id or (
        result.get("account", {}).get("account_id")
        if isinstance(result, dict) and isinstance(result.get("account"), dict)
        else (result.get("account_id") if isinstance(result, dict) else None)
    )
    if resolved_account_id:
        from cms.services.activity import log_account_activity
        log_account_activity(
            session,
            account_id=resolved_account_id,
            action_name=operation_type,
            activity_kind="API",
            status="COMPLETED",
            actor=actor_name,
            details={"operation_id": op.operation_id, "payload": payload},
        )
    session.commit()
    return {**result, "operation_id": op.operation_id, "replayed": False}


def operation_id_new() -> str:
    return new("operation")
