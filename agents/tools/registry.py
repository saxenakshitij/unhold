"""The checkpoint every agent tool call passes through.

``@tool("name")`` binds an implementation to its contract in ``agents.tool_contracts``
and wraps it. The wrapper keeps the implementation's signature and docstring (ADK
builds the LLM-facing schema from them) and runs, in order:

1. **Allow-list** - harness mode: the tool must be in the agent's ACTIVE version.
2. **Scope** - ``account_id`` / ``task_id`` arguments must belong to this call.
2b. **Turn guard** - while the turn is guarded (a care signal is open, or the caller was
   unclear: ``ToolContext.guard``), a tool that changes the account is refused unless it is
   protective (card block and the other policy-free requests, complaints and disputes,
   hand-off, verification).
3. **Verification** - harness mode: contracts with ``requires_verification`` need a
   verified caller (DOB plus card or registered-mobile last four).
4. **Confirmation** - harness mode: contracts with ``requires_confirmation`` first
   return a read-back and a ``confirmation_id``; the tool runs only when called
   again with that id after the caller confirmed exactly this action.
5. **Exactly once** - side-effecting, idempotent contracts run through
   ``gateway.run_once`` with a key that includes the intent (confirmation id or
   turn). The business change and its ``operation`` row commit together.
6. **Timeouts** - reads are stopped at ``timeout_ms`` (safe: nothing changed). Writes
   are never cut off mid-transaction; running long only sets ``latency_breach`` and
   the stored result stays authoritative.
7. **Trace** - every call is written to ``agent_tool_call`` after the business
   transaction, in its own transaction. ``verify_caller`` traces itself, without
   its arguments.
8. **Error shape** - ``{ok: false, error, message}``, masked; nothing is raised into
   the LLM.
"""
from __future__ import annotations

import concurrent.futures
import contextvars
import functools
import inspect
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy.exc import OperationalError

from agents.gateway import ACTIONS_WRITTEN, DEFAULT_GATEWAY
from agents.tool_contracts import BY_NAME, ToolContractDef
from agents.tools.context import (HARNESS, LEGACY, LEGACY_AGENT_CODES, ToolContext,
                                  current_context)
from cms.core.errors import ApiError
from cms.core.pii import mask_json, mask_text
from cms.services.agent_idempotency import FREE_TEXT_KEYS, build_key, params_hash

logger = logging.getLogger(__name__)

#: Test hook: replace a contract without editing the registry.
CONTRACT_OVERRIDES: dict[str, ToolContractDef] = {}
#: Arguments that steer the checkpoint rather than the business action.
CONTROL_ARGS = frozenset({"confirmation_id"})
_READS = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="tool-read")
_IN_PROGRESS_BACKOFF_S = 0.05


@dataclass
class RegisteredTool:
    name: str
    impl: Callable[..., dict[str, Any]]
    wrapped: Callable[..., dict[str, Any]]
    #: Runs before the caller is asked to confirm. Returns an error dict to stop, or None.
    precheck: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None


REGISTRY: dict[str, RegisteredTool] = {}


def idempotency_key_for(name: str, *, account_id: str | None, session_id: str | None,
                        intent_id: str, call_args: dict[str, Any]) -> str:
    """The key the checkpoint will use for this exact write, computable by the harness
    without running it (needed to look a write up after its outcome was lost)."""
    return build_key(account_id=account_id or "-", operation_type=name,
                     session_id=session_id or "-", intent_id=intent_id,
                     params=material_args(call_args))


def contract_for(name: str) -> ToolContractDef:
    return CONTRACT_OVERRIDES.get(name) or BY_NAME[name]


#: Writes that protect the customer: a guarded turn never holds them back. (A request whose
#: code is a policy-free card protection is protective too, see ``guard_refusal``.)
PROTECTIVE_TOOLS = frozenset({"log_complaint_or_dispute", "report_transaction_fraud",
                              "flag_customer_vulnerability"})


def guard_refusal(guard: str | None, name: str, call_args: dict[str, Any]) -> dict[str, Any] | None:
    """The refusal a guarded turn gives a tool that would change the account, else None.

    Only writes are held back (reads, verification and hand-off change nothing). Protective
    writes pass: a complaint or dispute, a fraud report, and a request whose code is one of
    the policy-free card protections (block, temporary block, unblock)."""
    if not guard:
        return None
    if contract_for(name).category != "WRITE" or name in PROTECTIVE_TOOLS:
        return None
    if name == "log_service_request":
        from cms.services.sr_policy import POLICY_FREE_CODES

        if str(call_args.get("service_request_code") or "").strip().upper() in POLICY_FREE_CODES:
            return None
    from agents.guardrails import guard_message

    return guard_message(guard)


def material_args(call_args: dict[str, Any]) -> dict[str, Any]:
    """Every business field: all arguments except free text and checkpoint controls."""
    return {k: v for k, v in call_args.items()
            if k not in FREE_TEXT_KEYS and k not in CONTROL_ARGS}


def _fail(error: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "error": error, "message": mask_text(message), **extra}


@dataclass
class _Trace:
    status: str | None = None
    error_code: str | None = None
    key: str | None = None
    intent_id: str | None = None
    #: Set when a write's IN_PROGRESS row was committed before it ran.
    tool_call_id: str | None = None
    latency_breach: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# registration
# ---------------------------------------------------------------------------
def tool(name: str, *, precheck: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
         ) -> Callable[[Callable[..., dict[str, Any]]], Callable[..., dict[str, Any]]]:
    if name not in BY_NAME:
        raise KeyError(f"no contract for tool {name!r}; add it to agents/tool_contracts.py")

    def decorate(impl: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
        @functools.wraps(impl)
        def wrapped(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return _invoke(name, impl, args, kwargs)

        REGISTRY[name] = RegisteredTool(name=name, impl=impl, wrapped=wrapped, precheck=precheck)
        return wrapped

    return decorate


def tools_for(agent_code: str) -> list[Callable[..., dict[str, Any]]]:
    """The wrapped tools an agent's ACTIVE version allows, for building ADK agents."""
    from cms.core.db import session_scope
    from cms.services.agent_versions import AgentVersionService

    with session_scope() as session:
        version = AgentVersionService(session).active(agent_code)
        allowed = list(version.config.get("tools", [])) if version else []
    return [REGISTRY[name].wrapped for name in allowed if name in REGISTRY]


# ---------------------------------------------------------------------------
# the checkpoint
# ---------------------------------------------------------------------------
def _invoke(name: str, impl: Callable[..., dict[str, Any]], args: tuple,
            kwargs: dict[str, Any]) -> dict[str, Any]:
    contract, ctx, trace = contract_for(name), current_context(), _Trace()
    try:
        bound = inspect.signature(impl).bind(*args, **kwargs)
        bound.apply_defaults()
        call_args = dict(bound.arguments)
    except TypeError as exc:
        return _fail("INVALID_ARGUMENTS", str(exc))

    written: list[str] = []
    token = ACTIONS_WRITTEN.set(written)
    started = time.monotonic()
    try:
        result = _run(name, impl, contract, ctx, call_args, trace)
    except Exception:                                   # never raise into the LLM
        if contract.self_traced:
            logger.error("tool %s failed", name)      # no exc_info: it may hold inputs
            result = _fail("VERIFICATION_ERROR", "Verification could not be completed.")
        else:
            logger.exception("tool %s failed", name)
            result = _fail("INTERNAL_ERROR", "The tool failed; nothing was changed.")
        trace.status = "ERROR"
    finally:
        ACTIONS_WRITTEN.reset(token)
    latency_ms = int((time.monotonic() - started) * 1000)
    if contract.side_effects and latency_ms > contract.timeout_ms:
        trace.latency_breach = True

    if not contract.self_traced:
        _record(name, contract, ctx, call_args, result, trace, latency_ms, written)
    return result


def _run(name: str, impl: Callable[..., dict[str, Any]], contract: ToolContractDef,
         ctx: ToolContext, call_args: dict[str, Any], trace: _Trace) -> dict[str, Any]:
    # 0. only the outbound campaign agents may still run without the harness gates
    if ctx.mode == LEGACY and ctx.agent_code not in LEGACY_AGENT_CODES:
        trace.status = "NOT_ALLOWED"
        return _fail("HARNESS_REQUIRED",
                     f"{ctx.agent_code or 'this agent'} must run under the voice harness.")

    # 1. allow-list
    if ctx.mode == HARNESS and ctx.allowed_tools is not None and name not in ctx.allowed_tools:
        trace.status = "NOT_ALLOWED"
        return _fail("NOT_ALLOWED", f"{ctx.agent_code} may not use {name}.")

    # 2. scope
    denied = _scope(ctx, call_args)
    if denied:
        trace.status = "DENIED"
        return denied

    # 2b. a guarded turn (care signal open, unclear caller) changes nothing but protects
    refused = guard_refusal(ctx.guard, name, call_args)
    if refused is not None:
        trace.status = "DENIED"
        return refused

    # 3. verification
    if ctx.mode == HARNESS and contract.requires_verification:
        if not (ctx.session_id and ctx.account_id
                and DEFAULT_GATEWAY.is_verified(ctx.session_id, ctx.account_id)):
            trace.status = "UNVERIFIED"
            return _fail("CALLER_NOT_VERIFIED",
                         "Verify the caller first: date of birth plus the last four "
                         "digits of a card or of the registered mobile.")
    elif ctx.mode == LEGACY and contract.requires_verification:
        # a live outbound call that did not start verified: the randomized security
        # questions (agents.tools.live) must pass before any account tool runs
        from agents.tools.live import _require_kba_verified

        unverified = _require_kba_verified(ctx.account_id or call_args.get("account_id"))
        if unverified is not None:
            trace.status = "UNVERIFIED"
            return unverified

    material = material_args(call_args)
    args_hash = params_hash(material)

    # 3b. a request that cannot succeed is refused now, before anyone is asked to confirm it
    registered = REGISTRY.get(name)
    if (ctx.mode == HARNESS and contract.requires_confirmation and registered is not None
            and registered.precheck is not None and not call_args.get("confirmation_id")):
        refused = registered.precheck(call_args)
        if refused is not None:
            trace.status = "DENIED" if refused.get("evaluation") else "ERROR"
            return refused

    # 4. confirmation
    confirmation_id = str(call_args.get("confirmation_id") or "")
    if ctx.mode == HARNESS and contract.requires_confirmation:
        if not ctx.session_id:
            trace.status = "DENIED"
            return _fail("NO_SESSION", "Confirmation needs an active call.")
        if not confirmation_id:
            row = _request_confirmation(name, ctx, material, args_hash, call_args)
            trace.status = "NEEDS_CONFIRMATION"
            return {"ok": False, "error": "NEEDS_CONFIRMATION",
                    "message": "Read this back to the caller and wait for a clear yes.",
                    "confirmation_id": row["confirmation_id"], "read_back": row["read_back"],
                    "expires_at": row["expires_at"]}
        problem = _check_confirmation(name, ctx, confirmation_id, args_hash)
        if problem:
            trace.status = "DENIED"
            return problem
        trace.intent_id = confirmation_id

    # 5/6. execute
    if not contract.side_effects:
        return _run_read(impl, contract, call_args, trace)
    if contract.idempotent and ctx.session_id:
        result = _run_once(name, impl, contract, ctx, call_args, material, trace)
        if trace.intent_id and confirmation_id and result.get("ok") is not False:
            _consume_confirmation(confirmation_id)
        return result
    return impl(**call_args)


def _scope(ctx: ToolContext, call_args: dict[str, Any]) -> dict[str, Any] | None:
    if not ctx.account_id:
        return None
    if "account_id" in call_args and call_args["account_id"] != ctx.account_id:
        return _fail("ACCOUNT_MISMATCH", f"This call is about account {ctx.account_id} only.")
    task_id = call_args.get("task_id")
    if task_id:
        owner = DEFAULT_GATEWAY.task_account(task_id)
        if owner is None:
            return _fail("TASK_NOT_FOUND", "No such outbound call.")
        if owner != ctx.account_id:
            return _fail("ACCOUNT_MISMATCH", f"This call is about account {ctx.account_id} only.")
    return None


def _run_read(impl: Callable[..., dict[str, Any]], contract: ToolContractDef,
              call_args: dict[str, Any], trace: _Trace) -> dict[str, Any]:
    """Reads are stopped at the contract timeout and retried on transient DB errors."""
    attempts = contract.retry_count + 1
    for attempt in range(1, attempts + 1):
        run = contextvars.copy_context().run
        future = _READS.submit(run, impl, **call_args)
        try:
            return future.result(timeout=contract.timeout_ms / 1000)
        except concurrent.futures.TimeoutError:
            trace.status = "TIMEOUT"
            return _fail("TIMEOUT", "The lookup took too long; nothing was changed.")
        except OperationalError:
            if attempt == attempts:
                raise
            time.sleep(0.05 * 2 ** (attempt - 1))
    raise RuntimeError("unreachable")


def _run_once(name: str, impl: Callable[..., dict[str, Any]], contract: ToolContractDef,
              ctx: ToolContext, call_args: dict[str, Any], material: dict[str, Any],
              trace: _Trace) -> dict[str, Any]:
    account_id = ctx.account_id or call_args.get("account_id") or (
        DEFAULT_GATEWAY.task_account(call_args["task_id"]) if call_args.get("task_id") else None)
    if trace.intent_id is None:
        trace.intent_id = ctx.intent_id or ctx.turn_id or f"call:{time.time_ns()}"
    trace.key = build_key(account_id=account_id or "-", operation_type=name,
                          session_id=ctx.session_id or "-", intent_id=trace.intent_id,
                          params=material)
    payload = {"tool": name, "args": mask_json(material)}
    deadline = time.monotonic() + contract.timeout_ms / 1000

    # Fail closed: every attempted write leaves a committed record carrying its
    # idempotency key *before* it runs. If that record cannot be written, the write
    # does not run. This is what lets a later turn reconcile a write whose outcome was
    # lost (a timeout, a dead worker) against the operation table instead of guessing.
    try:
        trace.tool_call_id = _begin_write_trace(name, contract, ctx, call_args, trace)
    except Exception:
        logger.exception("could not record the start of write %s; not executing it", name)
        trace.status = "ERROR"
        return _fail("TRACE_UNAVAILABLE",
                     "The request could not be recorded, so nothing was changed.")
    while True:
        try:
            return DEFAULT_GATEWAY.run_once(
                operation_type=f"TOOL_{name.upper()}"[:48], key=trace.key, payload=payload,
                actor=ctx.agent_code, account_id=account_id,
                fn=lambda: impl(**call_args))
        except ApiError as exc:
            if exc.code == "OPERATION_IN_PROGRESS":
                if time.monotonic() < deadline:
                    time.sleep(_IN_PROGRESS_BACKOFF_S)
                    continue
                trace.status = "IN_PROGRESS"
                return _fail("OPERATION_IN_PROGRESS",
                             "This request is still being processed. Do not repeat it; "
                             "tell the caller it is in progress.")
            if exc.code == "IDEMPOTENCY_KEY_MISMATCH":
                trace.status = "DENIED"
            return _fail(exc.code, exc.message)


def _begin_write_trace(name: str, contract: ToolContractDef, ctx: ToolContext,
                       call_args: dict[str, Any], trace: _Trace) -> str | None:
    if not ctx.session_id or contract.self_traced:
        return None
    from cms.core.db import session_scope
    from cms.services.conversation_store import ConversationStore

    with session_scope() as session:
        row = ConversationStore(session).record_tool_call(
            ctx.session_id, agent_code=ctx.agent_code, tool_name=name, arguments=call_args,
            result=None, status="IN_PROGRESS", turn_id=ctx.turn_id,
            idempotency_key=trace.key, intent_id=trace.intent_id,
            agent_version_id=ctx.agent_version_id, tool_contract_hash=contract.content_hash())
        return row.tool_call_id


# -- confirmations (each in its own short transaction) ------------------------------
def _read_back(name: str, material: dict[str, Any]) -> str:
    """What the caller is asked to agree to: the business fields, flattened, without
    the account id or the JSON wrapper. The agent puts this in its own words."""
    import json

    fields = {k: v for k, v in material.items() if k != "account_id"}
    raw = fields.pop("parameters_json", "")
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                fields.update({k: v for k, v in parsed.items() if not str(k).startswith("_")})
        except json.JSONDecodeError:
            fields["parameters_json"] = raw
    shown = ", ".join(f"{k}={v}" for k, v in sorted(fields.items()) if v not in (None, "", 0))
    return f"{name}: {shown}" if shown else name


def _request_confirmation(name: str, ctx: ToolContext, material: dict[str, Any],
                          args_hash: str, call_args: dict[str, Any]) -> dict[str, Any]:
    from cms.core.db import session_scope
    from cms.services.confirmations import ConfirmationService

    with session_scope() as session:
        row = ConfirmationService(session).request(
            session_id=ctx.session_id, agent_code=ctx.agent_code, tool_name=name,
            canonical_args=material, args_hash=args_hash, read_back=_read_back(name, material),
            origin_turn_id=ctx.turn_id, agent_version_id=ctx.agent_version_id,
            task_ref=ctx.task_ref,
            exec_args={k: v for k, v in call_args.items() if k not in CONTROL_ARGS})
        return {"confirmation_id": row.confirmation_id, "read_back": row.read_back,
                "expires_at": row.expires_at.isoformat()}


def _check_confirmation(name: str, ctx: ToolContext, confirmation_id: str,
                        args_hash: str) -> dict[str, Any] | None:
    from cms.core.db import session_scope
    from cms.services.confirmations import ConfirmationService

    try:
        with session_scope() as session:
            ConfirmationService(session).check(
                session_id=ctx.session_id, confirmation_id=confirmation_id,
                tool_name=name, args_hash=args_hash)
    except ApiError as exc:
        return _fail(exc.code, exc.message)
    return None


def _consume_confirmation(confirmation_id: str) -> None:
    from cms.core.db import session_scope
    from cms.services.confirmations import ConfirmationService

    with session_scope() as session:
        ConfirmationService(session).consume(confirmation_id)


# -- trace ----------------------------------------------------------------------------
def _status_of(result: dict[str, Any], trace: _Trace) -> str:
    if trace.status:
        return trace.status
    if not isinstance(result, dict) or result.get("ok") is not False:
        return "REPLAYED" if isinstance(result, dict) and result.get("replayed") else "OK"
    evaluation = result.get("evaluation")
    if isinstance(evaluation, dict) and evaluation.get("permitted") is False:
        return "DENIED"
    return "ERROR"


def _record(name: str, contract: ToolContractDef, ctx: ToolContext, call_args: dict[str, Any],
            result: dict[str, Any], trace: _Trace, latency_ms: int, written: list[str]) -> None:
    """Write the trace after the business transaction. Never raises."""
    if not ctx.session_id:
        return
    try:
        from cms.core.db import session_scope
        from cms.models import VoiceAction
        from cms.services.conversation_store import ConversationStore

        status = _status_of(result, trace)
        failed = isinstance(result, dict) and result.get("ok") is False
        error = str(result.get("error"))[:48] if failed and result.get("error") else None
        operation_id = result.get("operation_id") if isinstance(result, dict) else None
        request_id = result.get("service_request_id") if isinstance(result, dict) else None
        with session_scope() as session:
            store = ConversationStore(session)
            if trace.tool_call_id:                  # the write's IN_PROGRESS row
                call = store.finish_tool_call(
                    trace.tool_call_id, result=result, status=status, error_code=error,
                    latency_ms=latency_ms, operation_id=operation_id,
                    service_request_id=request_id, latency_breach=trace.latency_breach)
            else:
                call = store.record_tool_call(
                    ctx.session_id, agent_code=ctx.agent_code, tool_name=name,
                    arguments=call_args, result=result, status=status, turn_id=ctx.turn_id,
                    error_code=error, latency_ms=latency_ms, idempotency_key=trace.key,
                    operation_id=operation_id, service_request_id=request_id,
                    agent_version_id=ctx.agent_version_id,
                    tool_contract_hash=contract.content_hash(), intent_id=trace.intent_id,
                    latency_breach=trace.latency_breach)
            for action_id in written:
                action = session.get(VoiceAction, action_id)
                if action is not None:
                    action.tool_call_id = call.tool_call_id
    except Exception:
        logger.exception("could not trace tool %s", name)
