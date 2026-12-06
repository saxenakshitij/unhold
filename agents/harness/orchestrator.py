"""One conversation turn.

    load session -> coordinator (classify) -> harness rules -> specialist (tools)
        -> check the result against the database -> reply -> persist

The model chooses intent and wording. The harness owns every decision with consequences:

* **routing** comes from the ACTIVE versions' owned codes, never from a model-named agent;
* **verification** is enforced here (the coordinator only extracts what the caller said);
* **confirmation**: a "yes" applies to the one pending confirmation, by id, and the
  *harness* then runs the confirmed write with the exact arguments stored with it;
* **success** is believed only when an ``operation`` row says COMPLETED.

Correctness across workers comes from the database: a turn lease (one conditional UPDATE)
serialises turns, and the final state write needs the lease owner and the session version.
Every step shares one deadline; a write that outlives it is reconciled against the
operation record on the next turn, never retried blindly.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import select

from agents import guardrails
from agents.harness import (contracts, context as ctxmod, lease, locale, memory, readback,
                            reconcile)
from agents.harness.deadline import Deadline
from agents.harness.lexicon import looks_affirmative, looks_negative
from agents.harness.llm import (Engine, ModelFailed, ModelResult, adk_tools, cost_usd_micros,
                                get_engine, run_model)
from agents.harness.phrases import say
from agents.harness.states import RESTING, TERMINAL, IllegalTransition, Machine, State
from agents.tools import REGISTRY, use_context
from agents.tools.context import harness_context
from agents.tools.registry import guard_refusal, idempotency_key_for
from cms.core.config import settings
from cms.core.db import session_scope
from cms.core.errors import ApiError, Conflict, IllegalState, NotFound
from cms.core.ids import new
from cms.core.pii import mask_json, mask_text
from cms.domain import languages, request_specs
from cms.domain.catalogue import BY_CODE
from cms.models import (Account, Operation, ServiceRequest, VoiceAction, VoiceAgent,
                        VoiceSession, VoiceTurn)
from cms.models_agent import AgentToolCall, ToolConfirmation
from cms.services.agent_registry import code_owners
from cms.services.confirmations import ConfirmationService
from cms.services.conversation_store import ConversationStore
from cms.services.prompt_manager import assemble, supported_codes
from cms.services.preferences import PreferenceService
from cms.services.verification import VerificationService

logger = logging.getLogger(__name__)

COORDINATOR = "coordinator"
SPECIALIST_CONTRACT = """

## HOW TO FINISH
Use your tools as needed, then answer with ONE JSON object and nothing else:
{"status": "DONE" | "NEED_INFO" | "NEEDS_CONFIRMATION" | "DENIED" | "HANDOFF" | "FAILED",
 "say": "<what to say to the caller: spoken, one or two short sentences, in their language>",
 "follow_up_intents": [{"code": "<CODE>", "summary": "<a few words>"}],
 "entities": {"<name>": "<value the caller gave, if useful>"}}
NEED_INFO: you need one more thing from the caller; ask for it in say.
NEEDS_CONFIRMATION: a write tool returned NEEDS_CONFIRMATION; read the action back in say and ask for a yes.
DENIED: the program policy or a rule says no, or there is nothing to change (already in that state); explain the reason in plain words in say.
DONE: you have everything the caller asked for (answers, figures). Not for a change: a change is DONE only after the system has made it, which is not your step.
HANDOFF: a person must take over. FAILED: you could not do it and nothing changed.
follow_up_intents: something else the caller now needs, such as CARD_BLOCK after a fraud report.
Never say a change is made unless a tool result shows it. Changes need the caller's yes first.
The system reads every change back itself and asks the caller to confirm, from what you passed to the tool. So never ask "shall I go ahead?" or "is this the card?" before raising a change: as soon as you have what the tool needs, call it, then finish with NEEDS_CONFIRMATION. Ask the caller a question only for information you are missing, and never for something they already said (see the conversation)."""
#: Protect first, report second: stop further use of a card before filing the complaint.
SAFETY_ORDER = ("CARD_BLOCK", "TEMP_CARD_BLOCK_UNBLOCK", "PERM_CARD_BLOCK_UNBLOCK",
                "ACCOUNT_TEMP_BLOCK", "FRAUD")
LOST_CARD_CODES = frozenset({"FRAUD", "CARD_BLOCK", "TEMP_CARD_BLOCK_UNBLOCK",
                             "PERM_CARD_BLOCK_UNBLOCK"})
#: A confirmed write that failed for a reason that may pass on a second try.
RETRYABLE_ERRORS = frozenset({"TRACE_UNAVAILABLE", "INTERNAL_ERROR", "OPERATION_IN_PROGRESS"})
MAX_MODEL_FAILURES = 2
MAX_TASK_TURNS = 8
WRITE_TOOLS = ("log_service_request", "log_complaint_or_dispute")
RETRY_MIN_S = 2.5          # a model retry only starts with at least this much time left
SPECIALIST_MIN_S = 3.0     # a specialist run only starts with at least this much time left
COMPOSE_MIN_S = 1.5


@dataclass
class TurnResult:
    session_id: str
    reply: str
    state: str
    agent: str
    language: str
    route: str
    confirmation: dict[str, Any] | None
    tool_traces: list[dict[str, Any]]
    logged_actions: list[dict[str, Any]]
    engine: str
    input_tokens: int
    output_tokens: int
    cost_usd_micros: int
    latency_ms: int
    prompt_hash: str | None
    warnings: list[str] = field(default_factory=list)
    #: The turn's confidence and guard (``guardrails.end_turn``); None when no check ran
    #: (the call had already ended).
    confidence: dict[str, Any] | None = None


@dataclass
class TurnProbe:
    """A window onto a turn in flight, for a caller that may want to cancel it (the voice layer
    does when the caller barges in). It changes nothing in the turn.

    A turn is safe to cancel until it starts a confirmed write or starts committing: past that
    point cancelling would lose the report of a change the system already made (or is making in a
    worker thread that cancelling cannot stop), so the caller must let it finish. The short
    stretch while the turn lease is being taken is not cancellable either: a cancelled
    acquisition could leave the lease held with nobody to release it."""
    entered: bool = False            # run_turn has started
    write_started: bool = False
    committing: bool = False
    #: the caller's own turn row (set once the lease is held and the utterance is stored)
    turn_id: str | None = None

    @property
    def cancellable(self) -> bool:
        if not self.entered:
            return True
        if self.turn_id is None:
            return False
        return not (self.write_started or self.committing)


@dataclass
class SpecialistResult:
    status: str                       # a SpecialistOut status, or UNCERTAIN / NO_TIME
    say: str = ""
    follow_ups: list[contracts.Intent] = field(default_factory=list)
    entities: dict[str, Any] = field(default_factory=dict)
    note: str = ""


class _Done(Exception):
    """The turn has its reply; stop processing."""


def harness_mode(code: str | None) -> str | None:
    """The harness language mode (en-IN, hi-IN, hinglish) for a language code, or None when
    the harness has no locale pack for it (Tamil, Punjabi, ...): its fixed phrases then fall
    back to en-IN, while a scripted care reply is still spoken in that language."""
    key = str(code or "").strip().lower()
    for loc in locale.registry().values():
        if key == loc.id.lower() or key in {a.lower() for a in loc.aliases}:
            return loc.id
    return None


# ---------------------------------------------------------------------------
# small database helpers (each its own short transaction, run off the event loop)
# ---------------------------------------------------------------------------
async def _db(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    def run() -> Any:
        with session_scope() as session:
            return fn(session, *args, **kwargs)
    return await asyncio.to_thread(run)


def _call_tool(fn: Callable[..., Any], ctx: Any, *args: Any, **kwargs: Any) -> Any:
    with use_context(ctx):
        return fn(*args, **kwargs)


def _ensure_session(db, account_id: str, session_id: str | None, channel: str = "CHAT") -> str:
    account = db.get(Account, account_id)
    if account is None:
        raise NotFound("account not found", details={"account_id": account_id})
    if session_id:
        existing = db.get(VoiceSession, session_id)
        if existing is not None:
            if existing.account_id != account_id:
                raise IllegalState("this call is about a different account",
                                   code="ACCOUNT_MISMATCH")
            return existing.voice_session_id
    agent = db.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == COORDINATOR))
    if agent is None:
        raise IllegalState("the voice agents are not seeded; run make reset",
                           code="AGENTS_NOT_SEEDED")
    vs = VoiceSession(
        voice_session_id=session_id or new("voice_session"), agent_id=agent.voice_agent_id,
        customer_id=account.customer_id, account_id=account_id, channel=channel,
        direction="INBOUND", started_at=datetime.now(timezone.utc), session_status="ACTIVE",
        intent="HARNESS", state=State.GREETING.value, active_agent=COORDINATOR)
    db.add(vs)
    db.flush()
    return vs.voice_session_id


def _snapshot(db, vs_id: str) -> dict[str, Any]:
    """Everything the turn needs, as plain data."""
    verification = VerificationService(db)
    verification.resume(vs_id)
    if not settings.require_caller_verification:
        # nobody is asked: the call is verified for its own account by the same mechanism
        verification.mark_not_required(vs_id)
    confirmations = ConfirmationService(db)
    open_conf = confirmations.pending(vs_id)               # also expires stale rows
    if open_conf is None:
        open_conf = db.scalar(select(ToolConfirmation).where(
            ToolConfirmation.session_id == vs_id, ToolConfirmation.status == "CONFIRMED",
            ToolConfirmation.exec_args.is_not(None)).limit(1))
    vs = db.get(VoiceSession, vs_id, populate_existing=True)
    return {
        "state": State(vs.state or State.GREETING.value), "version": vs.version,
        "language": vs.language or "en-IN", "session_language": vs.language,
        "account_id": vs.account_id,
        "customer_id": vs.customer_id,
        "verified": verification.is_verified(vs_id, vs.account_id),
        "locked": vs.verification_locked_at is not None,
        "active": json.loads(json.dumps(vs.active_task or {})),
        "queue": list(vs.pending_intents or []), "parked": list(vs.parked_tasks or []),
        "entities": dict(vs.entities or {}), "summary": vs.context_summary or "",
        "turn_count": vs.turn_count or 0, "started_at": vs.started_at,
        "conf": None if open_conf is None else {
            "id": open_conf.confirmation_id, "status": open_conf.status,
            "tool": open_conf.tool_name, "agent": open_conf.agent_code,
            "task_ref": open_conf.task_ref, "read_back": open_conf.read_back},
    }


# ---------------------------------------------------------------------------
# the turn
# ---------------------------------------------------------------------------
class _Turn:
    def __init__(self, engine: Engine, vs_id: str, account_id: str, message: str,
                 token: str, snap: dict[str, Any], turn_id: str, turn_seq: int,
                 requested_language: str | None = None, probe: TurnProbe | None = None):
        self.engine, self.vs_id, self.account_id, self.message = engine, vs_id, account_id, message
        self.requested_language = requested_language
        self.probe = probe
        self.token, self.snap, self.turn_id, self.turn_seq = token, snap, turn_id, turn_seq
        self.deadline = Deadline(settings.harness_turn_deadline_s, reserve_s=settings.harness_reserve_s)
        self.started = time.monotonic()
        self.machine = Machine(snap["state"])
        # the harness mode for fixed phrases and prompts; the session may hold a language
        # the guardrails spoke (Tamil, ...) that the harness has no locale pack for
        self.language: str = locale.normalise(snap["language"])
        self.active: dict[str, Any] = snap["active"]
        self.active.setdefault("failures", 0)
        self.queue: list[dict[str, str]] = list(snap["queue"])
        self.parked: list[dict[str, Any]] = list(snap["parked"])
        self.entities: dict[str, Any] = dict(snap["entities"])
        self.summary: str = snap["summary"]
        self.verified: bool = snap["verified"]
        self.reply = ""
        self.agent = COORDINATOR
        self.route_name = "self"
        self.confirmation: dict[str, Any] | None = None
        self.spans: list[dict[str, Any]] = []
        self.in_tokens = self.out_tokens = self.cost = 0
        self.coordinator_version_id: str | None = None
        self.specialist_version_id: str | None = None
        self.prompt_hash: str | None = None
        self.warnings: list[str] = []
        self.final_state: State | None = None
        self.close_status: str | None = None
        #: The caller spoke verification details this turn: the stored utterance is replaced
        #: wholesale (a bare four-digit number cannot be found by pattern masking).
        self.redact_customer_turn = False
        #: the digits the caller spoke *as verification* (kept only for this turn, in memory):
        #: they are never a card lookup key, whichever digits the same sentence also holds
        self._verification_digits: set[str] = set()
        self._owners: dict[str, list[str]] | None = None
        #: the guardrail check of this turn (agents.guardrails) and the guard it set
        self.check: guardrails.TurnCheck | None = None
        self.guard: str | None = None
        #: the language a scripted guardrail reply was spoken in (None: the turn's own mode)
        self.spoken: str | None = None
        #: set when the turn was answered without a model (care_handoff, out_of_scope_guard)
        self.engine_label: str | None = None
        self.handoff_ok = False
        self.confidence: dict[str, Any] | None = None

    # -- bookkeeping --------------------------------------------------------------
    def move(self, to: State) -> None:
        try:
            self.machine.move(to)
        except IllegalTransition as exc:           # a bug, not a crash: fail the turn safely
            logger.error("illegal transition %s", exc)
            self.warnings.append(str(exc))
            self.machine.state = State.FAILED
            self.machine.trail.append(State.FAILED.value)
            raise _Done() from exc

    def _span(self, name: str, kind: str, result: ModelResult | None, *, status: str = "OK",
              version_id: str | None = None, prompt_hash: str | None = None,
              policy_ids: list[str] | None = None, meta: dict[str, Any] | None = None) -> None:
        tin = result.input_tokens if result else 0
        tout = result.output_tokens if result else 0
        cost = cost_usd_micros(self.engine.name, tin, tout)
        self.in_tokens += tin
        self.out_tokens += tout
        self.cost += cost
        self.spans.append({
            "span_type": kind, "name": name, "model": self.engine.name,
            "input_tokens": tin, "output_tokens": tout, "cost_usd_micros": cost,
            "latency_ms": result.latency_ms if result else None, "status": status,
            "agent_version_id": version_id, "prompt_hash": prompt_hash,
            "policy_ids": policy_ids, "metadata": meta or {}})

    async def owners(self) -> dict[str, list[str]]:
        if self._owners is None:
            self._owners = await _db(lambda s: code_owners(s))
        return self._owners

    def reply_with(self, text: str, state: State | None = None) -> None:
        self.reply = text
        if state is not None:
            self.final_state = state

    # -- model calls (one shared deadline) ----------------------------------------------
    async def _model(self, *, role: str, agent: str, instruction: str, user_text: str,
                     own_limit: float, minimum: float, tools: list | None = None,
                     json_mode: bool = False, output_schema: Any = None,
                     retries: int = 1) -> ModelResult | None:
        """One call, retried once on a transient failure only if time remains. The overall
        deadline beats the retry policy."""
        attempts = 0
        while True:
            if not self.deadline.can_start(minimum if attempts == 0 else max(minimum, RETRY_MIN_S)):
                self.warnings.append(f"{role}: no time to start")
                return None
            attempts += 1
            try:
                return await run_model(self.engine, role=role, agent_code=agent,
                                       instruction=instruction, user_text=user_text, tools=tools,
                                       timeout_s=self.deadline.budget(own_limit), json_mode=json_mode,
                                       output_schema=output_schema)
            except ModelFailed as exc:
                self.warnings.append(f"{role}: {exc}")
                if not exc.transient or attempts > retries:
                    return None

    async def _prompt(self, agent: str, task_ref: str | None = None):
        return await _db(lambda s: assemble(
            s, agent_code=agent, account_id=self.account_id, session_id=self.vs_id,
            language=self.language, task_ref=task_ref))

    # -- 1. coordinator ----------------------------------------------------------------------
    async def coordinate(self) -> contracts.CoordinatorOut | None:
        prompt = await self._prompt(COORDINATOR, (self.active.get("task") or {}).get("code"))
        self.coordinator_version_id = prompt.agent_version_id
        history = await _db(lambda s: ctxmod.history_block(
            s, self.vs_id, exclude_turn_id=self.turn_id, max_turns=ctxmod.COORDINATOR_TURNS))
        task = self.active.get("task")
        extra = []
        if task:
            extra.append(f"OPEN TASK: {task['code']} ({task['status']}) with {task['agent']}")
        if self.snap["conf"]:
            extra.append("A CONFIRMATION IS WAITING FOR THE CALLER'S ANSWER.")
        elif self.active.get("offer"):
            offer = self.active["offer"]
            extra.append(f"AN OFFER IS WAITING FOR THE CALLER'S ANSWER: the assistant just offered "
                         f"to help with {offer['code']}. confirmation yes if the caller accepts, "
                         f"no if they decline; anything else is none.")
        if self.queue:
            extra.append("QUEUED REQUESTS: " + ", ".join(i["code"] for i in self.queue))
        user_text = ctxmod.user_message(history, self.message, *extra)
        hint = "\n\nAnswer with ONE JSON object only."
        for attempt in range(2):
            # _model retries a *transient* failure once, only if time remains; a permanent
            # error is never retried. This loop only repairs an unusable answer.
            result = await self._model(role="coordinator", agent=COORDINATOR,
                                       instruction=prompt.text + hint, user_text=user_text,
                                       own_limit=settings.harness_coordinator_timeout_s,
                                       minimum=1.5, json_mode=True,
                                       output_schema=contracts.CoordinatorOut, retries=1)
            if result is None:
                self._span("coordinator", "COORDINATOR", None, status="ERROR",
                           version_id=prompt.agent_version_id, prompt_hash=prompt.prompt_hash)
                return None
            try:
                out = contracts.parse(contracts.CoordinatorOut, result.text)
            except contracts.ContractError as exc:
                self._span("coordinator", "COORDINATOR", result, status="BAD_OUTPUT",
                           version_id=prompt.agent_version_id, prompt_hash=prompt.prompt_hash,
                           meta={"error": str(exc), "raw": mask_text(result.text)[:600]})
                if attempt == 0 and self.deadline.can_start(RETRY_MIN_S):
                    hint = ("\n\nYour last answer was not valid. Answer with ONE JSON object "
                            "matching the contract, nothing else.")
                    continue
                return None
            # never keep what the caller spoke for verification
            spoken = out.verification
            # An identity fact (date of birth, father's name) is never kept or shown. Four digits
            # alone, in a request ("my card ending 4242"), also verify the caller (PD-02) but are
            # the card the caller means: keep the sentence and the digits as a lookup key
            if spoken and (spoken.dob or spoken.father_name):
                self.redact_customer_turn = True
                # only digits actually in this sentence: a model may fill card_last4 from an
                # earlier turn, and that must not hide the card the caller named before
                said = self.message.translate(ctxmod.DEVANAGARI_DIGITS)
                self._verification_digits = {d for d in (spoken.card_last4, spoken.mobile_last4)
                                             if d and d in said}
            kept = out.model_copy(update={"verification": None})
            self._span("coordinator", "COORDINATOR", result, version_id=prompt.agent_version_id,
                       prompt_hash=prompt.prompt_hash,
                       meta={"intents": [i.code for i in kept.intents],
                             "confirmation": kept.confirmation, "topic_switch": kept.topic_switch})
            return out
        return None

    # -- 2. compose --------------------------------------------------------------------------
    async def compose(self, facts: dict[str, Any], fallback: str) -> str:
        prompt = await self._prompt(COORDINATOR)
        instruction = (prompt.text + "\n\n## COMPOSE MODE\nDo not output JSON. Reply to the caller in "
                       f"at most two short spoken sentences, language mode {self.language}, using "
                       "only the facts given. Do not invent anything.")
        result = await self._model(role="compose", agent=COORDINATOR, instruction=instruction,
                                   user_text=json.dumps(facts, default=str),
                                   own_limit=settings.harness_compose_timeout_s,
                                   minimum=COMPOSE_MIN_S)
        if result is None or not result.text.strip():
            self._span("compose", "COORDINATOR", None, status="FALLBACK",
                       version_id=prompt.agent_version_id)
            return fallback
        self._span("compose", "COORDINATOR", result, version_id=prompt.agent_version_id,
                   prompt_hash=prompt.prompt_hash)
        return result.text.strip()[:600]

    # -- tools run by the harness itself -------------------------------------------------------
    async def _ctx(self, agent: str, task_ref: str | None = None, intent_id: str | None = None):
        return await asyncio.to_thread(
            lambda: harness_context(session_id=self.vs_id, account_id=self.account_id,
                                    agent_code=agent, turn_id=self.turn_id, task_ref=task_ref,
                                    intent_id=intent_id, guard=self.guard))

    async def handoff(self, reason: str, team: str = "") -> None:
        ctx = await self._ctx(COORDINATOR)
        out = await asyncio.to_thread(_call_tool, REGISTRY["handoff_to_human"].wrapped, ctx,
                                      reason, team)
        self.handoff_ok = isinstance(out, dict) and out.get("ok") is not False

    async def escalate(self, reason: str, phrase: str = "HANDOFF", team: str = "") -> None:
        await self.handoff(reason, team)
        self.move(State.ESCALATED)
        self.close_status = "ESCALATED"
        self.active["task"] = None
        self.reply_with(say(phrase, self.language), State.ESCALATED)
        raise _Done()

    async def verify(self, details: contracts.Verification) -> dict[str, Any]:
        ctx = await self._ctx(COORDINATOR)
        out = await asyncio.to_thread(
            _call_tool, REGISTRY["verify_caller"].wrapped, ctx, details.dob or "",
            details.card_last4 or "", details.mobile_last4 or "", details.father_name or "")
        return out

    # -- evidence -----------------------------------------------------------------------------
    def _write_evidence(self, db) -> list[str]:
        """Operation ids of this turn's writes that the operation table says COMPLETED."""
        rows = db.scalars(select(AgentToolCall).where(
            AgentToolCall.session_id == self.vs_id, AgentToolCall.turn_id == self.turn_id,
            AgentToolCall.tool_name.in_(WRITE_TOOLS),
            AgentToolCall.status.in_(("OK", "REPLAYED")), AgentToolCall.operation_id.is_not(None)))
        return [r.operation_id for r in rows
                if (op := db.get(Operation, r.operation_id)) is not None
                and op.status == "COMPLETED"]

    # -- 2b. which card: found by the harness, never guessed ---------------------------------------
    @staticmethod
    def _needs_card(code: str) -> bool:
        spec = request_specs.get(code)
        return bool(spec) and any(r["field"] == "card_id" and r["source"] == "tool:list_cards"
                                  and not r.get("optional") for r in spec.get("required", []))

    def _card_label(self, card: dict[str, Any]) -> str:
        network = readback.NETWORKS.get(str(card.get("network", "")).upper(),
                                        str(card.get("network", "")).title())
        return locale.text("CARD_LABEL", self.language, variant=network,
                           last4=locale.digits(str(card.get("last4", "")), self.language))

    async def resolve_card(self, task: dict[str, Any], prefix: str) -> None:
        """For a request that acts on one card: when the caller has said the last four digits,
        look the card up through the same checkpoint the specialist uses (allow-list,
        verification, account scope, trace) and hand the result to the specialist, so it does not
        ask what it was already told. No digits: ask once. No match or several: ask. Never
        picks a card on its own, and never invents a lookup path around the tool controls."""
        code, mode = task["code"], self.language
        if not self._needs_card(code) or task.get("card"):
            return
        # an utterance that also carried verification details is never stored or shown to a
        # model, but it may still say which card: its other four-digit numbers count, the
        # verification digits do not
        digits = await _db(lambda s: ctxmod.four_digit_mentions(
            s, self.vs_id, since_seq=task.get("started_seq"), exclude_turn_id=self.turn_id,
            current=self.message, ignore=self._verification_digits))
        if not digits:
            if task.get("card_asked"):                  # asked once: the caller does not know them
                task["card_unknown"] = True
                return
            task["card_asked"], task["status"] = True, "NEED_INFO"
            self.reply_with(prefix + say("ASK_CARD_DIGITS", mode), State.SPECIALIST_ACTIVE)
            raise _Done()
        if not self.deadline.can_start(1.0):
            return                                      # no time: the specialist will look itself
        ctx = await self._ctx(task["agent"], code)
        found: dict[str, dict[str, Any]] = {}
        for last4 in digits[:3]:
            try:
                res = await asyncio.wait_for(
                    asyncio.to_thread(_call_tool, REGISTRY["list_cards"].wrapped, ctx,
                                      account_id=self.account_id, last4=last4),
                    timeout=self.deadline.budget(settings.harness_specialist_timeout_s))
            except Exception:                           # timeout or a crash: fall back, never block
                res = {"ok": False, "error": "LOOKUP_FAILED"}
            if res.get("ok") is False:
                self.warnings.append(f"card lookup failed: {res.get('error')}")
                task["card_lookup_failed"] = True
                return
            for card in res.get("matches") or []:
                found[card["card_id"]] = card
        task.pop("card_lookup_failed", None)
        if not found:
            task["status"] = "NEED_INFO"
            self.reply_with(prefix + say("CARD_NO_MATCH", mode, last4=locale.digits(digits[0], mode)),
                            State.SPECIALIST_ACTIVE)
            raise _Done()
        if len(found) > 1:
            labels = []
            for card in found.values():
                expiry = card.get("expiry")
                labels.append(self._card_label(card) + (
                    ", " + locale.text("CARD_EXPIRY", mode, expiry=expiry) if expiry else ""))
            task["status"] = "NEED_INFO"
            self.reply_with(prefix + say("ASK_CARD_WHICH", mode,
                                         cards=f" {locale.text('WORD_OR', mode)} ".join(labels)),
                            State.SPECIALIST_ACTIVE)
            raise _Done()
        card = next(iter(found.values()))
        task["card"] = {"card_id": card["card_id"], "last4": card["last4"],
                        "network": card.get("network"), "status": card.get("status")}

    # -- 3. the specialist -----------------------------------------------------------------------
    async def run_specialist(self, task: dict[str, Any]) -> SpecialistResult:
        if not self.deadline.can_start(SPECIALIST_MIN_S):
            self.warnings.append("specialist: no time to start")
            return SpecialistResult("NO_TIME")
        agent, code = task["agent"], task["code"]
        prompt = await self._prompt(agent, code)
        self.specialist_version_id, self.prompt_hash = prompt.agent_version_id, prompt.prompt_hash
        history = await _db(lambda s: ctxmod.history_block(
            s, self.vs_id, exclude_turn_id=self.turn_id, max_turns=ctxmod.SPECIALIST_TURNS,
            since_seq=task.get("started_seq")))
        # what the caller said to verify is never shown to a model: the request is in the history
        current = "[the caller has just verified]" if self.redact_customer_turn else self.message
        hint = ""
        if task.get("card"):
            c = task["card"]
            hint = (f"RESOLVED CARD (looked up by the system on this account): card_id={c['card_id']}, "
                    f"{c.get('network')} ending {c['last4']}, status {c.get('status')}. Use this card_id. "
                    "Do not call list_cards and do not ask which card.")
        elif task.get("card_unknown"):
            hint = ("The caller does not know the card's digits. Call list_cards with no digits, "
                    "describe each active card by network and last four digits, and ask which one.")
        elif task.get("card_lookup_failed"):
            hint = "The system's card lookup failed. Call list_cards yourself with the digits the caller said."
        user_text = ctxmod.user_message(
            history, current,
            (f"TASK: {code}" if len(request_specs.group_of(code)) == 1 else
             "TASK: one of " + ", ".join(request_specs.group_of(code)))
            + (f" - {task['summary']}" if task.get("summary") else ""),
            ("Choose the request from what the caller said, not from the order listed: ask for nothing "
             "they have not asked to change (no limits for a plain on/off, no on/off for a plain limit).")
            if len(request_specs.group_of(code)) > 1 else "",
            hint)
        ctx = await self._ctx(agent, code, intent_id=task.get("retry_intent_id"))
        tools = adk_tools(agent)
        hint = SPECIALIST_CONTRACT
        last_error = ""
        for attempt in range(2):
            with use_context(ctx):
                result = await self._model(role="specialist", agent=agent,
                                           instruction=prompt.text + hint, user_text=user_text,
                                           own_limit=settings.harness_specialist_timeout_s,
                                           minimum=SPECIALIST_MIN_S, tools=tools,
                                           output_schema=contracts.SpecialistOut, retries=0)
            in_flight = await _db(lambda s: s.scalars(select(AgentToolCall).where(
                AgentToolCall.session_id == self.vs_id, AgentToolCall.turn_id == self.turn_id,
                AgentToolCall.status == "IN_PROGRESS")).all())
            if in_flight:
                call = in_flight[-1]
                self.active["uncertain"] = {
                    "intent_id": call.intent_id, "tool_call_id": call.tool_call_id,
                    "idempotency_key": call.idempotency_key, "operation_id": None,
                    "status": "UNCERTAIN", "session_id": self.vs_id,
                    "last_reconciled_at": datetime.now(timezone.utc).isoformat(),
                    "task_code": code}
                self._span(f"specialist:{agent}", "SPECIALIST", result, status="UNCERTAIN_WRITE",
                           version_id=prompt.agent_version_id, prompt_hash=prompt.prompt_hash,
                           policy_ids=prompt.policy_ids)
                return SpecialistResult("UNCERTAIN")
            if result is None:
                self._span(f"specialist:{agent}", "SPECIALIST", None, status="ERROR",
                           version_id=prompt.agent_version_id, prompt_hash=prompt.prompt_hash)
                return SpecialistResult("FAILED", note="specialist unavailable")
            try:
                out = contracts.parse(contracts.SpecialistOut, result.text)
            except contracts.ContractError as exc:
                last_error = str(exc)
                self._span(f"specialist:{agent}", "SPECIALIST", result, status="BAD_OUTPUT",
                           version_id=prompt.agent_version_id, prompt_hash=prompt.prompt_hash,
                           policy_ids=prompt.policy_ids,
                           meta={"error": last_error, "raw": mask_text(result.text)[:600]})
                # retried only because no write happened in the failed attempt (checked above)
                if attempt == 0 and self.deadline.can_start(SPECIALIST_MIN_S):
                    hint = ("\n\nYour last answer was not valid JSON for the contract. Answer "
                            "with ONE JSON object only.")
                    continue
                return SpecialistResult("FAILED", note="bad specialist output")
            self._span(f"specialist:{agent}", "SPECIALIST", result,
                       version_id=prompt.agent_version_id, prompt_hash=prompt.prompt_hash,
                       policy_ids=prompt.policy_ids,
                       meta={"status": out.status,
                             "tools": [r["name"] for r in result.tool_responses]})
            return await self._check_specialist(out, task)
        return SpecialistResult("FAILED", note=last_error or "no usable answer")

    async def _spoken_read_back(self, pending: ToolConfirmation) -> str | None:
        """What the caller is asked to agree to, built by the harness from the stored
        arguments; None when the request has no template yet."""
        def build(session):
            try:
                return readback.build(session, pending, self.language)
            except readback.NoReadBack as exc:
                logger.info("no harness read-back for %s: %s", pending.tool_name, exc)
                return None
        return await _db(build)

    async def _check_specialist(self, out: contracts.SpecialistOut,
                                task: dict[str, Any]) -> SpecialistResult:
        """Believe the specialist only as far as the database agrees."""
        status, note = out.status, ""
        if status == "DONE" and BY_CODE.get(task["code"]) and BY_CODE[task["code"]].category in (
                "REQUEST", "COMPLAINT"):
            if not await _db(self._write_evidence):
                status, note = "FAILED", "claimed DONE with no completed operation"
        if status == "NEEDS_CONFIRMATION":
            pending = await _db(lambda s: ConfirmationService(s).pending(self.vs_id))
            if pending is None:
                status, note = "FAILED", "claimed a confirmation that does not exist"
            else:
                # a group task (the coordinator named the lead): from here the exact code is the
                # request the specialist actually raised
                raised = readback.code_of(pending.exec_args or {})
                if raised and raised != task["code"] and raised in request_specs.group_of(task["code"]):
                    task["code"] = raised
                spoken = await self._spoken_read_back(pending)
                if spoken is None:                  # no template yet, or it cannot be filled
                    if request_specs.COVERAGE_COMPLETE:
                        status, note = "FAILED", "no read-back can be built for this request"
                    spoken = out.say.strip() or pending.read_back
                if status == "NEEDS_CONFIRMATION":
                    self.confirmation = {"confirmation_id": pending.confirmation_id,
                                         "read_back": spoken,
                                         "expires_at": pending.expires_at.isoformat()}
                    out = out.model_copy(update={"say": spoken})
        if note:
            self.warnings.append(note)
        return SpecialistResult(status, out.say.strip(), list(out.follow_up_intents),
                                dict(out.entities), note)

    # -- routing ------------------------------------------------------------------------------------
    @staticmethod
    def _order(intents: list[dict[str, str]]) -> list[dict[str, str]]:
        def rank(i: dict[str, str]) -> int:
            return SAFETY_ORDER.index(i["code"]) if i["code"] in SAFETY_ORDER else len(SAFETY_ORDER)
        return sorted(intents, key=rank)          # stable: same rank keeps the order spoken

    def _merge_queue(self, new_items: list[contracts.Intent], after: str | None = None,
                     card: dict[str, Any] | None = None) -> None:
        """Add requested intents to the queue. ``after`` marks a follow-up a specialist
        proposed while working on that request: it is dropped if that request is declined."""
        have = {i["code"] for i in self.queue}
        for item in new_items:
            if item.code in BY_CODE and item.code not in have:
                summary = "" if self.redact_customer_turn else mask_text(item.summary)
                entry = {"code": item.code, "summary": summary, "seq": self.turn_seq}
                if after:
                    entry["after"] = after
                    if card:                       # a proposal about the same card is not re-asked
                        entry["card"] = card
                self.queue.append(entry)
                have.add(item.code)
        self.queue = self._order(self.queue)

    def _queue_offers(self, code: str | None, exec_args: dict[str, Any] | None) -> None:
        """What the request's spec says to offer once it is done, decided from the arguments
        the caller confirmed (for example reason_code LOST, STOLEN or DAMAGED), never from
        a model's wording. So a replacement is never offered to a caller who merely wants to
        stop using a card."""
        spec = request_specs.get(code or "")
        queued = {i["code"] for i in self.queue}
        values = readback.values_of(spec, exec_args or {}) if spec else {}
        card = (self.active.get("task") or {}).get("card")
        for rule in (spec.get("after_success") or []) if spec else []:
            wanted = {str(v).upper() for v in rule["when"]["in"]}
            on = str(values.get(rule["when"]["field"]) or "").upper() in wanted
            if on and rule["offer"] in BY_CODE and rule["offer"] not in queued and rule["offer"] != code:
                entry = {"code": rule["offer"], "summary": "", "seq": self.turn_seq, "after": code or ""}
                if card:                      # the same card: the caller is not asked again
                    entry["card"] = card
                self.queue.append(entry)
                queued.add(rule["offer"])

    def _close_task(self, outcome: str, ref: Any = None) -> None:
        task = self.active.get("task") or {}
        if task:
            line = f"{task['code']}: {outcome}" + (f" (request {ref})" if ref else "")
            self.summary = memory.append_summary(self.summary, line)
        self.active["task"] = None

    def _park_task(self) -> None:
        task = self.active.get("task")
        if task and task.get("status") in ("NEED_INFO", "NEEDS_CONFIRMATION"):
            self.parked.append({k: v for k, v in task.items() if k != "confirmation_id"})
        self.active["task"] = None

    async def route(self, target: dict[str, str], *, prefix: str = "", continuing: bool = False) -> None:
        code = target["code"]
        owner = (await self.owners()).get(code, [None])[0] if code in BY_CODE else None
        if owner is None:
            self.queue = [i for i in self.queue if i["code"] != code]
            self.reply_with(say("CLARIFY", self.language), State.LISTENING)
            raise _Done()
        if request_specs.spec_required(owner) and code not in await _db(
                lambda s: supported_codes(s, owner)):
            # fail closed: no pinned spec, so no specialist prompt for it, whatever the model named
            self.queue = [i for i in self.queue if i["code"] != code]
            self.warnings.append(f"{code} has no pinned spec: not executable")
            self.reply_with(say("NOT_YET", self.language), State.LISTENING)
            raise _Done()
        self.move(State.ROUTING)
        if continuing and self.active.get("task"):
            task = self.active["task"]
            task["turns"] = int(task.get("turns", 0)) + 1
        else:
            # the specialist reads the conversation from where the request was first stated,
            # which can be turns earlier (the caller had to verify first)
            task = {"code": code, "agent": owner, "summary": target.get("summary", ""),
                    "status": "NEED_INFO", "started_seq": target.get("seq", self.turn_seq), "turns": 1}
            if target.get("card"):
                task["card"] = target["card"]
            self.active["task"] = task
        if task["turns"] > MAX_TASK_TURNS:
            await self.escalate("too many turns on one request", "HANDOFF")
        self.move(State.SPECIALIST_ACTIVE)
        self.agent, self.route_name = owner, f"specialist:{owner}"
        await self.resolve_card(task, prefix)           # may ask the caller and end the turn
        result = await self.run_specialist(task)
        await self.after_specialist(result, task, prefix)

    async def after_specialist(self, result: SpecialistResult, task: dict[str, Any],
                               prefix: str) -> None:
        mode = self.language
        status = result.status
        for key, value in result.entities.items():
            self.entities[str(key)[:48]] = {
                "value": mask_json(value), "source": "CONVERSATION", "authoritative": False,
                "observed_at": datetime.now(timezone.utc).isoformat()}
        self._merge_queue(result.follow_ups, after=task["code"], card=task.get("card"))
        self.queue = [i for i in self.queue if i["code"] != task["code"]]

        if status == "NO_TIME":
            self.reply_with(say("STILL_WORKING", mode), State.SPECIALIST_ACTIVE)
        elif status == "UNCERTAIN":
            task["status"] = "UNCERTAIN"
            self.reply_with(say("STILL_PROCESSING", mode), State.LISTENING)
        elif status == "NEED_INFO":
            task["status"] = "NEED_INFO"
            self.reply_with(prefix + (result.say or say("CLARIFY", mode)), State.SPECIALIST_ACTIVE)
        elif status == "NEEDS_CONFIRMATION":
            task["status"] = "NEEDS_CONFIRMATION"
            task["confirmation_id"] = (self.confirmation or {}).get("confirmation_id")
            self.move(State.CONFIRMING)
            self.reply_with(prefix + (result.say or say("CONFIRM_AGAIN", mode)), State.CONFIRMING)
        elif status in ("DONE", "DENIED"):
            self._close_task("done" if status == "DONE" else "declined")
            self.move(State.RESPONDING)
            if self.queue:
                text = await self.compose(
                    {"outcome": status, "specialist_said": result.say,
                     "next_request": self.queue[0]["code"],
                     "next_summary": self.queue[0].get("summary", "")},
                    fallback=result.say or say("ANYTHING_ELSE", mode))
            else:
                text = result.say or say("ANYTHING_ELSE", mode)
            self.reply_with(prefix + text, State.LISTENING)
        elif status == "HANDOFF":
            await self.escalate(result.say or "specialist asked for a human", "HANDOFF")
        else:                                                        # FAILED
            self._close_task("failed")
            self.move(State.RESPONDING)
            self.reply_with(say("FAILED", mode), State.LISTENING)

    # -- confirmation ----------------------------------------------------------------------------------
    def _final_phrase(self) -> str | None:
        """The extra "are you sure?" a spec asks for before an irreversible request (PD-04)."""
        code = (self.active.get("task") or {}).get("code") or ""
        spec = request_specs.get(code)
        return ((spec.get("confirmation") or {}).get("final") if spec else None) or None

    async def confirmed(self, conf: dict[str, Any]) -> None:
        mode = self.language
        if not self.verified:                      # verification lapsed; the confirmation stays
            self.move(State.VERIFYING)
            self.reply_with(say("ASK_VERIFY", mode), State.VERIFYING)
            raise _Done()
        await self.guard_confirmed(conf)           # care open or unclear yes: not run
        final = self._final_phrase()
        if final and self.active.get("final_ask") != conf["id"]:
            # the first yes is not enough: ask once more, execute only on the second
            self.active["final_ask"] = conf["id"]
            self.reply_with(say(final, mode), State.CONFIRMING)
            self.confirmation = {"confirmation_id": conf["id"], "read_back": say(final, mode)}
            return
        self.active.pop("final_ask", None)
        if conf["status"] == "PENDING":
            try:
                await _db(lambda s: ConfirmationService(s).confirm(self.vs_id, conf["id"],
                                                                   turn_id=self.turn_id))
            except ApiError:
                self.reply_with(say("CONFIRMATION_LAPSED", mode), State.LISTENING)
                self.active["task"] = None
                raise _Done()
        await self.execute_confirmed(conf)

    async def execute_confirmed(self, conf: dict[str, Any]) -> None:
        mode = self.language
        row = await _db(lambda s: ConfirmationService(s).executable(conf["id"]))
        if row is None:
            self.reply_with(say("CONFIRMATION_LAPSED", mode), State.LISTENING)
            self.active["task"] = None
            raise _Done()
        tool, agent, exec_args, task_ref = row.tool_name, row.agent_code, dict(row.exec_args), row.task_ref
        ctx = await self._ctx(agent, task_ref)
        key = idempotency_key_for(tool, account_id=self.account_id, session_id=self.vs_id,
                                  intent_id=conf["id"], call_args=exec_args)
        self.move(State.SPECIALIST_ACTIVE)
        self.agent, self.route_name = agent, f"confirmed:{tool}"
        if not self.deadline.can_start(1.0):
            self.reply_with(say("STILL_WORKING", mode), State.CONFIRMING)
            raise _Done()
        started = time.monotonic()
        if self.probe is not None:
            self.probe.write_started = True     # from here the turn must not be cancelled
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(_call_tool, REGISTRY[tool].wrapped, ctx,
                                  **exec_args, confirmation_id=conf["id"]),
                timeout=self.deadline.budget(settings.harness_specialist_timeout_s))
        except asyncio.TimeoutError:
            # The write may still be running in its thread. Never retry; reconcile next turn.
            call = await _db(lambda s: s.scalar(select(AgentToolCall).where(
                AgentToolCall.session_id == self.vs_id, AgentToolCall.idempotency_key == key
            ).order_by(AgentToolCall.started_at.desc()).limit(1)))
            self.active["uncertain"] = {
                "intent_id": conf["id"], "tool_call_id": call.tool_call_id if call else None,
                "idempotency_key": key, "operation_id": None, "status": "UNCERTAIN",
                "session_id": self.vs_id, "confirmation_id": conf["id"], "task_code": task_ref,
                "last_reconciled_at": datetime.now(timezone.utc).isoformat()}
            self.warnings.append("confirmed write did not finish in time; will reconcile")
            self.move(State.RESPONDING)
            self.reply_with(say("STILL_PROCESSING", mode), State.LISTENING)
            raise _Done()
        self._span(f"execute:{tool}", "TOOL", None, meta={
            "latency_ms": int((time.monotonic() - started) * 1000), "ok": bool(result.get("ok"))})
        await self.finish_confirmed(conf, result, task_ref, exec_args)

    async def finish_confirmed(self, conf: dict[str, Any], result: dict[str, Any],
                               task_ref: str | None, exec_args: dict[str, Any] | None = None) -> None:
        mode = self.language
        self.move(State.RESPONDING)
        if result.get("ok") is not False:
            sr_id, op_id = result.get("service_request_id"), result.get("operation_id")
            proven = op_id is not None and await _db(
                lambda s: (op := s.get(Operation, op_id)) is not None and op.status == "COMPLETED")
            if not proven:                          # never trust a claimed success
                self.warnings.append("write reported ok without a completed operation")
                self._close_task("unconfirmed")
                self.reply_with(say("FAILED", mode), State.LISTENING)
                return
            facts = await _db(lambda s: _request_facts(s, sr_id))
            self._queue_offers(task_ref, exec_args)
            self._close_task("done", facts.get("number"))
            # The outcome of a change is stated in fixed words built only from the database
            # (what it was, its number, whether it is done or waiting). A model never words it:
            # the first live run had one claim a card was blocked when only a complaint was filed.
            tail = say("ANYTHING_ELSE", mode)
            if self.queue:
                # something else was asked for or proposed: offer it, never start it unasked
                offer = self.queue.pop(0)
                self.active["offer"] = {k: v for k, v in offer.items() if k in ("code", "summary", "card")}
                tail = say("OFFER_NEXT", mode, name=locale.request_name(offer["code"], mode))
            self.reply_with(_outcome_sentence(facts, mode) + " " + tail, State.LISTENING)
            return
        error = str(result.get("error") or "")
        if error in RETRYABLE_ERRORS:               # the confirmation stays CONFIRMED: retry, same key
            task = self.active.get("task")
            if task:
                task["status"] = "NEEDS_CONFIRMATION"
            self.move(State.CONFIRMING)
            self.reply_with(say("RECOVERED_FAILED", mode), State.CONFIRMING)
            return
        await _db(lambda s: ConfirmationService(s).cancel(self.vs_id, reason=f"failed: {error}"[:100]))
        self._close_task("failed")
        reason = mask_text(str(result.get("message") or ""))[:240]
        self.reply_with(say("REFUSED", mode, reason=reason) if reason else say("FAILED", mode),
                        State.LISTENING)

    # -- reconcile a lost write -------------------------------------------------------------------------
    async def reconcile_flow(self) -> None:
        uncertain = self.active["uncertain"]
        found = await _db(lambda s: reconcile.check(s, uncertain))
        mode = self.language
        if found.kind == reconcile.COMPLETED:
            self.active["uncertain"] = None
            self._close_task("done", found.request_number)
            self.reply_with(say("RECOVERED_DONE", mode, ref=locale.reference(found.request_number or "", mode)),
                            State.LISTENING)
        elif found.kind == reconcile.PROCESSING:
            uncertain["last_reconciled_at"] = datetime.now(timezone.utc).isoformat()
            self.reply_with(say("STILL_PROCESSING", mode), State.LISTENING)
        elif found.kind == reconcile.FAILED_RETRY:
            self.active["uncertain"] = None
            task = self.active.get("task") or {}
            if uncertain.get("confirmation_id"):     # still CONFIRMED: a yes retries under the same key
                task["status"] = "NEEDS_CONFIRMATION"
                self.active["task"] = task
                self.reply_with(say("RECOVERED_FAILED", mode), State.CONFIRMING)
            else:
                self.active["task"] = None
                self.reply_with(say("RECOVERED_FAILED", mode), State.LISTENING)
        else:
            self.warnings.append(f"outcome uncertain: {found.detail}; key {uncertain.get('idempotency_key')}")
            await self.escalate(f"uncertain write {uncertain.get('idempotency_key')}", "UNCERTAIN_HANDOFF")
        raise _Done()

    # -- 3b. the guardrails: care, out of scope, confidence --------------------------------------------------
    def _language_in_use(self, db) -> str | None:
        """The language the call is in for the guardrails (a code like ``ta``): the one asked
        for, else the one the session holds, else the customer's saved preference."""
        return (languages.normalise(self.requested_language)
                or languages.normalise(self.snap.get("session_language"))
                or PreferenceService(db).preferred_code(self.account_id))

    async def guard_turn(self) -> None:
        """Run ``guardrails.begin_turn`` before the coordinator. A high-severity care signal
        answers with the scripted care reply and hands the call to a person; an out-of-scope
        request (prompt injection, a CVV or PIN, another customer's account, a product we do
        not offer, off topic) is deflected. Neither runs a model or a tool. Otherwise the turn
        goes on with ``self.guard`` set when care is open or the caller was unclear: the tool
        checkpoint then refuses what would change the account. If the check itself cannot run,
        the turn fails closed: no model runs without it."""
        try:
            in_use = await _db(self._language_in_use)
            check = await asyncio.to_thread(guardrails.begin_turn, self.account_id, self.vs_id,
                                            self.message, in_use)
        except Exception:
            logger.exception("guardrails failed")
            self.warnings.append("guardrails unavailable: turn not run")
            self.reply_with(say("APOLOGY", self.language), self.machine.rested)
            raise _Done()
        self.check, self.guard = check, check.guard
        if check.care_reply:
            self.spoken = harness_mode(check.language) or check.language
            self.engine_label, self.route_name = "care_handoff", "guardrail:care"
            reason = guardrails.care_escalation_reason(check) or "Customer needs care"
            if self.active.get("uncertain"):
                reason += (f"; an earlier write may be unconfirmed "
                           f"(key {self.active['uncertain'].get('idempotency_key')})")
            try:
                await self.handoff(reason)
            except Exception:                      # the caller still hears the care reply
                logger.exception("care hand-off failed")
                self.warnings.append("care hand-off failed; end_turn marks the call")
            await _db(lambda s: ConfirmationService(s).cancel(self.vs_id, reason="caller needs care"))
            self.move(State.ESCALATED)
            self.close_status = "ESCALATED"
            self.active["task"] = None
            self.reply_with(check.care_reply, State.ESCALATED)
            raise _Done()
        if check.out_of_scope_reply:
            self.spoken = harness_mode(check.language) or check.language
            self.engine_label, self.route_name = "out_of_scope_guard", "guardrail:out_of_scope"
            # nothing was asked of the account: a confirmation or task already open stays as it was
            rest = self.snap["state"]
            self.reply_with(check.out_of_scope_reply,
                            rest if rest in (State.CONFIRMING, State.SPECIALIST_ACTIVE,
                                             State.VERIFYING) else State.LISTENING)
            raise _Done()

    async def guard_confirmed(self, conf: dict[str, Any]) -> None:
        """A caller's yes would run the waiting write. If this turn's guard would refuse that
        write at the checkpoint, do not even mark it confirmed: an unclear yes is asked again
        (the confirmation stays waiting); with care open the write is cancelled."""
        if not self.guard:
            return
        tool, args = await _db(lambda s: (lambda r: (r.tool_name, dict(r.exec_args or {})))(
            s.get(ToolConfirmation, conf["id"])))
        refused = guard_refusal(self.guard, tool, args)
        if refused is None:
            return
        mode = self.language
        if refused["error"] == "LOW_CONFIDENCE":
            self.warnings.append("a yes was not clear enough to run the write; asked again")
            self.reply_with(say("CONFIRM_AGAIN", mode), State.CONFIRMING)
            self.confirmation = {"confirmation_id": conf["id"], "read_back": conf["read_back"]}
        else:
            self.warnings.append(f"guard {refused['error']}: the waiting write was cancelled")
            await _db(lambda s: ConfirmationService(s).cancel(
                self.vs_id, reason=f"guard: {self.guard}"[:100]))
            self._close_task("cancelled by guard")
            self.move(State.RESPONDING)
            self.reply_with(say("FAILED", mode), State.LISTENING)
        raise _Done()

    async def close_guard(self) -> None:
        """After the turn: the confidence score, and escalation after repeated unclear turns
        (``guardrails.end_turn``), from this turn's own tool calls."""
        if self.check is None:
            return
        final = self.final_state or self.machine.rested
        # a call already handed over (the hand-off tool marked it) or ended is not escalated twice
        handed = self.handoff_ok or final in (State.COMPLETED, State.FAILED)
        try:
            traces = await _db(lambda s: _turn_traces(s, self.vs_id, self.turn_id))
            self.confidence = await asyncio.to_thread(
                guardrails.end_turn, self.vs_id, self.check, traces, handed_off=handed)
        except Exception:
            logger.exception("confidence not recorded")
            self.warnings.append("confidence not recorded")
            return
        if self.confidence.get("escalated") and not handed and final not in TERMINAL:
            # unclear twice in a row: end_turn marked the session; the call goes to a person
            await _db(lambda s: ConfirmationService(s).cancel(self.vs_id, reason="escalated"))
            self.close_status = "ESCALATED"
            self.active["task"] = None
            self.final_state = State.ESCALATED
            self.machine.trail.append(State.ESCALATED.value)
            self.reply = (self.reply + " " + say("HANDOFF", self.language)).strip()

    # -- 4. the decision loop ---------------------------------------------------------------------------------
    async def process(self) -> None:
        mode = self.language
        if self.snap["state"] in TERMINAL:
            self.reply_with(say("SESSION_ENDED", mode), self.snap["state"])
            return
        await self.guard_turn()                  # deterministic safety, before any model
        if self.active.get("uncertain"):
            await self.reconcile_flow()

        coord = await self.coordinate()
        if coord is None:
            return await self.model_down()
        self.active["failures"] = 0
        if coord.confirmation == "yes" and not looks_affirmative(self.message):
            # a confirmation changes the account: the caller's own words must agree
            self.warnings.append("coordinator read a yes that the words do not contain")
            coord = coord.model_copy(update={"confirmation": "none"})
        # the script the caller used decides when it can (Devanagari is Hindi); else the model
        self.language = mode = locale.locale_for_script(self.message) or coord.language
        codes = [i.code for i in coord.intents]
        account_intents = [i for i in coord.intents if i.code in BY_CODE]
        task = self.active.get("task")
        conf = self.snap["conf"]
        offer = self.active.get("offer")
        # A model often lists again what is already in hand: the open task, the offer, or a
        # request queued behind it (the context tells it what is queued). Only a code the
        # conversation does not know yet is something the caller newly asked for.
        known = ({q["code"] for q in self.queue} | ({offer["code"]} if offer else set())
                 | ({task["code"]} if task else set()))
        # a route group is one request to the coordinator: the task's code may be the member the
        # specialist raised (SET) while the coordinator keeps naming the group's lead (UPDATE)
        known |= {c for code in list(known) for c in request_specs.group_of(code)}
        fresh = [i for i in account_intents if i.code not in known]
        # (only for an offer: an unclear answer to a read-back is asked again, which is safe too)
        if (offer and not conf and coord.confirmation != "no" and not fresh
                and looks_negative(self.message) and not looks_affirmative(self.message)):
            # declining an offer changes nothing, so a plain no can be acted on without the model
            self.warnings.append("coordinator missed a no that the words contain")
            coord = coord.model_copy(update={"confirmation": "no"})

        if "HUMAN" in codes:
            await self.escalate("the caller asked for a human", "HANDOFF")

        # kept even if verification fails this turn. A model often restates the request in hand
        # while the caller is only saying yes: that is not a new request.
        self._merge_queue([i for i in coord.intents if not (task and i.code == task["code"])])
        prefix = "" if self.verified else await self.try_verify(coord)

        switched = coord.topic_switch or bool(fresh and task)

        if conf:
            if not switched:
                if coord.confirmation == "yes":
                    await self.confirmed(conf)
                    return
                if coord.confirmation == "no":
                    await _db(lambda s: ConfirmationService(s).cancel(self.vs_id, reason="caller declined"))
                    if task:     # what was proposed alongside it goes with it
                        self.queue = [i for i in self.queue if i.get("after") != task["code"]]
                    self._close_task("declined by caller")
                    self.move(State.RESPONDING)
                    self.reply_with(say("CANCELLED", mode), State.LISTENING)
                    return
                self.reply_with(say("CONFIRM_AGAIN", mode), State.CONFIRMING)
                asked = say(self._final_phrase(), mode) if (
                    self._final_phrase() and self.active.get("final_ask") == conf["id"]) else conf["read_back"]
                self.confirmation = {"confirmation_id": conf["id"], "read_back": asked}
                return
            await _db(lambda s: ConfirmationService(s).cancel(self.vs_id, reason="topic changed"))
        elif task and task.get("status") == "NEEDS_CONFIRMATION":
            # the confirmation lapsed (expired) while we waited
            self.active["task"] = None
            if coord.confirmation == "yes" and not account_intents:
                self.reply_with(say("CONFIRMATION_LAPSED", mode), State.LISTENING)
                return
            task = None

        if "CLOSING" in codes and not account_intents:
            return await self.close_call(coord)

        if offer:
            self.active["offer"] = None              # an offer is answered or let go, once
            named = {i.code for i in account_intents}
            # accepted: a yes, or naming the offer, with nothing new asked for
            accepted = not fresh and coord.confirmation != "no" and (
                coord.confirmation == "yes" or offer["code"] in named)
            if accepted:
                self.queue = [i for i in self.queue if i["code"] != offer["code"]]
                self.queue.insert(0, {k: v for k, v in offer.items() if k in ("code", "summary", "card")})
            elif coord.confirmation == "no" and not fresh:
                self.queue = [i for i in self.queue if i["code"] != offer["code"]]
                self.move(State.RESPONDING)
                if self.queue:                       # something else is waiting: offer that next
                    nxt = self.queue.pop(0)
                    self.active["offer"] = {k: v for k, v in nxt.items() if k in ("code", "summary", "card")}
                    self.reply_with(say("OFFER_NEXT", mode, name=locale.request_name(nxt["code"], mode)),
                                    State.LISTENING)
                else:
                    self.reply_with(say("OK_ANYTHING_ELSE", mode), State.LISTENING)
                return
            else:                                    # the caller moved on: proposals go with the offer
                self.queue = [i for i in self.queue if "after" not in i]

        sticky = bool(task and task.get("status") == "NEED_INFO" and not switched
                      and (not fresh or task["code"] in [i.code for i in account_intents]))
        if task and switched and not sticky:
            self._park_task()
            task = None

        if sticky:
            target, continuing = {"code": task["code"], "summary": task.get("summary", "")}, True
        elif self.queue:
            target, continuing = self.queue.pop(0), False
        else:
            self.move(State.RESPONDING)
            if prefix:                                  # verified, with nothing yet to do
                fallback = say("HOW_CAN_I_HELP", mode)
            else:
                fallback = say("HOW_CAN_I_HELP" if "GREETING" in codes else "CLARIFY", mode)
            self.reply_with(prefix + (coord.reply.strip() or fallback), State.LISTENING)
            return

        if not self.verified:
            if not continuing:
                self.queue.insert(0, target)
            return await self.ask_to_verify(target)
        await self.route(target, continuing=continuing, prefix=prefix)

    async def try_verify(self, coord: contracts.CoordinatorOut) -> str:
        """Verify the caller if they gave an identifying detail *this utterance* (any one of the
        date of birth, the father's name, the last four digits of a card; PD-02), whether or not a
        request is waiting. Returns a short spoken prefix on success. Nothing is held between turns."""
        details = coord.verification
        if details and details.card_last4 and (
                any(i["code"] in LOST_CARD_CODES for i in self.queue)
                or any(i.code in LOST_CARD_CODES for i in coord.intents)
                or (self.active.get("task") or {}).get("code") in LOST_CARD_CODES):
            # whoever holds a lost or stolen card can read its digits out: they never verify the
            # caller for that (the reason a lost card asks for the date of birth or father's name)
            details = details.model_copy(update={"card_last4": None})
        if not (details and (details.dob or details.father_name or details.card_last4
                             or details.mobile_last4)):
            return ""
        self.move(State.VERIFYING)
        outcome = await self.verify(details)
        if outcome.get("verified"):
            self.verified = True
            return say("VERIFIED", self.language) + " "
        if outcome.get("locked") or outcome.get("ok") is False:
            await self.escalate("verification failed", "LOCKED")
        self.reply_with(say("VERIFY_RETRY", self.language), State.VERIFYING)
        raise _Done()

    async def ask_to_verify(self, target: dict[str, str]) -> None:
        self.move(State.VERIFYING)
        lost = any(i["code"] in LOST_CARD_CODES for i in self.queue) or target["code"] in LOST_CARD_CODES
        self.reply_with(say("ASK_VERIFY_LOST_CARD" if lost else "ASK_VERIFY", self.language),
                        State.VERIFYING)

    async def close_call(self, coord: contracts.CoordinatorOut) -> None:
        self.move(State.CLOSING)
        self.move(State.COMPLETED)
        self.close_status = "COMPLETED"
        self.active["task"] = None
        self.reply_with(coord.reply.strip() or say("GOODBYE", self.language), State.COMPLETED)

    async def model_down(self) -> None:
        self.active["failures"] = int(self.active.get("failures", 0)) + 1
        if self.active["failures"] >= MAX_MODEL_FAILURES:
            await self.escalate("the assistant could not understand repeatedly", "HANDOFF")
        self.reply_with(say("APOLOGY", self.language), self.machine.rested)

    async def run(self) -> None:
        try:
            await self.process()
        except _Done:
            pass
        except AssertionError:
            raise                      # a mis-scripted test must fail loudly, not become an apology
        except Exception:
            logger.exception("turn failed")
            self.warnings.append("unexpected error")
            self.reply_with(say("APOLOGY", self.language), self.machine.rested)
        await self.close_guard()


def _turn_traces(db, vs_id: str, turn_id: str) -> list[dict[str, Any]]:
    """This turn's tool calls as ``{tool, result, status}`` (what the confidence score reads)."""
    return [{"tool": c.tool_name, "result": c.result, "status": c.status}
            for c in db.scalars(select(AgentToolCall).where(
                AgentToolCall.session_id == vs_id, AgentToolCall.turn_id == turn_id
            ).order_by(AgentToolCall.started_at))]


def _request_facts(db, sr_id: str | None) -> dict[str, Any]:
    sr = db.get(ServiceRequest, sr_id) if sr_id else None
    if sr is None:
        return {}
    entry = BY_CODE.get(sr.catalogue_code or "")
    cycle = {}
    payload = sr.response_payload or {}
    if sr.catalogue_code == "BILLING_CYCLE_CHANGE" and payload.get("new_period_end"):
        # the effect the caller is told (PD-30): the new bill date and the payment due date after it
        from cms.models import Account

        bill = date.fromisoformat(str(payload["new_period_end"])[:10])
        account = db.get(Account, sr.account_id)
        cycle = {"bill_date": bill,
                 "due_date": bill + timedelta(days=int(getattr(account, "interest_free_days", 0) or 0))}
    return {**cycle, "number": sr.request_number, "code": sr.catalogue_code,
            "variant": readback.variant_suffix(sr.catalogue_code or "", sr.parameters),
            "action": entry.name if entry else sr.subject,
            "status": sr.service_request_status, "workflow": sr.workflow_type,
            "due": sr.sla_due_at}


def _outcome_sentence(facts: dict[str, Any], mode: str) -> str:
    """What happened, in the caller's language, from database facts only: the request's
    spoken name, its number read in groups, its real status and its due date."""
    code = str(facts.get("code") or "")
    name = (facts.get("variant") and locale.lookup("request_names", f"{code}_{facts['variant']}", mode)
            or locale.request_name(code, mode, default=str(facts.get("action") or "")))
    action = name or say("YOUR_REQUEST", mode)
    ref = locale.reference(facts.get("number") or "", mode) if facts.get("number") else ""
    if facts.get("status") in ("RESOLVED", "EXECUTED", "CLOSED", "APPROVED"):
        done = say("DONE_ACTION", mode, action=action, ref=ref)
        if facts.get("bill_date") and facts.get("due_date"):
            today = datetime.now(timezone.utc).date()
            done += " " + say("BILLING_CYCLE_EFFECT", mode,
                              bill=locale.spoken_date(facts["bill_date"], mode, today=today),
                              due=locale.spoken_date(facts["due_date"], mode, today=today))
        return done
    # waiting for approval says so; a request that is only open with our team says that
    approval = facts.get("status") == "PENDING_APPROVAL"
    due = facts.get("due")
    if due is not None:
        return say("PENDING_ACTION" if approval else "TEAM_ACTION", mode, action=action, ref=ref,
                   date=locale.spoken_date(due.date() if hasattr(due, "date") else due, mode,
                                           today=datetime.now(timezone.utc).date()))
    return say("PENDING_ACTION_NODATE" if approval else "TEAM_ACTION_NODATE", mode, action=action, ref=ref)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------
async def open_session(account_id: str, session_id: str | None = None, *,
                       channel: str = "CHAT") -> str:
    """The harness call for this account (created under the coordinator if it is new), for a
    channel that has to show a call id before the caller's first words."""
    return await _db(_ensure_session, account_id, session_id, channel)


async def run_turn(account_id: str, message: str, *, session_id: str | None = None,
                   engine: Engine | None = None, language: str | None = None,
                   channel: str = "CHAT", probe: TurnProbe | None = None) -> TurnResult:
    """Run one caller utterance through the harness. Raises 409 TURN_IN_PROGRESS when
    another turn on the same call holds the lease.

    ``language``: a language code the caller asked for (it starts the guardrails' choice of
    language; the words the caller used still win). ``channel`` names a new call's channel.
    ``probe`` (optional) reports how far the turn has got, so a caller can cancel it safely."""
    engine = engine or get_engine()
    if probe is not None:
        probe.entered = True
    vs_id = await _db(_ensure_session, account_id, session_id, channel)
    ttl = (settings.harness_turn_deadline_s + settings.harness_lease_grace_s)
    token, version = await asyncio.to_thread(lease.acquire, vs_id, ttl)
    committed = False
    try:
        snap = await _db(_snapshot, vs_id)
        turn = await _db(lambda s: ConversationStore(s).append_turn(vs_id, "CUSTOMER", message))
        turn_id, seq = turn.turn_id, turn.sequence_no
        if probe is not None:
            probe.turn_id = turn_id
        t = _Turn(engine, vs_id, account_id, message, token, snap, turn_id, seq,
                  requested_language=language, probe=probe)
        await t.run()
        result = await _commit(t, version)
        committed = True
        return result
    finally:
        if not committed:
            await asyncio.to_thread(lease.release, vs_id, token)


async def _commit(t: _Turn, expected_version: int) -> TurnResult:
    if t.probe is not None:
        t.probe.committing = True
    final = t.final_state or t.machine.rested
    if final not in RESTING:
        final = t.machine.rested
    active = dict(t.active)
    fields = {
        "state": final.value, "active_task": active, "pending_intents": t.queue,
        "parked_tasks": t.parked, "entities": t.entities, "context_summary": t.summary or None,
        "language": t.spoken or t.language, "active_agent": t.agent,
        # Token and cost totals are not written here: ConversationStore.record_span rolls
        # each span up to the session, so adding them again would count them twice.
    }
    won = await asyncio.to_thread(lease.commit, t.vs_id, t.token, expected_version, fields)
    if not won:
        raise Conflict("this turn was superseded by another worker", code="TURN_SUPERSEDED",
                       details={"voice_session_id": t.vs_id})
    latency_ms = int((time.monotonic() - t.started) * 1000)

    def finish(db) -> tuple[list[dict], list[dict]]:
        store = ConversationStore(db)
        if t.redact_customer_turn:
            db.get(VoiceTurn, t.turn_id).text = "[caller gave verification details]"
        agent_turn = store.append_turn(
            t.vs_id, "AGENT", t.reply, language=t.language, agent_code=t.agent, route=t.route_name,
            coordinator_version_id=t.coordinator_version_id,
            specialist_version_id=t.specialist_version_id, prompt_hash=t.prompt_hash,
            state_before=t.snap["state"].value, state_after=final.value, latency_ms=latency_ms)
        turn_span = store.record_span(
            t.vs_id, span_type="TURN", name="turn", turn_id=agent_turn.turn_id,
            latency_ms=latency_ms, status="OK",
            metadata={"trail": t.machine.trail, "warnings": t.warnings, "route": t.route_name})
        for span in t.spans:
            store.record_span(t.vs_id, turn_id=agent_turn.turn_id,
                              parent_span_id=turn_span.span_id, **span)
        # the customer turn of this exchange carries the same version ids
        if t.close_status:
            store.close_session(t.vs_id, status=t.close_status)
            memory.write_close_memory(db, t.vs_id)
        traces = _turn_traces(db, t.vs_id, t.turn_id)
        actions = [{"voice_action_id": a.voice_action_id, "action_type": a.action_type,
                    "reference_type": a.reference_type, "reference_id": a.reference_id,
                    "description": mask_text(a.description), "amount_paise": a.amount_paise}
                   for a in db.scalars(select(VoiceAction).where(
                       VoiceAction.session_id == t.vs_id).order_by(VoiceAction.acted_at))]
        return traces, actions

    traces, actions = await _db(finish)
    return TurnResult(
        session_id=t.vs_id, reply=t.reply, state=final.value, agent=t.agent,
        language=t.spoken or t.language, route=t.route_name, confirmation=t.confirmation,
        tool_traces=traces, logged_actions=actions,
        engine=t.engine_label or f"harness:{t.engine.name}", input_tokens=t.in_tokens,
        output_tokens=t.out_tokens, cost_usd_micros=t.cost, latency_ms=latency_ms,
        prompt_hash=t.prompt_hash, warnings=t.warnings, confidence=t.confidence)
