"""The tool checkpoint: allow-list, scope, verification, confirmation, exactly-once,
timeouts, tracing, and the shared request path."""
from __future__ import annotations

import inspect
import json
import logging
import time
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

import agents.tools as t
from agents.gateway import DEFAULT_GATEWAY
from agents.tool_contracts import BY_NAME, TOOL_CONTRACTS
from agents.tools import registry
from agents.tools.context import HARNESS, ToolContext, harness_context, use_context
from cms.core.db import session_scope
from cms.core.ids import new
from cms.domain.catalogue import BY_CODE
from cms.models import (Card, ChannelLimit, Operation, ServiceRequest, VoiceAction, VoiceAgent,
                        VoiceSession)
from cms.models_agent import AgentToolCall, ToolConfirmation
from cms.seed import seed_voice_platform
from cms.services.agent_idempotency import FREE_TEXT_KEYS, build_key
from cms.services.confirmations import ConfirmationService
from cms.services.conversation_store import ConversationStore
from cms.services.fees import FeeService
from cms.services.ledger import fingerprint
from cms.services.service_requests import ServiceRequestService
from cms.services.teams import TeamService
from cms.services.voice_requests import POLICY_REQUIRED_CODES, policy_rule

DOB = "1990-04-12"
TOGGLE = '{"channel": "ONLINE", "enabled": false}'


@pytest.fixture()
def call(session, account):
    account["customer"].customer_dob = date(1990, 4, 12)
    seed_voice_platform(session)
    agent = session.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == "coordinator"))
    vs = VoiceSession(
        voice_session_id=new("voice_session"), agent_id=agent.voice_agent_id,
        customer_id=account["customer"].customer_id, account_id=account["account"].account_id,
        channel="VOICE", direction="INBOUND", started_at=datetime.now(timezone.utc),
        session_status="ACTIVE")
    session.add(vs)
    session.flush()
    turn = ConversationStore(session).append_turn(vs.voice_session_id, "CUSTOMER", "hello")
    session.commit()
    return SimpleNamespace(vs=vs.voice_session_id, acc=account["account"].account_id,
                           turn=turn.turn_id, card=account["card"].card_id)


def as_agent(agent: str, call, turn: str | None = None):
    return use_context(harness_context(session_id=call.vs, account_id=call.acc,
                                       agent_code=agent, turn_id=turn or call.turn))


def new_turn(call) -> str:
    with session_scope() as db:
        return ConversationStore(db).append_turn(call.vs, "CUSTOMER", "and another").turn_id


def verify(call) -> None:
    with as_agent("coordinator", call):
        assert t.verify_caller(DOB, mobile_last4="9999")["verified"] is True


def traces(call, tool: str | None = None) -> list[AgentToolCall]:
    with session_scope() as db:
        stmt = select(AgentToolCall).where(AgentToolCall.session_id == call.vs)
        if tool:
            stmt = stmt.where(AgentToolCall.tool_name == tool)
        rows = list(db.scalars(stmt.order_by(AgentToolCall.started_at)))
        db.expunge_all()
        return rows


def confirmations_of(call) -> list[ToolConfirmation]:
    with session_scope() as db:
        rows = list(db.scalars(select(ToolConfirmation).where(ToolConfirmation.session_id == call.vs)))
        db.expunge_all()
        return rows


def confirm(call, confirmation_id: str) -> None:
    with session_scope() as db:
        ConfirmationService(db).confirm(call.vs, confirmation_id)


def _channel(db, call, channel: str = "ONLINE") -> ChannelLimit:
    return db.scalar(select(ChannelLimit).where(ChannelLimit.account_id == call.acc,
                                                ChannelLimit.channel == channel))


def count(model, *where) -> int:
    with session_scope() as db:
        return db.scalar(select(func.count()).select_from(model).where(*where))


# ---------------------------------------------------------------------------
# contracts and registry stay in step
# ---------------------------------------------------------------------------
def test_every_contract_has_an_implementation_with_a_matching_signature():
    assert set(registry.REGISTRY) == {c.name for c in TOOL_CONTRACTS if c.status == "ACTIVE"}
    for name, reg in registry.REGISTRY.items():
        schema = BY_NAME[name].input_schema
        params = inspect.signature(reg.impl).parameters
        assert set(params) == set(schema["properties"]), name
        required = {p for p, v in params.items() if v.default is inspect.Parameter.empty}
        assert required == set(schema["required"]), name
        # ADK reads the wrapped function's signature and docstring
        assert inspect.signature(reg.wrapped) == inspect.signature(reg.impl)
        assert reg.wrapped.__doc__ == reg.impl.__doc__


def test_tools_for_returns_exactly_the_allow_list(call):
    names = {f.__name__ for f in t.tools_for("waiver_specialist")}
    assert names == {"list_waivable_transactions", "check_permissible_policy",
                     "log_service_request"}


# ---------------------------------------------------------------------------
# gates
# ---------------------------------------------------------------------------
def test_a_tool_outside_the_allow_list_is_refused_and_traced(call):
    verify(call)
    with as_agent("waiver_specialist", call):
        res = t.list_cards(call.acc)
    assert res["error"] == "NOT_ALLOWED"
    assert traces(call, "list_cards")[-1].status == "NOT_ALLOWED"


def test_another_account_is_refused(call):
    verify(call)
    with as_agent("card_specialist", call):
        assert t.get_account_overview("acc_someone_else")["error"] == "ACCOUNT_MISMATCH"


def test_every_harness_cms_tool_refuses_an_unverified_caller(call):
    ctx = ToolContext(session_id=call.vs, account_id=call.acc, agent_code="test",
                      mode=HARNESS, allowed_tools=None, turn_id=call.turn)
    gated = [c for c in TOOL_CONTRACTS if c.requires_verification]
    assert "list_cards" in {c.name for c in gated}
    with use_context(ctx):
        for contract in gated:
            args = {}
            for prop, spec in contract.input_schema["properties"].items():
                if prop in contract.input_schema["required"]:
                    args[prop] = call.acc if prop == "account_id" else (
                        0 if spec.get("type") == "integer" else "X")
            res = registry.REGISTRY[contract.name].wrapped(**args)
            assert res["error"] == "CALLER_NOT_VERIFIED", contract.name


def test_only_verify_and_handoff_work_before_verification(call):
    exempt = {c.name for c in TOOL_CONTRACTS if not c.requires_verification}
    assert {"verify_caller", "handoff_to_human"} <= exempt
    with as_agent("coordinator", call):
        assert t.handoff_to_human("caller asked for a person", "CARD_OPS")["ok"] is True


def test_a_sheet_agent_is_refused_outside_the_harness(call):
    token = t.CURRENT_AGENT_CODE.set("waiver_specialist")
    try:
        res = t.check_permissible_policy(call.acc, "FEE_WAIVER")
    finally:
        t.CURRENT_AGENT_CODE.reset(token)
    assert res["error"] == "HARNESS_REQUIRED"


# ---------------------------------------------------------------------------
# new tools
# ---------------------------------------------------------------------------
def test_a_wrong_query_code_comes_back_with_the_valid_ones_so_the_model_can_correct_itself(call):
    verify(call)
    with as_agent("query_specialist", call):
        res = t.answer_customer_query(call.acc, "BILL_MINIMUM_DUE")     # what the live model invented
        good = t.answer_customer_query(call.acc, "MINIMUM_DUE")
    assert res["ok"] is False and res["error"] == "UNKNOWN_QUERY_CODE"
    assert "MINIMUM_DUE" in res["valid_codes"] and "FEE_WAIVER" not in res["valid_codes"]
    assert good["ok"] is True


def test_a_wrong_request_code_comes_back_with_the_valid_ones(call):
    verify(call)
    with as_agent("card_specialist", call):
        res = t.log_service_request(call.acc, "BLOCK_MY_CARD", "lost")
    assert res["ok"] is False and res["error"] == "UNKNOWN_CATALOGUE_CODE"
    assert "CARD_BLOCK" in res["valid_codes"] and "OUTSTANDING_BALANCE" not in res["valid_codes"]
    assert confirmations_of(call) == []                  # refused before anyone was asked to confirm


def test_a_request_the_policy_would_refuse_is_never_put_to_the_caller_to_confirm(call):
    """The caller is not asked "shall I?" about something that cannot happen."""
    verify(call)
    with session_scope() as db:
        fee = FeeService(db).charge(call.acc, fee_code="ANNUAL_MEMBERSHIP_FEE")
        fee_id = fee.fee_charge_id
    with as_agent("waiver_specialist", call):
        res = t.log_service_request(
            call.acc, "FEE_WAIVER", "please waive it",
            parameters_json=json.dumps({"fee_charge_id": fee_id}))
    assert res["ok"] is False and res["error"] == "GATING_CRITERIA_FAILED"
    assert res["evaluation"]["permitted"] is False
    assert confirmations_of(call) == []
    assert traces(call, "log_service_request")[-1].status == "DENIED"


def test_a_waiver_without_its_parent_charge_is_refused_before_confirmation(call):
    verify(call)
    with as_agent("waiver_specialist", call):
        res = t.log_service_request(call.acc, "FEE_WAIVER", "waive something")
    assert res["error"] == "PARENT_TRANSACTION_REQUIRED" and confirmations_of(call) == []


def test_a_valid_request_still_reaches_the_confirmation(call):
    verify(call)
    with as_agent("card_specialist", call):
        res = t.log_service_request(
            call.acc, "CARD_BLOCK", "lost",
            parameters_json=json.dumps({"card_id": call.card, "reason_code": "LOST"}))
    assert res["error"] == "NEEDS_CONFIRMATION" and len(confirmations_of(call)) == 1


def test_a_request_missing_its_own_required_field_is_refused_so_the_model_can_fix_it(call):
    """The second live run: the card was named in conversation but not passed to the tool."""
    verify(call)
    with as_agent("card_specialist", call):
        res = t.log_service_request(call.acc, "CARD_BLOCK", "lost my card")      # no card_id
    assert res["ok"] is False and "card" in res["message"].lower()
    assert confirmations_of(call) == []
    with as_agent("card_specialist", call):
        fixed = t.log_service_request(call.acc, "CARD_BLOCK", "lost my card",
                                      parameters_json=json.dumps({"card_id": call.card, "reason_code": "LOST"}))
    assert fixed["error"] == "NEEDS_CONFIRMATION"


def test_a_card_that_is_not_on_this_account_is_refused_before_confirmation(call):
    verify(call)
    with as_agent("card_specialist", call):
        res = t.log_service_request(call.acc, "CARD_BLOCK", "lost",
                                    parameters_json=json.dumps({"card_id": "card_someone_elses", "reason_code": "LOST"}))
    assert res["ok"] is False and confirmations_of(call) == []


def test_list_cards_matches_by_last_four(call, session):
    verify(call)
    with as_agent("card_specialist", call):
        one = t.list_cards(call.acc, last4="4242")
        none = t.list_cards(call.acc, last4="0000")
        bad = t.list_cards(call.acc, last4="42")
    assert one["match"] == "ONE" and one["matches"][0]["last4"] == "4242"
    assert none["match"] == "NONE"
    assert bad["error"] == "INVALID_LAST4"

    session.add(Card(card_id=new("card"), account_id=call.acc, program_id="x",
                     card_network="VISA", card_category="ADDON", card_status="ACTIVATED",
                     card_last_four_digits="4242", card_expiry_date=date(2031, 1, 31),
                     card_customer_name="ADD ON"))
    session.commit()
    with as_agent("card_specialist", call):
        assert t.list_cards(call.acc, last4="4242")["match"] == "MANY"


def test_handoff_validates_the_team(call):
    with as_agent("coordinator", call):
        assert t.handoff_to_human("x", "NOT_A_TEAM")["error"] == "INVALID_TEAM"
        ok = t.handoff_to_human("legal threat", "service_quality")
    assert ok["target_team"] == "SERVICE_QUALITY"
    with session_scope() as db:
        vs = db.get(VoiceSession, call.vs)
        assert vs.escalated and "SERVICE_QUALITY" in vs.summary


def test_verify_caller_inputs_are_never_stored_or_logged(call, caplog):
    with caplog.at_level(logging.DEBUG), as_agent("coordinator", call):
        assert t.verify_caller("1985-01-01", card_last4="1111")["verified"] is False
        assert t.verify_caller(DOB, mobile_last4="9999")["verified"] is True
    rows = traces(call, "verify_caller")
    assert len(rows) == 2                                   # traced once each, by itself
    assert all(r.arguments is None for r in rows)
    blob = json.dumps([r.result for r in rows]) + caplog.text
    for secret in ("1985-01-01", "1990-04-12", "1111", "9999"):
        assert secret not in blob


def test_a_failure_inside_verification_leaks_nothing(call, caplog, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError(f"lookup failed for dob {DOB} card 4242")

    monkeypatch.setattr(DEFAULT_GATEWAY, "verify_caller", boom)
    with caplog.at_level(logging.DEBUG), as_agent("coordinator", call):
        res = t.verify_caller(DOB, card_last4="4242")
    assert res["error"] == "VERIFICATION_ERROR"
    assert DOB not in caplog.text and "4242" not in caplog.text
    assert DOB not in json.dumps(res)
    assert traces(call, "verify_caller") == []


# ---------------------------------------------------------------------------
# confirmation
# ---------------------------------------------------------------------------
def _caller_said(call, text: str) -> None:
    with session_scope() as db:
        ConversationStore(db).append_turn(call.vs, "CUSTOMER", text)


def _toggle(call, confirmation_id: str = "", params: str = TOGGLE) -> dict:
    if not confirmation_id and not getattr(call, "_said", False):
        _caller_said(call, "please switch off online payments")     # the on/off must come from the caller
        try:
            call._said = True
        except Exception:                                            # frozen fixture: say it again, harmless
            pass
    with as_agent("card_specialist", call):
        return t.log_service_request(call.acc, "CHANNEL_LIMIT_TOGGLE", "stop online use",
                                     parameters_json=params, confirmation_id=confirmation_id)


def test_full_confirmation_flow_runs_once_and_the_toggle_waits_for_approval(call):
    verify(call)
    first = _toggle(call)
    assert first["error"] == "NEEDS_CONFIRMATION" and "channel=ONLINE" in first["read_back"]
    assert count(ServiceRequest, ServiceRequest.catalogue_code == "CHANNEL_LIMIT_TOGGLE") == 0

    cid = first["confirmation_id"]
    assert _toggle(call, cid)["error"] == "CONFIRMATION_NOT_CONFIRMED"
    confirm(call, cid)
    done = _toggle(call, cid)
    # Channel changes keep their maker-checker rule: logged now, applied on approval.
    assert done["ok"] is True and done["status"] == "OPEN" and done["replayed"] is False

    with session_scope() as db:
        assert _channel(db, call).is_enabled is True            # nothing has changed yet
        assert db.get(ToolConfirmation, cid).status == "CONSUMED"
        approver = TeamService(db).user_by_code("ops.two")
        ServiceRequestService(db).resolve(done["service_request_id"], resolution="APPROVED",
                                          actor_user_id=approver.user_id, reason="verified")
        assert _channel(db, call).is_enabled is False           # lands after approval

    again = _toggle(call, cid)                               # retry of the same intent
    assert again["replayed"] is True
    assert again["service_request_id"] == done["service_request_id"]
    assert count(ServiceRequest, ServiceRequest.catalogue_code == "CHANNEL_LIMIT_TOGGLE") == 1
    statuses = [r.status for r in traces(call, "log_service_request")]
    assert statuses == ["NEEDS_CONFIRMATION", "DENIED", "OK", "REPLAYED"]


def test_a_new_confirmed_identical_action_runs_again(call):
    verify(call)
    a = _toggle(call)["confirmation_id"]
    confirm(call, a)
    first = _toggle(call, a)
    b = _toggle(call)["confirmation_id"]
    confirm(call, b)
    second = _toggle(call, b)
    assert a != b and second["replayed"] is False
    assert second["service_request_id"] != first["service_request_id"]


def test_a_yes_for_one_action_cannot_run_another(call):
    verify(call)
    cid = _toggle(call)["confirmation_id"]
    confirm(call, cid)
    other = _toggle(call, cid, params='{"channel": "ATM", "enabled": false}')
    assert other["error"] == "CONFIRMATION_MISMATCH"


def test_a_new_request_cancels_the_pending_one(call):
    verify(call)
    a = _toggle(call)["confirmation_id"]
    b = _toggle(call, params='{"channel": "ATM", "enabled": false}')["confirmation_id"]
    with pytest.raises(Exception) as err:
        confirm(call, a)
    assert getattr(err.value, "code", "") == "CONFIRMATION_NOT_PENDING"
    with session_scope() as db:
        assert db.get(ToolConfirmation, a).status == "CANCELLED"
    confirm(call, b)


def test_cancelled_and_expired_confirmations_are_refused(call):
    verify(call)
    cid = _toggle(call)["confirmation_id"]
    with session_scope() as db:
        ConfirmationService(db).cancel(call.vs, reason="caller changed topic")
    assert _toggle(call, cid)["error"] == "CONFIRMATION_CANCELLED"

    cid = _toggle(call)["confirmation_id"]
    confirm(call, cid)
    with session_scope() as db:
        db.get(ToolConfirmation, cid).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert _toggle(call, cid)["error"] == "CONFIRMATION_EXPIRED"

    late = _toggle(call)["confirmation_id"]
    with session_scope() as db:
        db.get(ToolConfirmation, late).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    with pytest.raises(Exception) as err:
        confirm(call, late)                                  # too late to say yes
    assert getattr(err.value, "code", "") == "CONFIRMATION_NOT_PENDING"


# ---------------------------------------------------------------------------
# exactly once, keys, timeouts
# ---------------------------------------------------------------------------
def test_a_retry_in_the_same_turn_replays_and_a_new_turn_runs(call):
    with as_agent("coordinator", call):
        first = t.handoff_to_human("asked for a person")
        again = t.handoff_to_human("asked for a human, really")   # reworded reason
    assert first["replayed"] is False and again["replayed"] is True
    assert count(VoiceAction, VoiceAction.session_id == call.vs,
                 VoiceAction.action_type == "ESCALATION") == 1
    with as_agent("coordinator", call, turn=new_turn(call)):
        assert t.handoff_to_human("asked again later")["replayed"] is False


@pytest.mark.parametrize("contract", [c for c in TOOL_CONTRACTS
                                      if c.side_effects and c.idempotent],
                         ids=lambda c: c.name)
def test_every_material_field_changes_the_key(contract):
    base_args = {p: ("1" if s.get("type") != "integer" else 1)
                 for p, s in contract.input_schema["properties"].items()}

    def key(args):
        return build_key(account_id="acc", operation_type=contract.name, session_id="vsn",
                         intent_id="tcf", params=registry.material_args(args))

    base = key(base_args)
    for field in base_args:
        changed = {**base_args, field: "2" if isinstance(base_args[field], str) else 2}
        if field in FREE_TEXT_KEYS or field in registry.CONTROL_ARGS:
            assert key(changed) == base, field
        else:
            assert key(changed) != base, field


def test_a_slow_read_is_stopped_and_traced_as_timeout(call, monkeypatch):
    verify(call)
    monkeypatch.setitem(registry.CONTRACT_OVERRIDES, "get_account_overview",
                        replace(BY_NAME["get_account_overview"], timeout_ms=50, retry_count=0))
    monkeypatch.setattr(DEFAULT_GATEWAY, "get_account_view",
                        lambda account_id: time.sleep(0.4) or {})
    with as_agent("card_specialist", call):
        res = t.get_account_overview(call.acc)
    assert res["error"] == "TIMEOUT"
    assert traces(call, "get_account_overview")[-1].status == "TIMEOUT"


def test_a_slow_write_completes_flags_the_breach_and_is_never_rerun(call, monkeypatch):
    monkeypatch.setitem(registry.CONTRACT_OVERRIDES, "handoff_to_human",
                        replace(BY_NAME["handoff_to_human"], timeout_ms=10))
    real, runs = DEFAULT_GATEWAY.mark_session_escalated, []

    def slow(*a, **k):
        runs.append(1)
        time.sleep(0.05)
        return real(*a, **k)

    monkeypatch.setattr(DEFAULT_GATEWAY, "mark_session_escalated", slow)
    with as_agent("coordinator", call):
        first = t.handoff_to_human("slow line")
        retry = t.handoff_to_human("slow line")
    assert first["ok"] is True and retry["replayed"] is True and len(runs) == 1
    row = traces(call, "handoff_to_human")[0]
    assert row.status == "OK" and row.latency_breach is True


def test_an_attempt_in_flight_is_never_re_executed(call, monkeypatch):
    monkeypatch.setitem(registry.CONTRACT_OVERRIDES, "handoff_to_human",
                        replace(BY_NAME["handoff_to_human"], timeout_ms=100))
    material = registry.material_args({"reason": "x", "target_team": ""})
    key = build_key(account_id=call.acc, operation_type="handoff_to_human",
                    session_id=call.vs, intent_id=call.turn, params=material)
    with session_scope() as db:
        db.add(Operation(operation_id=new("operation"), operation_type="TOOL_HANDOFF_TO_HUMAN",
                         idempotency_key=key, status="IN_PROGRESS",
                         request_hash=fingerprint({"tool": "handoff_to_human",
                                                   "args": material})))
    with as_agent("coordinator", call):
        res = t.handoff_to_human("x")
    assert res["error"] == "OPERATION_IN_PROGRESS"
    assert traces(call, "handoff_to_human")[-1].status == "IN_PROGRESS"
    assert count(VoiceAction, VoiceAction.session_id == call.vs) == 0


# ---------------------------------------------------------------------------
# one transaction per write; the trace can never undo it
# ---------------------------------------------------------------------------
def test_a_failure_inside_the_write_leaves_nothing_behind(call):
    def work():
        DEFAULT_GATEWAY.record_voice_action(call.vs, action_type="X", reference_type=None,
                                            reference_id=None, description="half done")
        raise RuntimeError("downstream failed")

    with pytest.raises(RuntimeError):
        DEFAULT_GATEWAY.run_once(operation_type="TEST", key="k-fail", payload={}, actor="t",
                                 account_id=call.acc, fn=work)
    assert count(VoiceAction, VoiceAction.session_id == call.vs) == 0
    assert count(Operation, Operation.idempotency_key == "k-fail") == 0


def test_a_refused_write_leaves_nothing_behind(call):
    def work():
        DEFAULT_GATEWAY.record_voice_action(call.vs, action_type="X", reference_type=None,
                                            reference_id=None, description="half done")
        return {"ok": False, "error": "POLICY_DENIED"}

    res = DEFAULT_GATEWAY.run_once(operation_type="TEST", key="k-deny", payload={}, actor="t",
                                   account_id=call.acc, fn=work)
    assert res["error"] == "POLICY_DENIED"
    assert count(VoiceAction, VoiceAction.session_id == call.vs) == 0
    assert count(Operation, Operation.idempotency_key == "k-deny") == 0


def test_a_write_that_cannot_be_recorded_beforehand_does_not_run(call, monkeypatch):
    """Fail closed: every attempted write leaves a committed record before it runs."""
    def broken(*a, **k):
        raise RuntimeError("trace store down")

    monkeypatch.setattr(ConversationStore, "record_tool_call", broken)
    with as_agent("coordinator", call):
        res = t.handoff_to_human("caller asked")
    assert res["error"] == "TRACE_UNAVAILABLE"
    with session_scope() as db:
        assert db.get(VoiceSession, call.vs).escalated in (False, None)
    assert count(VoiceAction, VoiceAction.session_id == call.vs) == 0


def test_a_trace_failure_after_the_write_never_undoes_it(call, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("trace store down")

    monkeypatch.setattr(ConversationStore, "finish_tool_call", broken)
    with as_agent("coordinator", call):
        res = t.handoff_to_human("caller asked")
    assert res["ok"] is True
    with session_scope() as db:
        assert db.get(VoiceSession, call.vs).escalated is True
    # the committed IN_PROGRESS row is what a later turn reconciles against
    row = traces(call, "handoff_to_human")[0]
    assert row.status == "IN_PROGRESS" and row.idempotency_key and row.intent_id


def test_every_write_commits_its_record_with_the_key_before_it_runs(call, monkeypatch):
    seen = {}
    real = DEFAULT_GATEWAY.mark_session_escalated

    def spy(*a, **k):
        rows = traces(call, "handoff_to_human")
        seen["rows"] = [(r.status, r.idempotency_key, r.intent_id) for r in rows]
        return real(*a, **k)

    monkeypatch.setattr(DEFAULT_GATEWAY, "mark_session_escalated", spy)
    with as_agent("coordinator", call):
        t.handoff_to_human("caller asked")
    assert len(seen["rows"]) == 1
    status, key, intent = seen["rows"][0]
    assert status == "IN_PROGRESS" and key and intent == call.turn
    final = traces(call, "handoff_to_human")
    assert len(final) == 1 and final[0].status == "OK" and final[0].operation_id


def test_voice_actions_are_linked_to_their_trace(call):
    with as_agent("coordinator", call):
        t.handoff_to_human("caller asked")
    row = traces(call, "handoff_to_human")[0]
    with session_scope() as db:
        action = db.scalar(select(VoiceAction).where(VoiceAction.session_id == call.vs))
        assert action.tool_call_id == row.tool_call_id


# ---------------------------------------------------------------------------
# one request path, one policy rule per code
# ---------------------------------------------------------------------------
def test_every_catalogue_code_has_exactly_one_policy_rule():
    rules = {code: policy_rule(code) for code in BY_CODE}
    assert set(rules.values()) <= {"REQUIRED", "IF_CONFIGURED", "NEVER"}
    assert {c for c, r in rules.items() if r == "REQUIRED"} == POLICY_REQUIRED_CODES
    assert all(rules[c] == "NEVER" for c, e in BY_CODE.items() if e.category == "COMPLAINT")
    assert all(BY_CODE[c].category == "REQUEST" for c in POLICY_REQUIRED_CODES)


@pytest.mark.parametrize("code,params,amount", [
    ("FEE_WAIVER", {}, 0),                                   # no parent transaction
    ("LIMIT_INCREASE", {}, 900_000_000),                     # far above any slab
    ("CHANNEL_LIMIT_TOGGLE", {"channel": "POS", "enabled": False}, 0),   # no policy
    ("NOT_A_CODE", {}, 0),
])
def test_the_tool_and_the_api_route_decide_the_same_way(client, session, account, code,
                                                         params, amount, outbound_agent):
    acc = account["account"].account_id
    session.commit()
    route = client.post("/api/cms/v1/unhold/service-requests", json={
        "account_id": acc, "service_request_code": code, "parameters": params,
        "requested_amount_paise": amount or None, "subject": "s", "description": "d"})
    tool = t.log_service_request(acc, code, "d", requested_amount_paise=amount,
                                 parameters_json=json.dumps(params))
    if route.status_code == 201:
        assert tool["ok"] is True
        assert tool["workflow_type"] == route.json()["service_request"]["workflow_type"]
    else:
        assert tool["ok"] is False
        assert tool["error"] == route.json()["error"]["code"]
