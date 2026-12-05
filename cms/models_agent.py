"""Storage for the voice agent platform.

Ten tables, in four groups:

* configuration - ``agent_version`` (the release unit), ``prompt_component``,
  ``tool_contract``;
* runtime - ``agent_tool_call``, ``agent_span``, ``tool_confirmation``;
* memory - ``customer_memory``;
* evaluation - ``eval_case``, ``eval_run``, ``eval_result``.

The voice tables that already existed (``voice_agent``, ``voice_session``,
``voice_turn``, ``voice_action``) are extended in ``cms.models``.

Where each fact lives (one place each):

=====================================  ==========================================
Agent identity (code, name, kind)      ``voice_agent``
Model, tools, owned codes, prompts     ``agent_version.config`` of the ACTIVE row
Tool schemas and flags                 code registry; ``tool_contract`` is a copy
What happened on a call                ``voice_turn`` / ``agent_tool_call`` / spans
Full business outcome                  ``operation.result``, CMS tables
=====================================  ==========================================

Delete behaviour is explicit on every foreign key: traces cascade with their
session, anything that must outlive a purge is ``SET NULL``, and the evaluation run
that approved a release can never be deleted (``RESTRICT``).
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (BigInteger, Boolean, ForeignKey, Index, Integer, JSON, String,
                        Text, UniqueConstraint, event, inspect, text)
from sqlalchemy.orm import Mapped, mapped_column

from cms.core.db import Base
from cms.core.errors import IllegalState
from cms.core.types import UTCDateTime
from cms.models import TimestampMixin, utcnow

VERSION_STATUSES = ("DRAFT", "VALIDATED", "ACTIVE", "RETIRED", "REJECTED")
COMPONENT_TYPES = ("system", "persona", "objective", "context", "guidelines",
                   "guardrails", "tools", "recovery", "closing", "escalation")
TOOL_CALL_STATUSES = ("OK", "ERROR", "DENIED", "TIMEOUT", "NOT_ALLOWED",
                      "UNVERIFIED", "REPLAYED", "IN_PROGRESS", "NEEDS_CONFIRMATION")
CONFIRMATION_STATUSES = ("PENDING", "CONFIRMED", "CONSUMED", "CANCELLED", "EXPIRED")
SPAN_TYPES = ("TURN", "STT", "COORDINATOR", "SPECIALIST", "LLM", "TOOL", "TTS")
MEMORY_KEYS = ("PREFERRED_LANGUAGE", "OPEN_TOPIC", "CONTACT_PREFERENCE")
MEMORY_ORIGINS = ("CONVERSATION", "AGENT_INFERRED", "CMS")


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
class AgentVersion(Base, TimestampMixin):
    """One immutable release of an agent. At most one is ACTIVE per agent; the
    database enforces that, not just the service."""

    __tablename__ = "agent_version"
    __table_args__ = (
        UniqueConstraint("voice_agent_id", "version"),
        Index("uq_agent_version_one_active", "voice_agent_id", unique=True,
              sqlite_where=text("status = 'ACTIVE'"),
              postgresql_where=text("status = 'ACTIVE'")),
    )

    agent_version_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    voice_agent_id: Mapped[str] = mapped_column(
        ForeignKey("voice_agent.voice_agent_id", ondelete="CASCADE"),
        nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="DRAFT", nullable=False)
    #: model, temperature, owns_codes, tools, requires_verification, max turns,
    #: languages and the pinned prompt components. Frozen once out of DRAFT.
    config: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    config_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    #: A seed version created ACTIVE without going through an evaluation run.
    bootstrap: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_by: Mapped[str] = mapped_column(String(80), default="system")
    validated_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    #: The evaluation run that approved this version. RESTRICT: the evidence for a
    #: release is never deleted.
    eval_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("eval_run.eval_run_id", ondelete="RESTRICT"), index=True)
    approved_by: Mapped[str | None] = mapped_column(String(80))
    activated_by: Mapped[str | None] = mapped_column(String(80))
    activated_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    retired_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    change_note: Mapped[str | None] = mapped_column(Text)


class PromptComponent(Base, TimestampMixin):
    """One of the ten prompt parts for one agent and language, versioned."""

    __tablename__ = "prompt_component"
    __table_args__ = (UniqueConstraint("voice_agent_id", "component_type",
                                       "language", "version"),)

    prompt_component_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    voice_agent_id: Mapped[str] = mapped_column(
        ForeignKey("voice_agent.voice_agent_id", ondelete="CASCADE"),
        nullable=False, index=True)
    component_type: Mapped[str] = mapped_column(String(16), nullable=False)
    language: Mapped[str] = mapped_column(String(12), default="*", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="DRAFT", nullable=False)
    created_by: Mapped[str] = mapped_column(String(80), default="system")
    change_note: Mapped[str | None] = mapped_column(Text)
    supersedes_id: Mapped[str | None] = mapped_column(
        ForeignKey("prompt_component.prompt_component_id", ondelete="SET NULL"))


class ToolContract(Base, TimestampMixin):
    """A published, read-only copy of a tool's contract. The code registry is the
    source of truth; ``content_hash`` detects drift between the two."""

    __tablename__ = "tool_contract"

    tool_name: Mapped[str] = mapped_column(String(48), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    #: ACTIVE (implemented) or PLANNED (specified, not built yet).
    status: Mapped[str] = mapped_column(String(12), default="ACTIVE", nullable=False)
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    input_schema: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    output_schema: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    side_effects: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    idempotent: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    timeout_ms: Mapped[int] = mapped_column(Integer, default=3000, nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    requires_confirmation: Mapped[bool] = mapped_column(Boolean, default=False,
                                                        nullable=False)
    requires_verification: Mapped[bool] = mapped_column(Boolean, default=True,
                                                        nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    synced_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class RequestSpec(Base, TimestampMixin):
    """A published, read-only copy of one request specification (``specs/requests``), one
    row per content hash, so every released agent version can still read exactly the text it
    pinned. The files are the source of truth; a changed file adds a new row and retires the
    previous one."""

    __tablename__ = "request_spec"
    __table_args__ = (UniqueConstraint("code", "content_hash", name="uq_request_spec_hash"),)

    request_spec_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    code: Mapped[str] = mapped_column(String(48), index=True, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    kind: Mapped[str] = mapped_column(String(12), nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="ACTIVE", nullable=False)   # ACTIVE | RETIRED
    content: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    synced_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


@event.listens_for(RequestSpec, "before_update")
def _freeze_spec(_mapper, _connection, target: RequestSpec) -> None:
    changed = _changed(target, "content", "content_hash", "code")
    if changed:
        raise IllegalState("a published request spec cannot be edited; publish a new one",
                           code="SPEC_IMMUTABLE", details={"code": target.code, "fields": changed})


# ---------------------------------------------------------------------------
# Runtime trace
# ---------------------------------------------------------------------------
class AgentToolCall(Base, TimestampMixin):
    """One tool invocation: arguments, result, outcome and latency, all masked.

    The trace is for debugging. The authoritative outcome of a side-effecting call
    is the ``operation`` it created, referenced by ``operation_id``.
    """

    __tablename__ = "agent_tool_call"
    __table_args__ = (Index("ix_tool_call_name_status", "tool_name", "status"),)

    tool_call_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("voice_session.voice_session_id", ondelete="CASCADE"),
        nullable=False, index=True)
    turn_id: Mapped[str | None] = mapped_column(
        ForeignKey("voice_turn.turn_id", ondelete="CASCADE"), index=True)
    agent_code: Mapped[str] = mapped_column(String(40), nullable=False)
    agent_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_version.agent_version_id", ondelete="SET NULL"))
    tool_name: Mapped[str] = mapped_column(String(48), nullable=False)
    tool_contract_hash: Mapped[str | None] = mapped_column(String(64))
    arguments: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    result: Mapped[Any | None] = mapped_column(JSON)
    result_truncated: Mapped[bool] = mapped_column(Boolean, default=False)
    result_size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    result_sha256: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="OK", nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(48))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    #: The call completed but took longer than the contract's target. Not a
    #: timeout: the result (and any operation it created) stands.
    latency_breach: Mapped[bool] = mapped_column(Boolean, default=False)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    #: The intent this call served: a confirmation id for a confirmed write, or the
    #: originating turn. Part of the idempotency key.
    intent_id: Mapped[str | None] = mapped_column(String(40), index=True)
    #: Links this trace to the ``operation`` row that carries the real guarantee.
    idempotency_key: Mapped[str | None] = mapped_column(String(160), index=True)
    operation_id: Mapped[str | None] = mapped_column(String(40), index=True)
    service_request_id: Mapped[str | None] = mapped_column(String(40), index=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow,
                                                 index=True)


class AgentSpan(Base, TimestampMixin):
    """One timed step of a turn: STT, coordinator, specialist, LLM call, tool, TTS."""

    __tablename__ = "agent_span"

    span_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("voice_session.voice_session_id", ondelete="CASCADE"),
        nullable=False, index=True)
    turn_id: Mapped[str | None] = mapped_column(
        ForeignKey("voice_turn.turn_id", ondelete="CASCADE"), index=True)
    parent_span_id: Mapped[str | None] = mapped_column(String(40))
    span_type: Mapped[str] = mapped_column(String(12), nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    agent_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_version.agent_version_id", ondelete="SET NULL"))
    prompt_hash: Mapped[str | None] = mapped_column(String(64))
    #: The policy versions compiled into the prompt for this call.
    policy_ids: Mapped[list | None] = mapped_column(JSON)
    model: Mapped[str | None] = mapped_column(String(64))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    #: Millionths of a US dollar: one turn costs a fraction of a paisa.
    cost_usd_micros: Mapped[int] = mapped_column(BigInteger, default=0)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow,
                                                 index=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(12), default="OK")
    span_metadata: Mapped[dict[str, Any] | None] = mapped_column("metadata", JSON)


class ToolConfirmation(Base, TimestampMixin):
    """What a caller was asked to agree to, and what they agreed to.

    A write that needs confirmation first creates a PENDING row and returns its read-
    back. The harness marks it CONFIRMED only on a caller "yes" to *this* row (the one
    currently pending); the tool then runs only when called with this id and exactly
    the same tool and arguments, and the row becomes CONSUMED. One open confirmation
    per session: a new request cancels the previous one. Rows expire.
    """

    __tablename__ = "tool_confirmation"
    __table_args__ = (Index("ix_confirmation_session_status", "session_id", "status"),)

    confirmation_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("voice_session.voice_session_id", ondelete="CASCADE"),
        nullable=False, index=True)
    origin_turn_id: Mapped[str | None] = mapped_column(
        ForeignKey("voice_turn.turn_id", ondelete="SET NULL"))
    agent_code: Mapped[str] = mapped_column(String(40), nullable=False)
    agent_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_version.agent_version_id", ondelete="SET NULL"))
    #: The task the agent was working on (e.g. a catalogue code); lets the harness
    #: cancel a confirmation when the conversation moves to something unrelated.
    task_ref: Mapped[str | None] = mapped_column(String(64))
    tool_name: Mapped[str] = mapped_column(String(48), nullable=False)
    canonical_args: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    args_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    #: The exact call to run once the caller says yes. Unmasked (a masked copy could not
    #: be replayed), so it lives only while the confirmation is open and is cleared the
    #: moment it is consumed, cancelled or expired.
    exec_args: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    read_back: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="PENDING", nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    confirmed_turn_id: Mapped[str | None] = mapped_column(
        ForeignKey("voice_turn.turn_id", ondelete="SET NULL"))
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    resolution_note: Mapped[str | None] = mapped_column(String(120))


# ---------------------------------------------------------------------------
# Memory
# ---------------------------------------------------------------------------
class CustomerMemory(Base, TimestampMixin):
    """A small fact kept across calls. A hint for the agent, never a source of
    figures: balances, limits and dates always come from the CMS.

    The per-call summary is *not* stored here; it lives on ``voice_session.summary``,
    which retention keeps.
    """

    __tablename__ = "customer_memory"
    __table_args__ = (Index("ix_memory_customer_key", "customer_id", "memory_key"),)

    memory_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    customer_id: Mapped[str] = mapped_column(
        ForeignKey("customer.customer_id", ondelete="CASCADE"), nullable=False,
        index=True)
    account_id: Mapped[str | None] = mapped_column(
        ForeignKey("account.account_id", ondelete="CASCADE"), index=True)
    memory_key: Mapped[str] = mapped_column(String(32), nullable=False)
    value: Mapped[Any] = mapped_column(JSON, nullable=False)
    origin: Mapped[str] = mapped_column(String(16), default="CONVERSATION",
                                        nullable=False)
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    importance: Mapped[int] = mapped_column(Integer, default=1)
    #: SET NULL: the memory survives when the session's transcript is purged.
    source_session_id: Mapped[str | None] = mapped_column(
        ForeignKey("voice_session.voice_session_id", ondelete="SET NULL"))
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), index=True)


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------
class EvalCase(Base, TimestampMixin):
    __tablename__ = "eval_case"

    eval_case_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    #: Stable id from the YAML file; the file is the source of truth.
    case_key: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    agent_code: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(24), nullable=False)
    scenario: Mapped[str] = mapped_column(String(240), nullable=False)
    persona: Mapped[str | None] = mapped_column(String(48))
    language: Mapped[str] = mapped_column(String(12), default="en-IN")
    conversation: Mapped[list | None] = mapped_column(JSON)
    expected: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    pass_criteria: Mapped[str | None] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(10), default="MEDIUM")
    tags: Mapped[list | None] = mapped_column(JSON)
    source: Mapped[str] = mapped_column(String(12), default="MANUAL")
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class EvalRun(Base, TimestampMixin):
    __tablename__ = "eval_run"

    eval_run_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    engine: Mapped[str] = mapped_column(String(8), nullable=False)  # FAKE | LIVE
    model: Mapped[str | None] = mapped_column(String(64))
    agent_version_ids: Mapped[list | None] = mapped_column(JSON)
    #: Config hashes of the versions under test; the activation gate matches on these.
    config_hashes: Mapped[list | None] = mapped_column(JSON)
    git_sha: Mapped[str | None] = mapped_column(String(40))
    total_cases: Mapped[int] = mapped_column(Integer, default=0)
    passed_cases: Mapped[int] = mapped_column(Integer, default=0)
    score_bp: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(10), default="RUNNING")
    cost_usd_micros: Mapped[int] = mapped_column(BigInteger, default=0)
    triggered_by: Mapped[str] = mapped_column(String(80), default="system")
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class EvalResult(Base, TimestampMixin):
    __tablename__ = "eval_result"
    __table_args__ = (UniqueConstraint("eval_run_id", "eval_case_id"),)

    eval_result_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    eval_run_id: Mapped[str] = mapped_column(
        ForeignKey("eval_run.eval_run_id", ondelete="CASCADE"), nullable=False,
        index=True)
    eval_case_id: Mapped[str] = mapped_column(
        ForeignKey("eval_case.eval_case_id", ondelete="CASCADE"), nullable=False,
        index=True)
    passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    score_bp: Mapped[int] = mapped_column(Integer, default=0)
    actual: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    failure_reason: Mapped[str | None] = mapped_column(Text)
    evaluator: Mapped[str] = mapped_column(String(12), default="AUTO")
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    voice_session_id: Mapped[str | None] = mapped_column(
        ForeignKey("voice_session.voice_session_id", ondelete="SET NULL"))


# ---------------------------------------------------------------------------
# Immutability: a released config or prompt never changes in place.
# ---------------------------------------------------------------------------
def _persisted_status(target) -> str | None:
    hist = inspect(target).attrs.status.history
    if hist.deleted:
        return hist.deleted[0]
    if hist.unchanged:
        return hist.unchanged[0]
    return None


def _changed(target, *names: str) -> list[str]:
    state = inspect(target)
    return [n for n in names if state.attrs[n].history.has_changes()]


@event.listens_for(AgentVersion, "before_update")
def _freeze_version(_mapper, _connection, target: AgentVersion) -> None:
    changed = _changed(target, "config", "config_hash")
    if changed and _persisted_status(target) != "DRAFT":
        raise IllegalState("a released agent version cannot be edited; create a new version",
                           code="VERSION_IMMUTABLE",
                           details={"agent_version_id": target.agent_version_id,
                                    "fields": changed})


@event.listens_for(PromptComponent, "before_update")
def _freeze_component(_mapper, _connection, target: PromptComponent) -> None:
    changed = _changed(target, "content", "content_hash")
    if changed and _persisted_status(target) != "DRAFT":
        raise IllegalState("a released prompt component cannot be edited; create a new version",
                           code="VERSION_IMMUTABLE",
                           details={"prompt_component_id": target.prompt_component_id,
                                    "fields": changed})
