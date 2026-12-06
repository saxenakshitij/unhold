"""Persist what happens on a call: turns, tool calls, spans.

Everything is masked (``cms.core.pii``) before it reaches a column, and capped so one
large payload cannot bloat the trace.

Truncating a *trace* never destroys the *record*: the full outcome of a side-effecting
tool lives in ``operation.result`` and the CMS tables, linked here by
``operation_id`` / ``service_request_id``. A truncated result keeps its original size
and a SHA-256 of the full masked JSON, so the loss is visible and checkable.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cms.core.errors import NotFound
from cms.core.ids import new
from cms.core.pii import mask_json, mask_text
from cms.models import VoiceSession, VoiceTurn
from cms.models_agent import AgentSpan, AgentToolCall

TURN_TEXT_MAX = 2_000
ARGUMENTS_MAX_BYTES = 4_096
RESULT_MAX_BYTES = 8_192
METADATA_MAX_BYTES = 4_096

#: Tools whose arguments are credentials: the arguments are omitted from the trace
#: entirely (not masked, not even as placeholder keys). Only the outcome is stored.
OMIT_ARGUMENTS = frozenset({"verify_caller"})
#: Arguments of a tool that are a one-time secret: stored as [REDACTED] (the rest of the call
#: stays readable). The caller's own sentence that carried the code is replaced too, since a
#: bare number cannot be found by pattern masking.
SECRET_ARGUMENTS = {"verify_email_change_otp": frozenset({"code"})}
CODE_TURN_TEXT = "[caller gave a one-time code]"


def to_jsonable(value: Any) -> Any:
    """Plain JSON from whatever a tool returned (dates, decimals, enums, objects)."""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _cap(value: Any, max_bytes: int) -> tuple[Any, bool, int, str]:
    """(stored value, truncated?, original size, sha256 of the full masked JSON)."""
    blob = _dump(value)
    size = len(blob.encode("utf-8"))
    digest = hashlib.sha256(blob.encode("utf-8")).hexdigest()
    if size <= max_bytes:
        return value, False, size, digest
    preview = blob.encode("utf-8")[:max_bytes - 64].decode("utf-8", errors="ignore")
    return {"_truncated": True, "preview": preview}, True, size, digest


class ConversationStore:
    def __init__(self, session: Session):
        self.session = session

    def _voice_session(self, voice_session_id: str) -> VoiceSession:
        vs = self.session.get(VoiceSession, voice_session_id)
        if not vs:
            raise NotFound("voice session not found",
                           details={"voice_session_id": voice_session_id})
        return vs

    # -- turns ----------------------------------------------------------------
    def append_turn(self, voice_session_id: str, speaker: str, text: str, **meta: Any) -> VoiceTurn:
        vs = self._voice_session(voice_session_id)
        sequence = (self.session.scalar(
            select(func.max(VoiceTurn.sequence_no))
            .where(VoiceTurn.session_id == voice_session_id)) or 0) + 1
        turn = VoiceTurn(
            turn_id=new("voice_turn"), session_id=voice_session_id, sequence_no=sequence,
            speaker=speaker, text=str(mask_text(text or ""))[:TURN_TEXT_MAX], **meta)
        self.session.add(turn)
        vs.turn_count = sequence
        self.session.flush()
        return turn

    # -- tool calls -----------------------------------------------------------
    def record_tool_call(
        self, voice_session_id: str, *, agent_code: str, tool_name: str,
        arguments: dict[str, Any] | None = None, result: Any = None,
        status: str = "OK", turn_id: str | None = None, error_code: str | None = None,
        latency_ms: int | None = None, attempt: int = 1,
        idempotency_key: str | None = None, operation_id: str | None = None,
        service_request_id: str | None = None, agent_version_id: str | None = None,
        tool_contract_hash: str | None = None, intent_id: str | None = None,
        latency_breach: bool = False,
    ) -> AgentToolCall:
        self._voice_session(voice_session_id)
        if tool_name in OMIT_ARGUMENTS or arguments is None:
            safe_args: Any = None
        else:
            hidden = SECRET_ARGUMENTS.get(tool_name, frozenset())
            shown = {k: ("[REDACTED]" if k in hidden and v else v)
                     for k, v in to_jsonable(arguments).items()}
            safe_args, _, _, _ = _cap(mask_json(shown), ARGUMENTS_MAX_BYTES)
            if hidden and turn_id:
                spoken = self.session.get(VoiceTurn, turn_id)
                if spoken is not None and spoken.speaker == "CUSTOMER":
                    spoken.text = CODE_TURN_TEXT

        safe_result = mask_json(to_jsonable(result)) if result is not None else None
        stored, truncated, size, digest = (
            _cap(safe_result, RESULT_MAX_BYTES) if safe_result is not None
            else (None, False, 0, None))

        call = AgentToolCall(
            tool_call_id=new("tool_call"), session_id=voice_session_id, turn_id=turn_id,
            agent_code=agent_code, agent_version_id=agent_version_id,
            tool_name=tool_name, tool_contract_hash=tool_contract_hash,
            arguments=safe_args, result=stored, result_truncated=truncated,
            result_size_bytes=size, result_sha256=digest, status=status,
            error_code=error_code, latency_ms=latency_ms, attempt=attempt,
            idempotency_key=idempotency_key, operation_id=operation_id,
            service_request_id=service_request_id, intent_id=intent_id,
            latency_breach=latency_breach)
        self.session.add(call)
        self.session.flush()
        return call

    def finish_tool_call(
        self, tool_call_id: str, *, result: Any, status: str, error_code: str | None = None,
        latency_ms: int | None = None, operation_id: str | None = None,
        service_request_id: str | None = None, latency_breach: bool = False,
    ) -> AgentToolCall:
        """Complete a call that was committed as IN_PROGRESS before its write ran."""
        call = self.session.get(AgentToolCall, tool_call_id)
        if call is None:
            raise NotFound("tool call not found", details={"tool_call_id": tool_call_id})
        safe = mask_json(to_jsonable(result)) if result is not None else None
        stored, truncated, size, digest = (_cap(safe, RESULT_MAX_BYTES) if safe is not None
                                           else (None, False, 0, None))
        call.result, call.result_truncated = stored, truncated
        call.result_size_bytes, call.result_sha256 = size, digest
        call.status, call.error_code, call.latency_ms = status, error_code, latency_ms
        call.operation_id, call.service_request_id = operation_id, service_request_id
        call.latency_breach = latency_breach
        self.session.flush()
        return call

    # -- spans ----------------------------------------------------------------
    def record_span(
        self, voice_session_id: str, *, span_type: str, name: str,
        turn_id: str | None = None, parent_span_id: str | None = None,
        agent_version_id: str | None = None, prompt_hash: str | None = None,
        policy_ids: list[str] | None = None, model: str | None = None,
        input_tokens: int = 0, output_tokens: int = 0, cost_usd_micros: int = 0,
        latency_ms: int | None = None, status: str = "OK",
        metadata: dict[str, Any] | None = None,
    ) -> AgentSpan:
        vs = self._voice_session(voice_session_id)
        safe_meta, _, _, _ = _cap(mask_json(to_jsonable(metadata or {})), METADATA_MAX_BYTES)
        span = AgentSpan(
            span_id=new("span"), session_id=voice_session_id, turn_id=turn_id,
            parent_span_id=parent_span_id, span_type=span_type, name=name,
            agent_version_id=agent_version_id, prompt_hash=prompt_hash,
            policy_ids=policy_ids, model=model, input_tokens=input_tokens,
            output_tokens=output_tokens, cost_usd_micros=cost_usd_micros,
            latency_ms=latency_ms, status=status, span_metadata=safe_meta)
        self.session.add(span)
        vs.input_tokens = (vs.input_tokens or 0) + input_tokens
        vs.output_tokens = (vs.output_tokens or 0) + output_tokens
        vs.cost_usd_micros = (vs.cost_usd_micros or 0) + cost_usd_micros
        self.session.flush()
        return span

    # -- session ----------------------------------------------------------------
    def close_session(self, voice_session_id: str, *, status: str = "COMPLETED") -> VoiceSession:
        """End the call and compute its duration (it used to stay 0)."""
        vs = self._voice_session(voice_session_id)
        if vs.session_status in ("ACTIVE", "IN_PROGRESS") or vs.ended_at is None:
            vs.session_status = status
            vs.ended_at = datetime.now(timezone.utc)
        started = vs.started_at
        if started is not None and vs.ended_at is not None:
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            vs.duration_seconds = max(0, int((vs.ended_at - started).total_seconds()))
        self.session.flush()
        return vs
