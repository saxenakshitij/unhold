"""The harness under failure: evidence, deadlines, lost writes, concurrency, records, hand-offs."""
from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

import agents.harness.orchestrator as orch
from agents.gateway import DEFAULT_GATEWAY
from agents.harness import lease
from agents.harness.llm import Script, ScriptedEngine
from agents.harness import locale
from agents.harness.phrases import say
from agents.tools import REGISTRY
from agents.tools.registry import idempotency_key_for
from cms.core import config
from cms.core.db import session_scope
from cms.core.errors import Conflict
from cms.models import ServiceRequest, VoiceSession
from cms.models_agent import AgentToolCall, CustomerMemory, ToolConfirmation
from cms.seed import seed_voice_platform
from cms.services.agent_registry import active_versions
from cms.services.confirmations import ConfirmationService
from cms.tests.harness_support import (DOB, MOBILE_LAST4, World, block_card_script, comp,
                                       confirmations, coord, done, run, session_row, spans,
                                       spec, tool, tool_calls, turns, verify_details)


@pytest.fixture()
def world(session, account):
    account["customer"].customer_dob = date(1990, 4, 12)
    seed_voice_platform(session)
    session.commit()
    return World(acc=account["account"].account_id, customer=account["customer"].customer_id,
                 card_id=account["card"].card_id)


def timing(monkeypatch, **overrides) -> None:
    monkeypatch.setattr(orch, "settings", replace(config.settings, **overrides))


def count_sr(code: str) -> int:
    with session_scope() as db:
        return db.scalar(select(func.count()).select_from(ServiceRequest)
                         .where(ServiceRequest.catalogue_code == code))


def start_block(world, engine) -> None:
    engine.add(coord(intents=["CARD_BLOCK"], verification=verify_details()), block_card_script(world))
    assert run(world, engine, "block my card, it ends 4242").state == "CONFIRMING"


def set_task(sid: str, **fields) -> None:
    with session_scope() as db:
        vs = db.get(VoiceSession, sid)
        wrapper = dict(vs.active_task or {})
        wrapper.update({"failures": 0, **fields})
        vs.active_task = wrapper


def exec_key(world, cid: str) -> str:
    with session_scope() as db:
        row = db.get(ToolConfirmation, cid)
        return idempotency_key_for(row.tool_name, account_id=world.acc, session_id=world.sid,
                                   intent_id=cid, call_args=dict(row.exec_args))


# ---------------------------------------------------------------------------
# a model's claim is never believed over the database
# ---------------------------------------------------------------------------
def test_a_claimed_done_with_no_completed_operation_becomes_failed(world):
    engine = ScriptedEngine([
        coord(intents=["CARD_BLOCK"], verification=verify_details()),
        spec("card_specialist", done("DONE", "Your card is blocked!"))])
    res = run(world, engine, "block it, the card ends 4242")
    assert res.reply == say("FAILED", "en-IN") and "Your card is blocked" not in res.reply
    assert any("no completed operation" in w for w in res.warnings)
    assert count_sr("CARD_BLOCK") == 0
    assert "CARD_BLOCK: failed" in session_row(world.sid).context_summary


def test_a_claimed_confirmation_that_does_not_exist_is_refused(world):
    engine = ScriptedEngine([
        coord(intents=["CARD_BLOCK"], verification=verify_details()),
        spec("card_specialist", done("NEEDS_CONFIRMATION", "Shall I block it?"))])
    res = run(world, engine, "block it, the card ends 4242")
    assert res.reply == say("FAILED", "en-IN") and res.confirmation is None
    assert any("confirmation that does not exist" in w for w in res.warnings)
    assert confirmations(world.sid) == []


def test_details_volunteered_before_any_request_still_verify_the_caller(world):
    engine = ScriptedEngine([coord(intents=[], verification=verify_details())])
    res = run(world, engine, f"hi, my date of birth is {DOB} and my mobile ends {MOBILE_LAST4}")
    assert res.reply == say("VERIFIED", "en-IN") + " " + say("HOW_CAN_I_HELP", "en-IN")
    assert session_row(world.sid).verified_at is not None and res.state == "LISTENING"
    assert [t.text for t in turns(world.sid) if t.speaker == "CUSTOMER"] == [
        "[caller gave verification details]"]


def test_a_queued_summary_is_kept_masked_unless_verification_details_came_with_it(world):
    engine = ScriptedEngine([
        coord(intents=[("OUTSTANDING_BALANCE", "call me on 9876543210")], verification=verify_details()),
        spec("query_specialist", done("DONE", "ok"))])
    run(world, engine, "details and request together")
    with session_scope() as db:
        sess = db.get(VoiceSession, world.sid)
        assert sess.context_summary and "9876543210" not in sess.context_summary


def test_a_read_task_may_finish_without_a_write(world):
    engine = ScriptedEngine([
        coord(intents=["OUTSTANDING_BALANCE"], verification=verify_details()),
        spec("query_specialist", done("DONE", "You owe nothing."))])
    res = run(world, engine, "balance")
    assert res.reply.endswith("You owe nothing.") and not res.warnings


def test_a_write_that_reports_ok_without_a_completed_operation_is_not_believed(world, monkeypatch):
    engine = ScriptedEngine()
    start_block(world, engine)
    fake = SimpleNamespace(wrapped=lambda **kw: {
        "ok": True, "service_request_id": "sr_ghost", "operation_id": "op_that_does_not_exist"})
    monkeypatch.setitem(REGISTRY, "log_service_request", fake)
    engine.add(coord(confirmation="yes"))
    res = run(world, engine, "yes")
    assert res.reply == say("FAILED", "en-IN")
    assert any("without a completed operation" in w for w in res.warnings)


def test_a_refused_confirmed_write_is_explained_and_not_retried(world, monkeypatch):
    engine = ScriptedEngine()
    start_block(world, engine)
    fake = SimpleNamespace(wrapped=lambda **kw: {
        "ok": False, "error": "POLICY_DENIED", "message": "not allowed while overdue"})
    monkeypatch.setitem(REGISTRY, "log_service_request", fake)
    engine.add(coord(confirmation="yes"))
    res = run(world, engine, "yes")
    assert res.reply == say("REFUSED", "en-IN", reason="not allowed while overdue")
    assert confirmations(world.sid)[0].status == "CANCELLED"    # no pointless retry later
    assert confirmations(world.sid)[0].exec_args is None


# ---------------------------------------------------------------------------
# compose: when the coordinator speaks, and the fixed fallbacks
# ---------------------------------------------------------------------------
def test_a_finished_task_with_more_queued_is_composed_and_names_what_is_next(world):
    engine = ScriptedEngine([
        coord(intents=[], verification=verify_details()),            # verified first, no request yet
        coord(intents=["OUTSTANDING_BALANCE", ("TICKET_STATUS", "my complaint")]),
        spec("query_specialist", done("DONE", "You owe nothing.")),
        comp("You owe nothing. Next, your complaint status.")])
    run(world, engine, "hello, here are my details")
    res = run(world, engine, "balance and my ticket")
    assert res.reply.endswith("Next, your complaint status.")
    compose_user = engine.requests[-1]["user"]                   # the compose call is the last one
    assert "TICKET_STATUS" in compose_user and "my complaint" in compose_user
    assert [i["code"] for i in session_row(world.sid).pending_intents] == ["TICKET_STATUS"]


def test_a_failed_compose_falls_back_to_the_specialists_own_words(world):
    engine = ScriptedEngine([
        coord(intents=["OUTSTANDING_BALANCE", "TICKET_STATUS"], verification=verify_details()),
        spec("query_specialist", done("DONE", "You owe nothing.")),
        Script("compose", [("raise", ValueError("bad request"))], agent="coordinator")])
    res = run(world, engine, "balance and ticket")
    assert res.reply.endswith("You owe nothing.")


def test_questions_and_read_backs_pass_straight_through_with_no_compose(world):
    engine = ScriptedEngine([
        coord(intents=["FEE_WAIVER"], verification=verify_details()),
        spec("waiver_specialist", done("NEED_INFO", "Which fee do you mean?"))])
    res = run(world, engine, "waive a fee")
    assert res.reply.endswith("Which fee do you mean?")
    assert [c[0] for c in engine.calls] == ["coordinator", "specialist"]       # no compose call


def test_a_confirmed_change_is_reported_in_fixed_words_even_with_no_time_for_a_model(world, monkeypatch):
    engine = ScriptedEngine()
    start_block(world, engine)
    monkeypatch.setattr(orch, "COMPOSE_MIN_S", 99.0)
    engine.add(coord(confirmation="yes"))                      # no compose script: none is ever needed
    res = run(world, engine, "yes")
    assert res.reply.startswith("Done. Card block. Your request number is")
    assert count_sr("CARD_BLOCK") == 1 and [c[0] for c in engine.calls].count("compose") == 0


# ---------------------------------------------------------------------------
# model failures and the shared deadline
# ---------------------------------------------------------------------------
def test_a_transient_coordinator_error_is_retried_once(world):
    engine = ScriptedEngine([
        Script("coordinator", [("raise", RuntimeError("503 UNAVAILABLE"))], agent="coordinator"),
        coord(intents=["GREETING"], reply="Hello again!")])
    res = run(world, engine, "hello")
    assert res.reply == "Hello again!" and engine.exhausted


def test_an_unusable_coordinator_answer_is_asked_for_again_once(world):
    engine = ScriptedEngine([
        Script("coordinator", [("final", "I think they want a balance")], agent="coordinator"),
        coord(intents=["GREETING"], reply="Hi!")])
    res = run(world, engine, "hello")
    assert res.reply == "Hi!"
    assert "Your last answer was not valid" in engine.requests[1]["system"]


def test_a_permanent_model_error_is_not_retried(world):
    engine = ScriptedEngine([Script("coordinator", [("raise", ValueError("bad request"))],
                                    agent="coordinator")])
    res = run(world, engine, "hello")
    assert res.reply == say("APOLOGY", "en-IN") and engine.exhausted


def test_two_failures_in_a_row_hand_the_call_to_a_human(world):
    def bad():
        return Script("coordinator", [("raise", ValueError("bad request"))], agent="coordinator")

    first = run(world, ScriptedEngine([bad()]), "hello")
    assert first.reply == say("APOLOGY", "en-IN") and first.state != "ESCALATED"
    assert session_row(world.sid).active_task["failures"] == 1
    second = run(world, ScriptedEngine([bad()]), "hello?")
    assert second.state == "ESCALATED" and second.reply == say("HANDOFF", "en-IN")
    assert session_row(world.sid).escalated


def test_a_success_resets_the_failure_count(world):
    run(world, ScriptedEngine([Script("coordinator", [("raise", ValueError("bad"))],
                                      agent="coordinator")]), "hello")
    run(world, ScriptedEngine([coord(intents=["GREETING"], reply="Hi")]), "hello")
    assert session_row(world.sid).active_task["failures"] == 0


def test_a_slow_model_is_cut_off_by_the_turn_deadline_not_its_own_limit(world, monkeypatch):
    timing(monkeypatch, harness_turn_deadline_s=3.0, harness_reserve_s=0.5,
           harness_coordinator_timeout_s=30.0)
    engine = ScriptedEngine([Script("coordinator", [("sleep", 30), ("final", {})], agent="coordinator")])
    started = time.monotonic()
    res = run(world, engine, "hello")
    assert time.monotonic() - started < 4.5                     # not 30 s, and not retried
    assert res.reply == say("APOLOGY", "en-IN") and res.latency_ms < 3500
    assert len(engine.calls) == 1                               # no time for a retry


def test_a_retry_is_skipped_when_too_little_time_remains(world, monkeypatch):
    timing(monkeypatch, harness_turn_deadline_s=3.5, harness_reserve_s=0.5,
           harness_coordinator_timeout_s=2.0)
    engine = ScriptedEngine([
        Script("coordinator", [("sleep", 30), ("final", {})], agent="coordinator"),
        coord(intents=["GREETING"], reply="never reached")])
    res = run(world, engine, "hello")
    assert res.reply == say("APOLOGY", "en-IN")                 # 2 s used, 1 s left < the 2.5 s a retry needs
    assert len(engine.calls) == 1


def test_no_specialist_starts_when_too_little_time_is_left(world, monkeypatch):
    monkeypatch.setattr(orch, "SPECIALIST_MIN_S", 99.0)
    engine = ScriptedEngine([coord(intents=["FEE_WAIVER"], verification=verify_details())])
    res = run(world, engine, "waive a fee")
    assert res.reply == say("STILL_WORKING", "en-IN") and res.state == "SPECIALIST_ACTIVE"
    assert [c[0] for c in engine.calls] == ["coordinator"]
    assert session_row(world.sid).active_task["task"]["code"] == "FEE_WAIVER"   # the task survives


def test_a_specialist_that_returns_garbage_is_retried_only_because_nothing_was_written(world):
    engine = ScriptedEngine([
        coord(intents=["OUTSTANDING_BALANCE"], verification=verify_details()),
        spec("query_specialist", done("DONE") and ("final", "Sure, you owe nothing")),
        spec("query_specialist", done("DONE", "You owe nothing."))])
    res = run(world, engine, "balance")
    assert res.reply.endswith("You owe nothing.") and engine.exhausted


# ---------------------------------------------------------------------------
# a write that outlives the turn: reconciled against the operation record
# ---------------------------------------------------------------------------
def slow_write(monkeypatch, seconds: float):
    real = DEFAULT_GATEWAY.create_voice_request

    def slow(**kw):
        time.sleep(seconds)
        return real(**kw)

    monkeypatch.setattr(DEFAULT_GATEWAY, "create_voice_request", slow)


def test_a_write_that_outlives_the_deadline_is_reconciled_next_turn_and_never_repeated(world, monkeypatch):
    engine = ScriptedEngine()
    start_block(world, engine)
    cid = confirmations(world.sid)[0].confirmation_id
    expected_key = exec_key(world, cid)                  # while the exact call is still stored
    timing(monkeypatch, harness_specialist_timeout_s=0.3)
    slow_write(monkeypatch, 1.0)
    engine.add(coord(confirmation="yes"))
    res = run(world, engine, "yes")
    assert res.reply == say("STILL_PROCESSING", "en-IN") and res.state == "LISTENING"
    uncertain = session_row(world.sid).active_task["uncertain"]
    assert uncertain["idempotency_key"] == expected_key and uncertain["intent_id"] == cid
    # (the IN_PROGRESS row is committed before the write runs: see the tool-layer test; on
    # SQLite the turn's own commit waits for the slow write, so it is already finished here)

    time.sleep(1.5)                                             # the thread finishes and commits
    assert count_sr("CARD_BLOCK") == 1
    later = run(world, ScriptedEngine(), "hello? did it work?")  # no model call is scripted
    with session_scope() as db:
        number = db.scalar(select(ServiceRequest.request_number)
                           .where(ServiceRequest.catalogue_code == "CARD_BLOCK"))
    assert later.reply == say("RECOVERED_DONE", "en-IN", ref=locale.reference(number))
    assert session_row(world.sid).active_task["uncertain"] is None
    assert count_sr("CARD_BLOCK") == 1                          # reported, never repeated


def test_a_write_still_inside_its_time_limit_is_still_processing(world):
    engine = ScriptedEngine()
    start_block(world, engine)
    cid = confirmations(world.sid)[0].confirmation_id
    key = exec_key(world, cid)
    with session_scope() as db:
        db.add(AgentToolCall(tool_call_id="tcl_inflight", session_id=world.sid,
                             agent_code="card_specialist", tool_name="log_service_request",
                             status="IN_PROGRESS", idempotency_key=key, intent_id=cid,
                             started_at=datetime.now(timezone.utc) - timedelta(seconds=3)))
    set_task(world.sid, task={"code": "CARD_BLOCK", "agent": "card_specialist", "status": "NEEDS_CONFIRMATION",
                              "started_seq": 1, "turns": 1},
             uncertain={"idempotency_key": key, "tool_call_id": "tcl_inflight", "session_id": world.sid,
                        "intent_id": cid, "confirmation_id": cid})
    res = run(world, ScriptedEngine(), "hello?")
    assert res.reply == say("STILL_PROCESSING", "en-IN")
    assert session_row(world.sid).active_task["uncertain"] is not None       # checked again next turn
    assert count_sr("CARD_BLOCK") == 0


def test_a_write_stuck_past_its_limit_is_handed_to_a_human_not_retried(world):
    engine = ScriptedEngine()
    start_block(world, engine)
    cid = confirmations(world.sid)[0].confirmation_id
    key = exec_key(world, cid)
    with session_scope() as db:
        db.add(AgentToolCall(tool_call_id="tcl_stuck", session_id=world.sid,
                             agent_code="card_specialist", tool_name="log_service_request",
                             status="IN_PROGRESS", idempotency_key=key, intent_id=cid,
                             started_at=datetime.now(timezone.utc) - timedelta(hours=2)))
    set_task(world.sid, task={"code": "CARD_BLOCK", "agent": "card_specialist", "status": "NEEDS_CONFIRMATION",
                              "started_seq": 1, "turns": 1},
             uncertain={"idempotency_key": key, "tool_call_id": "tcl_stuck", "session_id": world.sid,
                        "intent_id": cid, "confirmation_id": cid})
    res = run(world, ScriptedEngine(), "well?")
    assert res.state == "ESCALATED" and res.reply == say("UNCERTAIN_HANDOFF", "en-IN")
    assert any(key in w for w in res.warnings) and count_sr("CARD_BLOCK") == 0


def test_a_failed_attempt_is_retried_under_the_same_key_and_runs_once(world):
    engine = ScriptedEngine()
    start_block(world, engine)
    cid = confirmations(world.sid)[0].confirmation_id
    key = exec_key(world, cid)
    with session_scope() as db:                                  # the caller said yes; the write errored out
        ConfirmationService(db).confirm(world.sid, cid)
        db.add(AgentToolCall(tool_call_id="tcl_failed", session_id=world.sid,
                             agent_code="card_specialist", tool_name="log_service_request",
                             status="ERROR", error_code="INTERNAL_ERROR", idempotency_key=key,
                             intent_id=cid, started_at=datetime.now(timezone.utc)))
    set_task(world.sid, task={"code": "CARD_BLOCK", "agent": "card_specialist", "status": "NEEDS_CONFIRMATION",
                              "started_seq": 1, "turns": 1},
             uncertain={"idempotency_key": key, "tool_call_id": "tcl_failed", "session_id": world.sid,
                        "intent_id": cid, "confirmation_id": cid})
    told = run(world, ScriptedEngine(), "hello?")
    assert told.reply == say("RECOVERED_FAILED", "en-IN") and told.state == "CONFIRMING"
    assert count_sr("CARD_BLOCK") == 0

    engine2 = ScriptedEngine([coord(confirmation="yes")])
    res = run(world, engine2, "yes, try again")
    assert res.reply.startswith("Done. Card block.") and count_sr("CARD_BLOCK") == 1
    ok = [c for c in tool_calls(world.sid, "log_service_request") if c.status == "OK"][0]
    assert ok.idempotency_key == key and ok.intent_id == cid     # the very same key


# ---------------------------------------------------------------------------
# concurrency: the database decides, not process memory
# ---------------------------------------------------------------------------
def test_a_turn_while_another_holds_the_lease_is_refused_and_changes_nothing(world):
    run(world, ScriptedEngine([coord(intents=["GREETING"], reply="Hi")]), "hello")
    token, _ = lease.acquire(world.sid, 30)                      # another worker is mid-turn
    before = len(turns(world.sid))
    with pytest.raises(Conflict) as err:
        run(world, ScriptedEngine(), "and now me")
    assert err.value.code == "TURN_IN_PROGRESS" and err.value.status_code == 409
    assert len(turns(world.sid)) == before                       # not even the utterance was stored
    lease.release(world.sid, token)
    run(world, ScriptedEngine([coord(intents=["GREETING"], reply="Hi")]), "now me")


def test_two_simultaneous_turns_one_wins_and_the_other_gets_a_409(world):
    run(world, ScriptedEngine([coord(intents=["GREETING"], reply="Hi")]), "hello")
    engine = ScriptedEngine([Script("coordinator", [("sleep", 0.4), ("final", {
        "language": "en-IN", "intents": [], "reply": "winner"})], agent="coordinator")])

    async def both():
        return await asyncio.gather(
            orch.run_turn(world.acc, "one", session_id=world.sid, engine=engine),
            orch.run_turn(world.acc, "two", session_id=world.sid, engine=engine),
            return_exceptions=True)

    results = asyncio.run(both())
    wins = [r for r in results if isinstance(r, orch.TurnResult)]
    losses = [r for r in results if isinstance(r, Conflict)]
    assert len(wins) == 1 and len(losses) == 1 and losses[0].code == "TURN_IN_PROGRESS"
    assert session_row(world.sid).version == 2                   # exactly two committed turns


def test_a_worker_that_lost_its_lease_cannot_overwrite_the_turn_that_replaced_it(world, monkeypatch):
    run(world, ScriptedEngine([coord(intents=["GREETING"], reply="Hi")]), "hello")
    real = lease.acquire
    monkeypatch.setattr(orch.lease, "acquire", lambda sid, ttl: real(sid, 0.3))   # a 0.3 s lease
    slow = ScriptedEngine([Script("coordinator", [("sleep", 0.9), ("final", {
        "language": "en-IN", "intents": [], "reply": "slow worker"})], agent="coordinator")])
    quick = ScriptedEngine([coord(intents=["GREETING"], reply="quick worker")])

    async def race():
        first = asyncio.create_task(orch.run_turn(world.acc, "slow", session_id=world.sid, engine=slow))
        await asyncio.sleep(0.5)                                  # the first lease has expired
        second = await orch.run_turn(world.acc, "quick", session_id=world.sid, engine=quick)
        try:
            await first
        except Conflict as exc:
            return second, exc
        return second, None

    second, stale = asyncio.run(race())
    assert second.reply == "quick worker"
    assert stale is not None and stale.code == "TURN_SUPERSEDED"
    assert [t.text for t in turns(world.sid) if t.speaker == "AGENT"][-1] == "quick worker"
    assert session_row(world.sid).version == 2


# ---------------------------------------------------------------------------
# what each turn records
# ---------------------------------------------------------------------------
def test_every_turn_records_the_exact_releases_prompt_state_and_cost(world):
    engine = ScriptedEngine([
        coord(intents=["FEE_WAIVER"], verification=verify_details(), tokens=(900, 80)),
        spec("waiver_specialist", done("NEED_INFO", "Which fee?"), tokens=(2500, 90))])
    res = run(world, engine, "waive a fee")
    agent_turn = [t for t in turns(world.sid) if t.speaker == "AGENT"][-1]
    with session_scope() as db:
        versions = {v.voice_agent_id: v.agent_version_id for v in active_versions(db)}
        from cms.models import VoiceAgent
        by_code = {a.agent_code: versions[a.voice_agent_id] for a in db.scalars(select(VoiceAgent))
                   if a.voice_agent_id in versions}
    assert agent_turn.coordinator_version_id == by_code["coordinator"]
    assert agent_turn.specialist_version_id == by_code["waiver_specialist"]
    assert agent_turn.prompt_hash and agent_turn.prompt_hash == res.prompt_hash
    assert (agent_turn.route, agent_turn.language) == ("specialist:waiver_specialist", "en-IN")
    assert agent_turn.state_before == "GREETING" and agent_turn.state_after == "SPECIALIST_ACTIVE"
    assert agent_turn.latency_ms is not None

    by_type = {}
    for s in spans(world.sid):
        by_type.setdefault(s.span_type, []).append(s)
    assert set(by_type) == {"TURN", "COORDINATOR", "SPECIALIST"}
    specialist = by_type["SPECIALIST"][0]
    assert (specialist.input_tokens, specialist.output_tokens) == (2500, 90)
    assert specialist.policy_ids and specialist.prompt_hash == agent_turn.prompt_hash
    assert specialist.agent_version_id == by_code["waiver_specialist"]
    assert by_type["TURN"][0].span_metadata["trail"][-1] == "SPECIALIST_ACTIVE"
    row = session_row(world.sid)
    assert (row.input_tokens, row.output_tokens) == (3400, 170)
    assert row.cost_usd_micros == sum(s.cost_usd_micros for s in spans(world.sid)) == res.cost_usd_micros


def test_the_customer_turn_and_its_tool_calls_share_a_turn_id(world):
    engine = ScriptedEngine()
    start_block(world, engine)
    customer = [t for t in turns(world.sid) if t.speaker == "CUSTOMER"][-1]
    assert {c.turn_id for c in tool_calls(world.sid) if c.tool_name != "verify_caller"} == {customer.turn_id}


# ---------------------------------------------------------------------------
# hand-offs and limits
# ---------------------------------------------------------------------------
def test_a_specialist_that_hands_off_escalates_through_the_checkpoint(world):
    engine = ScriptedEngine([
        coord(intents=["BUREAU_DISPUTE"], verification=verify_details()),
        spec("complaint_specialist", done("HANDOFF", "This needs a colleague."))])
    res = run(world, engine, "the bureau is wrong")
    assert res.state == "ESCALATED" and res.reply == say("HANDOFF", "en-IN")
    handoff = tool_calls(world.sid, "handoff_to_human")
    assert handoff and handoff[0].status == "OK" and handoff[0].agent_code == "coordinator"
    assert session_row(world.sid).escalated and session_row(world.sid).session_status == "ESCALATED"


def test_asking_for_a_human_needs_no_verification(world):
    res = run(world, ScriptedEngine([coord(intents=["HUMAN"])]), "get me a person")
    assert res.state == "ESCALATED" and tool_calls(world.sid, "verify_caller") == []


def test_too_many_turns_on_one_task_hand_the_call_over(world):
    engine = ScriptedEngine([coord(intents=["FEE_WAIVER"], verification=verify_details()),
                             spec("waiver_specialist", done("NEED_INFO", "Which fee?"))])
    run(world, engine, "waive a fee")
    with session_scope() as db:
        vs = db.get(VoiceSession, world.sid)
        wrapper = dict(vs.active_task)
        wrapper["task"] = {**wrapper["task"], "turns": orch.MAX_TASK_TURNS}
        vs.active_task = wrapper
    res = run(world, ScriptedEngine([coord(intents=[])]), "still not sure")
    assert res.state == "ESCALATED"


def test_an_open_request_waiting_on_a_team_becomes_a_remembered_topic(world):
    engine = ScriptedEngine([
        coord(intents=["CHANNEL_LIMIT_SET"], verification=verify_details()),
        spec("card_specialist",
             tool("log_service_request", {"account_id": world.acc, "service_request_code":
                                          "CHANNEL_LIMIT_SET", "reason": "raise online limit",
                                          "parameters_json": '{"channel": "ONLINE", "per_transaction_paise": 2500000, "daily_paise": 5000000}'}),
             done("NEEDS_CONFIRMATION", "Set the online limit?")),
        coord(confirmation="yes"),
        coord(intents=["CLOSING"], reply="Goodbye!")])
    replies = [run(world, engine, text) for text in ("set my online limit to 25000 and 50000", "yes", "that's all")]
    res = replies[-1]
    assert "Channel limit" in replies[1].reply and "approval" in replies[1].reply
    assert res.state == "COMPLETED"
    with session_scope() as db:
        topics = list(db.scalars(select(CustomerMemory).where(
            CustomerMemory.customer_id == world.customer, CustomerMemory.memory_key == "OPEN_TOPIC")))
        assert len(topics) == 1 and topics[0].value["code"] == "CHANNEL_LIMIT_SET"
        assert topics[0].value["request_number"] and topics[0].origin == "CMS"
