"""Exactly-once execution for agent tools that change something.

The guarantee comes from ``operation.idempotency_key`` (unique), not from the trace
table. ``execute_once`` wraps a mutation in an ``operation`` row:

* same key, same payload  -> the stored result comes back and ``fn`` is not run;
* same key, different payload -> ``IDEMPOTENCY_KEY_MISMATCH``, nothing executes;
* same key while another attempt is in flight -> ``OPERATION_IN_PROGRESS`` (the tool
  layer waits and retries; it never re-executes);
* ``fn`` raises -> everything rolls back, including the operation row, so a failed
  attempt does not poison its key.

The key is account + operation type + session + **intent** + the business parameters.

* The intent is the confirmation id of a confirmed write, or the originating turn for
  a write that needs no confirmation. A retry of the same intent gets the same key and
  replays; a *new* confirmed action - even with identical parameters, such as a second
  deliberate block later in the call - gets a new confirmation, a new key, and runs.
* Free text (reason, description) is excluded so the model rewording a reason within
  one intent cannot create a second request. Every other field is material and in.
* A new call is a new session, so a customer calling again is not blocked here; each
  policy's own duplicate and cool-down rules govern that.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Callable

from sqlalchemy.orm import Session

from cms.models import Operation
from cms.services.ledger import OperationService

#: Parameters that describe *why*, not *what*. They never affect the key.
FREE_TEXT_KEYS = frozenset({"reason", "description", "summary", "subject", "notes",
                            "narrative", "message"})


def canonical_params(params: dict[str, Any] | None) -> str:
    """Stable JSON of the business parameters, free text removed."""
    cleaned: dict[str, Any] = {}
    for key, value in (params or {}).items():
        if key in FREE_TEXT_KEYS or value in (None, "", [], {}):
            continue
        if isinstance(value, dict):
            value = json.loads(canonical_params(value))
        cleaned[key] = value
    return json.dumps(cleaned, sort_keys=True, separators=(",", ":"), default=str)


def params_hash(params: dict[str, Any] | None) -> str:
    return hashlib.sha256(canonical_params(params).encode()).hexdigest()


def build_key(*, account_id: str, operation_type: str, session_id: str, intent_id: str,
              params: dict[str, Any] | None) -> str:
    """``voice:<operation>:<digest>``. Every component is in the digest; the operation
    stays readable. Fits ``operation.idempotency_key`` (120 characters)."""
    scope = "|".join((account_id, operation_type, session_id, intent_id, params_hash(params)))
    return f"voice:{operation_type[:40]}:{hashlib.sha256(scope.encode()).hexdigest()[:48]}"


def execute_once(
    session: Session, *, operation_type: str, key: str, payload: dict[str, Any],
    actor: str, account_id: str | None, fn: Callable[[Operation], dict[str, Any]],
) -> dict[str, Any]:
    """Run ``fn`` at most once for ``key``. The caller owns the commit."""
    ops = OperationService(session)
    op, previous = ops.begin(operation_type, key, payload, actor, account_id)
    if previous is not None:
        return {**previous, "operation_id": op.operation_id, "replayed": True}
    try:
        result = fn(op)
    except Exception:
        session.rollback()
        raise
    ops.complete(op, result)
    return {**result, "operation_id": op.operation_id, "replayed": False}
