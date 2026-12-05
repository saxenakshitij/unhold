"""Who is calling a tool, for which call, under which rules.

One ``ToolContext`` per tool invocation. The voice harness (W5) sets it explicitly
with ``use_context(harness_context(...))``: harness mode turns on every gate (allow-
list, verification, confirmation). The current ``/chat`` runtime still sets the old
``CURRENT_*`` context variables; ``current_context`` turns those into a legacy-mode
context.

Legacy mode is temporary. It ends for inbound in W6 (when the eight sheet agents
replace ``adk.inbound`` on ``/chat``, together with ``CMS_REQUIRE_CALLER_VERIFICATION``)
and for outbound in W10. A sheet agent is never allowed to run in legacy mode.
"""
from __future__ import annotations

import contextvars
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterator

HARNESS, LEGACY = "harness", "legacy"


@dataclass(frozen=True)
class ToolContext:
    session_id: str | None
    account_id: str | None
    agent_code: str
    mode: str = LEGACY
    agent_version_id: str | None = None
    #: None means "not enforced" (legacy only).
    allowed_tools: frozenset[str] | None = None
    turn_id: str | None = None
    #: Overrides the intent of an unconfirmed write (default: the turn). The harness sets
    #: it to retry a failed write under its original idempotency key.
    intent_id: str | None = None
    #: The task the agent is working on, e.g. a catalogue code. Recorded on
    #: confirmations so a topic switch can cancel them.
    task_ref: str | None = None
    #: Legacy only: the old trusted flag behind CMS_REQUIRE_CALLER_VERIFICATION.
    caller_verified: bool = False


# -- legacy context variables (set by agents/runtime.py today) --------------------
CURRENT_VOICE_SESSION_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "CURRENT_VOICE_SESSION_ID", default=None)
CURRENT_AGENT_CODE: contextvars.ContextVar[str] = contextvars.ContextVar(
    "CURRENT_AGENT_CODE", default="adk.inbound")
CURRENT_CALLER_VERIFIED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "CURRENT_CALLER_VERIFIED", default=False)
#: The account this call is about. Tools refuse any other: the model chooses the
#: arguments, so a caller must not be able to talk it onto someone else's account.
CURRENT_ACCOUNT_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "CURRENT_ACCOUNT_ID", default=None)
#: The customer turn being answered; the intent for writes that need no confirmation.
CURRENT_TURN_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "CURRENT_TURN_ID", default=None)

_CONTEXT: contextvars.ContextVar[ToolContext | None] = contextvars.ContextVar(
    "tool_context", default=None)


def current_context() -> ToolContext:
    explicit = _CONTEXT.get()
    if explicit is not None:
        return explicit
    return ToolContext(
        session_id=CURRENT_VOICE_SESSION_ID.get(), account_id=CURRENT_ACCOUNT_ID.get(),
        agent_code=CURRENT_AGENT_CODE.get(), mode=LEGACY,
        caller_verified=CURRENT_CALLER_VERIFIED.get(), turn_id=CURRENT_TURN_ID.get())


@contextmanager
def use_context(ctx: ToolContext) -> Iterator[ToolContext]:
    token = _CONTEXT.set(ctx)
    try:
        yield ctx
    finally:
        _CONTEXT.reset(token)


@lru_cache(maxsize=1)
def harness_agent_codes() -> frozenset[str]:
    """The agents defined in docs/agents. They only ever run in harness mode."""
    from cms.domain.agent_sheets import load_sheets

    return frozenset(s.agent_id for s in load_sheets())


def harness_context(*, session_id: str, account_id: str, agent_code: str,
                    turn_id: str | None = None, task_ref: str | None = None,
                    intent_id: str | None = None) -> ToolContext:
    """A harness-mode context for an agent's ACTIVE version (its allow-list)."""
    from cms.core.db import session_scope
    from cms.core.errors import IllegalState
    from cms.services.agent_versions import AgentVersionService

    with session_scope() as session:
        version = AgentVersionService(session).active(agent_code)
        if version is None:
            raise IllegalState("agent has no ACTIVE version", code="NO_ACTIVE_VERSION",
                               details={"agent_code": agent_code})
        return ToolContext(
            session_id=session_id, account_id=account_id, agent_code=agent_code,
            mode=HARNESS, agent_version_id=version.agent_version_id,
            allowed_tools=frozenset(version.config.get("tools", [])),
            turn_id=turn_id, task_ref=task_ref, intent_id=intent_id)
