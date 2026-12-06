"""Harness building blocks: state machine, deadline, contracts, turn lease, confirmation CAS,
reconciliation and the model wrapper. No orchestration here."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from agents.harness import contracts, lease, reconcile
from agents.harness.deadline import Deadline
from agents.harness.llm import (ModelFailed, Script, ScriptedEngine, cost_usd_micros, run_model)
from agents.harness.phrases import say
from agents.harness.states import (RESTING, TERMINAL, TRANSITIONS, IllegalTransition, Machine,
                                   State, check)
from cms.core.db import SessionLocal, session_scope
from cms.core.errors import Conflict, IllegalState
from cms.core.ids import new
from cms.models import Operation, VoiceAgent, VoiceSession
from cms.models_agent import AgentToolCall, ToolConfirmation
from cms.seed import seed_voice_platform
from cms.services.confirmations import ConfirmationService


# ---------------------------------------------------------------------------
# state machine
# ---------------------------------------------------------------------------
def test_every_state_has_a_transition_row_and_terminals_lead_nowhere():
    assert set(TRANSITIONS) == set(State)
    for state in TERMINAL:
        assert TRANSITIONS[state] == frozenset()
    assert TERMINAL <= RESTING and State.ROUTING not in RESTING and State.RESPONDING not in RESTING


@pytest.mark.parametrize("before,after", [
    (State.GREETING, State.VERIFYING), (State.LISTENING, State.ROUTING),
    (State.ROUTING, State.SPECIALIST_ACTIVE), (State.SPECIALIST_ACTIVE, State.CONFIRMING),
    (State.CONFIRMING, State.SPECIALIST_ACTIVE), (State.RESPONDING, State.LISTENING),
    (State.CLOSING, State.COMPLETED), (State.SPECIALIST_ACTIVE, State.VERIFYING),
    (State.CONFIRMING, State.VERIFYING),
])
def test_allowed_transitions(before, after):
    check(before, after)


@pytest.mark.parametrize("before,after", [
    (State.COMPLETED, State.LISTENING), (State.ESCALATED, State.ROUTING),
    (State.GREETING, State.SPECIALIST_ACTIVE), (State.ROUTING, State.CONFIRMING),
    (State.CLOSING, State.LISTENING), (State.LISTENING, State.SPECIALIST_ACTIVE),
])
def test_illegal_transitions_are_refused(before, after):
    with pytest.raises(IllegalTransition):
        check(before, after)


def test_the_machine_keeps_a_trail_and_reports_the_resting_state():
    m = Machine(State.LISTENING)
    for to in (State.ROUTING, State.SPECIALIST_ACTIVE, State.RESPONDING):
        m.move(to)
    assert m.trail == ["LISTENING", "ROUTING", "SPECIALIST_ACTIVE", "RESPONDING"]
    assert m.rested == State.SPECIALIST_ACTIVE
    with pytest.raises(IllegalTransition):
        Machine(State.COMPLETED).move(State.LISTENING)


# ---------------------------------------------------------------------------
# deadline
# ---------------------------------------------------------------------------
class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_the_deadline_budgets_every_step_from_the_time_left():
    clock = FakeClock()
    d = Deadline(15, reserve_s=1.5, clock=clock)
    assert d.budget(4) == 4 and d.can_start(3)
    clock.t = 10.0
    assert d.remaining() == 5 and d.usable() == 3.5
    assert d.budget(10) == 3.5                       # the overall deadline beats the step limit
    assert d.can_start(3) and not d.can_start(3.6)
    clock.t = 13.8
    assert not d.can_start(1.5) and d.budget(4) == pytest.approx(0)
    clock.t = 15.1
    assert d.expired() and d.remaining() == 0 and d.budget(4) == 0


def test_a_retry_needs_more_time_than_a_first_try():
    from agents.harness.orchestrator import COMPOSE_MIN_S, RETRY_MIN_S, SPECIALIST_MIN_S

    assert RETRY_MIN_S > COMPOSE_MIN_S and SPECIALIST_MIN_S > COMPOSE_MIN_S


# ---------------------------------------------------------------------------
# contracts and phrases
# ---------------------------------------------------------------------------
def test_json_is_pulled_out_of_chatty_or_fenced_answers():
    assert contracts.extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert contracts.extract_json('Sure! {"a": {"b": 2}} hope that helps') == {"a": {"b": 2}}
    for bad in ("", "no json here", "[1, 2]", "{broken"):
        with pytest.raises(contracts.ContractError):
            contracts.extract_json(bad)


def test_the_coordinator_contract_normalises_and_rejects():
    out = contracts.parse(contracts.CoordinatorOut, '{"language":"klingon","intents":[{"code":"fee_waiver"}]}')
    assert out.language == "en-IN" and out.intents[0].code == "FEE_WAIVER"
    assert out.confirmation == "none" and out.topic_switch is False
    with pytest.raises(contracts.ContractError):
        contracts.parse(contracts.CoordinatorOut, '{"confirmation": "maybe"}')
    with pytest.raises(contracts.ContractError):
        contracts.parse(contracts.SpecialistOut, '{"status": "WINNING"}')
    assert contracts.parse(contracts.SpecialistOut, '{"status":"DONE"}').say == ""


def test_fixed_phrases_come_from_the_locale_packs_and_unknown_languages_fall_back():
    assert say("RECOVERED_DONE", "hi-IN", ref="123").count("123") == 1
    assert say("APOLOGY", "unknown-mode") == say("APOLOGY", "en-IN")


def test_cost_is_tokens_times_the_per_million_price():
    assert cost_usd_micros("gemini-3.5-flash-lite", 1_000_000, 0) == 150_000
    assert cost_usd_micros("gemini-3.5-flash-lite", 0, 1_000_000) == 1_250_000
    assert cost_usd_micros("some-new-model", 1000, 1000) == int(round(1000 * 0.30 + 1000 * 2.50))


# ---------------------------------------------------------------------------
# the model wrapper
# ---------------------------------------------------------------------------
def test_the_runner_returns_text_and_real_token_counts():
    engine = ScriptedEngine([Script("coordinator", [("final", {"ok": True})], tokens=(500, 40))])
    res = asyncio.run(run_model(engine, role="coordinator", agent_code="coordinator",
                                instruction='system {with: "braces"}', user_text="hello",
                                timeout_s=3, json_mode=True))
    assert res.text == '{"ok": true}' and (res.input_tokens, res.output_tokens) == (500, 40)
    assert 'system {with: "braces"}' in engine.requests[0]["system"]   # braces are not state keys
    assert engine.requests[0]["user"] == "hello" and engine.exhausted


def test_a_slow_model_times_out_and_a_failing_one_reports_transient():
    slow = ScriptedEngine([Script("compose", [("sleep", 1.0), ("final", "late")])])
    with pytest.raises(ModelFailed) as err:
        asyncio.run(run_model(slow, role="compose", agent_code="coordinator", instruction="x",
                              user_text="y", timeout_s=0.1))
    assert err.value.timeout and err.value.transient

    flaky = ScriptedEngine([Script("compose", [("raise", RuntimeError("503 UNAVAILABLE"))])])
    with pytest.raises(ModelFailed) as err:
        asyncio.run(run_model(flaky, role="compose", agent_code="coordinator", instruction="x",
                              user_text="y", timeout_s=2))
    assert err.value.transient and not err.value.timeout

    broken = ScriptedEngine([Script("compose", [("raise", ValueError("bad request"))])])
    with pytest.raises(ModelFailed) as err:
        asyncio.run(run_model(broken, role="compose", agent_code="coordinator", instruction="x",
                              user_text="y", timeout_s=2))
    assert not err.value.transient


def test_no_time_left_means_no_call():
    with pytest.raises(ModelFailed) as err:
        asyncio.run(run_model(ScriptedEngine(), role="compose", agent_code="c", instruction="x",
                              user_text="y", timeout_s=0))
    assert err.value.timeout


def test_the_scripted_engine_catches_calls_made_out_of_order():
    engine = ScriptedEngine([Script("specialist", [("final", "x")], agent="card_specialist")])
    with pytest.raises(AssertionError):
        asyncio.run(run_model(engine, role="coordinator", agent_code="coordinator", instruction="x",
                              user_text="y", timeout_s=2))
    with pytest.raises(AssertionError):
        asyncio.run(run_model(ScriptedEngine(), role="coordinator", agent_code="coordinator",
                              instruction="x", user_text="y", timeout_s=2))


# ---------------------------------------------------------------------------
# the turn lease: the database, not process memory, serialises turns
# ---------------------------------------------------------------------------
@pytest.fixture()
def call(session, account):
    seed_voice_platform(session)
    agent = session.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == "coordinator"))
    vs = VoiceSession(
        voice_session_id=new("voice_session"), agent_id=agent.voice_agent_id,
        customer_id=account["customer"].customer_id, account_id=account["account"].account_id,
        channel="CHAT", direction="INBOUND", started_at=datetime.now(timezone.utc),
        session_status="ACTIVE", state="LISTENING")
    session.add(vs)
    session.commit()
    return vs.voice_session_id


def _row(call) -> VoiceSession:
    with session_scope() as db:
        row = db.get(VoiceSession, call)
        db.expunge(row)
        return row


def test_only_one_worker_gets_the_turn(call):
    token, version = lease.acquire(call, 25)
    assert version == 0 and token.startswith("lease_")
    with pytest.raises(Conflict) as err:
        lease.acquire(call, 25)                     # a second worker, a second process
    assert err.value.code == "TURN_IN_PROGRESS" and err.value.status_code == 409
    lease.release(call, token)
    lease.acquire(call, 25)                         # free again


def test_a_crashed_workers_lease_expires_and_can_be_taken_over(call):
    long_ago = datetime.now(timezone.utc) - timedelta(minutes=5)
    lease.acquire(call, 25, now=long_ago)           # its lease ended four minutes ago
    token, _ = lease.acquire(call, 25)
    assert _row(call).turn_lease_owner == token


def test_a_committed_turn_bumps_the_version_and_releases_the_lease(call):
    token, version = lease.acquire(call, 25)
    assert lease.commit(call, token, version, {"state": "VERIFYING", "language": "hinglish"})
    row = _row(call)
    assert (row.version, row.state, row.language) == (1, "VERIFYING", "hinglish")
    assert row.turn_lease_owner is None and row.turn_lease_until is None


def test_a_stale_worker_cannot_overwrite_a_newer_turn(call):
    stale_token, stale_version = lease.acquire(call, 25, now=datetime.now(timezone.utc)
                                               - timedelta(minutes=5))
    fresh_token, fresh_version = lease.acquire(call, 25)       # took over the dead lease
    assert lease.commit(call, fresh_token, fresh_version, {"state": "LISTENING"})
    # the first worker wakes up and tries to write its (now outdated) state
    assert lease.commit(call, stale_token, stale_version, {"state": "CONFIRMING"}) is False
    assert _row(call).state == "LISTENING"


def test_a_worker_that_lost_its_lease_cannot_commit_even_at_the_same_version(call):
    old, version = lease.acquire(call, 25, now=datetime.now(timezone.utc) - timedelta(minutes=5))
    lease.acquire(call, 25)                                    # a new owner, same version
    assert lease.commit(call, old, version, {"state": "CONFIRMING"}) is False


# ---------------------------------------------------------------------------
# confirmations: conditional updates, so two workers cannot both win
# ---------------------------------------------------------------------------
def _confirmation(call, **kw) -> str:
    with session_scope() as db:
        row = ConfirmationService(db).request(
            session_id=call, agent_code="card_specialist", tool_name="log_service_request",
            canonical_args={"service_request_code": "CARD_BLOCK"}, args_hash="h",
            read_back="block card ending 4242", exec_args={"account_id": "acc", "reason": "lost"})
        return row.confirmation_id


def test_two_workers_cannot_both_confirm(call):
    cid = _confirmation(call)
    a, b = SessionLocal(), SessionLocal()
    try:
        row_b = b.get(ToolConfirmation, cid)                   # worker B read it as PENDING
        ConfirmationService(a).confirm(call, cid)
        a.commit()                                             # worker A won
        assert ConfirmationService(b)._cas(cid, "PENDING", status="CONFIRMED") is False
        assert row_b.confirmation_id == cid
    finally:
        a.close()
        b.close()
    with session_scope() as db:
        assert db.get(ToolConfirmation, cid).status == "CONFIRMED"


def test_a_second_confirm_of_the_same_row_is_refused(call):
    cid = _confirmation(call)
    with session_scope() as db:
        ConfirmationService(db).confirm(call, cid)
    with session_scope() as db:
        with pytest.raises(IllegalState) as err:
            ConfirmationService(db).confirm(call, cid)
    assert err.value.code == "CONFIRMATION_NOT_PENDING"


def test_consume_happens_once_and_clears_the_unmasked_call(call):
    cid = _confirmation(call)
    with session_scope() as db:
        ConfirmationService(db).confirm(call, cid)
        assert ConfirmationService(db).executable(cid).exec_args["reason"] == "lost"
    with session_scope() as db:
        assert ConfirmationService(db).consume(cid) is True
    with session_scope() as db:
        assert ConfirmationService(db).consume(cid) is False   # already consumed
        row = db.get(ToolConfirmation, cid)
        assert row.status == "CONSUMED" and row.exec_args is None
        assert ConfirmationService(db).executable(cid) is None


@pytest.mark.parametrize("how", ["cancel", "expire"])
def test_a_closed_confirmation_forgets_the_unmasked_call(call, how):
    cid = _confirmation(call)
    with session_scope() as db:
        svc = ConfirmationService(db)
        if how == "cancel":
            svc.cancel(call)
        else:
            db.get(ToolConfirmation, cid).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.flush()
            svc.expire_stale(call)
    with session_scope() as db:
        row = db.get(ToolConfirmation, cid)
        assert row.status in ("CANCELLED", "EXPIRED") and row.exec_args is None


def test_a_new_request_cancels_the_open_one_and_drops_its_call(call):
    first = _confirmation(call)
    second = _confirmation(call)
    with session_scope() as db:
        old = db.get(ToolConfirmation, first)
        assert old.status == "CANCELLED" and old.exec_args is None
        assert db.get(ToolConfirmation, second).exec_args


# ---------------------------------------------------------------------------
# reconciliation against the operation record
# ---------------------------------------------------------------------------
KEY = "voice:TOOL:abc"


def _attempt(call, status, *, key=KEY, age_s=0, tool="log_service_request", error=None) -> str:
    with session_scope() as db:
        row = AgentToolCall(
            tool_call_id=new("tool_call"), session_id=call, agent_code="card_specialist",
            tool_name=tool, status=status, idempotency_key=key, error_code=error,
            started_at=datetime.now(timezone.utc) - timedelta(seconds=age_s))
        db.add(row)
        return row.tool_call_id


def _uncertain(call, tool_call_id=None, key=KEY):
    return {"idempotency_key": key, "tool_call_id": tool_call_id, "session_id": call}


def _check(call, **kw):
    with session_scope() as db:
        return reconcile.check(db, _uncertain(call, **kw))


def test_a_completed_operation_wins_over_everything_else(call):
    _attempt(call, "IN_PROGRESS", age_s=9999)                  # a stale trace says "stuck"
    with session_scope() as db:
        db.add(Operation(operation_id=new("operation"), operation_type="TOOL_X",
                         idempotency_key=KEY, status="COMPLETED", result={"service_request_id": None}))
    found = _check(call)
    assert found.kind == reconcile.COMPLETED and found.operation_id


def test_a_recent_in_progress_write_is_still_processing(call):
    tool_call = _attempt(call, "IN_PROGRESS", age_s=2)
    assert _check(call, tool_call_id=tool_call).kind == reconcile.PROCESSING


def test_an_in_progress_write_past_its_limit_is_uncertain_not_retryable(call):
    _attempt(call, "IN_PROGRESS", age_s=3600)
    assert _check(call).kind == reconcile.UNCERTAIN


@pytest.mark.parametrize("status", ["ERROR", "DENIED", "TIMEOUT", "UNVERIFIED", "NOT_ALLOWED"])
def test_a_finished_failure_with_no_operation_is_safe_to_retry(call, status):
    _attempt(call, status, error="INTERNAL_ERROR")
    found = _check(call)
    assert found.kind == reconcile.FAILED_RETRY and found.detail == "INTERNAL_ERROR"


def test_a_missing_record_is_never_read_as_nothing_happened(call):
    assert _check(call).kind == reconcile.UNCERTAIN            # no trace at all
    assert _check(call, key=None).kind == reconcile.UNCERTAIN


def test_ok_without_a_completed_operation_is_uncertain(call):
    _attempt(call, "OK")
    assert _check(call).kind == reconcile.UNCERTAIN


def test_lookup_is_by_key_not_only_by_trace_id(call):
    _attempt(call, "ERROR", error="TRACE_UNAVAILABLE")
    assert _check(call, tool_call_id="tcl_that_no_longer_exists").kind == reconcile.FAILED_RETRY


# ---- structured output: valid JSON whatever the language ------------------------------------------
def test_the_real_model_is_asked_for_schema_constrained_output_even_with_tools():
    from agents.harness import contracts
    from agents.harness.llm import GeminiEngine, build_agent

    def a_tool(x: str) -> dict:
        """A tool."""
        return {}

    agent = build_agent(GeminiEngine(), role="specialist", agent_code="card_specialist",
                        instruction="x", tools=[a_tool], output_schema=contracts.SpecialistOut)
    assert agent.output_schema is contracts.SpecialistOut and agent.tools
    assert agent.generate_content_config.response_mime_type is None      # the schema carries it
    coordinator = build_agent(GeminiEngine(), role="coordinator", agent_code="coordinator",
                              instruction="x", json_mode=True, output_schema=contracts.CoordinatorOut)
    assert coordinator.output_schema is contracts.CoordinatorOut


def test_a_scripted_model_plays_its_text_as_given_and_json_mode_stays_mime_only():
    from agents.harness import contracts
    from agents.harness.llm import ScriptedEngine, build_agent

    scripted = build_agent(ScriptedEngine(), role="coordinator", agent_code="coordinator",
                           instruction="x", json_mode=True, output_schema=contracts.CoordinatorOut)
    assert scripted.output_schema is None
    assert scripted.generate_content_config.response_mime_type == "application/json"


@pytest.mark.parametrize("text", [
    '{"status": "DONE", "say": "ठीक है, हो गया",}',                          # trailing comma
    "{'status': 'DONE', 'say': 'ठीक है', 'entities': {'ok': True}}",          # single quotes
    '{"status": "DONE", "say": "कार्ड \\u 4242 का"}',                         # a stray \\u
    'Here you go:\n```json\n{"status": "DONE", "say": "ठीक है"}\n```\nDone.',   # fence and chatter
])
def test_the_few_json_slips_that_can_be_fixed_without_guessing_are_fixed(text):
    out = contracts.parse(contracts.SpecialistOut, text)
    assert out.status == "DONE" and out.say


@pytest.mark.parametrize("text", ['{"status": "DONE", "say": "he said "no" "}', "no json at all",
                                  '{"status": "WINNING", "say": "x"}', "[1, 2]"])
def test_anything_else_stays_an_error_rather_than_being_guessed(text):
    with pytest.raises(contracts.ContractError):
        contracts.parse(contracts.SpecialistOut, text)


def test_a_short_no_is_recognised_in_three_languages_and_a_long_sentence_is_not():
    from agents.harness.lexicon import looks_affirmative, looks_negative

    for no in ("no", "No thanks", "nope", "not now", "nahi", "Nahi, rehne do", "नहीं", "नहीं, रहने दीजिए"):
        assert looks_negative(no), no
    for other in ("yes please", "haan kar do", "what does it cost", "nothing", "know", "I know that",
                  "no wait, first tell me what that would involve for me please"):
        assert not looks_negative(other), other
    assert looks_negative("no") and not looks_affirmative("no")


@pytest.mark.parametrize("text", [
    "Switch off online payments", "please turn UPI on", "enable international usage",
    "Please switch card machine payments back on", "keep it off for now",
    "online payments band kar do", "UPI on kar do", "Card machine payments dobara on kar do",
    "ऑनलाइन पेमेंट बंद कर दीजिए", "मेरे कार्ड पर यूपीआई चालू कर दीजिए", "ऑन कर दीजिए"])
def test_an_on_or_off_the_caller_said_is_recognised(text):
    from agents.harness.lexicon import mentions_on_off

    assert mentions_on_off(text), text


@pytest.mark.parametrize("text", [
    "Set my online limit to 25,000 per transaction and 50,000 a day",
    "my limit on online payments is too low", "I want to change my limit",
    "मेरी ऑनलाइन लिमिट 25,000 प्रति ट्रांजैक्शन कर दीजिए",
    "Meri online limit 25,000 per transaction aur 50,000 roz ki kar do", ""])
def test_a_request_about_limits_is_not_an_on_or_off(text):
    from agents.harness.lexicon import mentions_on_off

    assert not mentions_on_off(text), text


@pytest.mark.parametrize("mode,word", [("en-IN", "turned back on"), ("hi-IN", "फिर से चालू"),
                                       ("hinglish", "dobara on")])
def test_an_unblock_is_reported_as_an_unblock_not_a_block(mode, word):
    from agents.harness.orchestrator import _outcome_sentence
    from agents.harness.readback import variant_suffix

    assert variant_suffix("TEMP_CARD_BLOCK_UNBLOCK", {"action": "UNBLOCK"}) == "UNBLOCK"
    assert variant_suffix("TEMP_CARD_BLOCK_UNBLOCK", {"action": "BLOCK"}) == "BLOCK"
    assert variant_suffix("CARD_BLOCK", {}) == ""
    facts = {"code": "TEMP_CARD_BLOCK_UNBLOCK", "variant": "UNBLOCK", "number": "10000000000001",
             "status": "RESOLVED"}
    assert word in _outcome_sentence(facts, mode)
    assert word not in _outcome_sentence({**facts, "variant": "BLOCK"}, mode)
