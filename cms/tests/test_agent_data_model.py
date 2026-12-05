"""Voice agent platform storage: tables, seed, drift, store, retention, no-leak."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, inspect, select
from sqlalchemy.exc import IntegrityError

from agents.tool_contracts import TOOL_CONTRACTS
from cms.core.db import engine
from cms.core.errors import IllegalState
from cms.core.ids import new
from cms.domain.agent_sheets import load_sheets
from cms.domain.catalogue import BY_CODE
from cms.models import (VoiceAction, VoiceAgent, VoiceSession, VoiceTurn)
from cms.models_agent import (AgentSpan, AgentToolCall, AgentVersion, CustomerMemory,
                              ToolContract)
from cms.seed import seed_voice_platform
from cms.services.agent_registry import (code_owners, config_hash, drift_problems,
                                         seed_agents_from_sheets, sync_tool_contracts)
from cms.services.conversation_store import (ARGUMENTS_MAX_BYTES, RESULT_MAX_BYTES,
                                             ConversationStore)
from cms.services.retention import purge_expired

NEW_TABLES = {"agent_version", "prompt_component", "tool_contract", "agent_tool_call",
              "agent_span", "customer_memory", "eval_case", "eval_run", "eval_result"}


@pytest.fixture()
def platform(session):
    seed_voice_platform(session)
    session.flush()
    return session


@pytest.fixture()
def call(platform, account):
    """A voice session on a real account, attached to the coordinator agent."""
    agent = platform.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == "coordinator"))
    vs = VoiceSession(
        voice_session_id=new("voice_session"), agent_id=agent.voice_agent_id,
        customer_id=account["customer"].customer_id, account_id=account["account"].account_id,
        channel="CHAT", direction="INBOUND", started_at=datetime.now(timezone.utc),
        session_status="ACTIVE")
    platform.add(vs)
    platform.flush()
    return vs


# ---------------------------------------------------------------------------
# tables and seed
# ---------------------------------------------------------------------------
def test_all_nine_new_tables_exist(db_ready):
    assert NEW_TABLES <= set(inspect(engine).get_table_names())


def test_existing_voice_tables_gained_their_columns(db_ready):
    insp = inspect(engine)
    cols = lambda t: {c["name"] for c in insp.get_columns(t)}  # noqa: E731
    assert {"kind", "direction"} <= cols("voice_agent")
    assert {"state", "verified_at", "verification_attempts", "pending_intents",
            "entities", "context_summary", "cost_usd_micros"} <= cols("voice_session")
    assert {"coordinator_version_id", "specialist_version_id", "stt_confidence_bp",
            "state_after"} <= cols("voice_turn")
    assert "tool_call_id" in cols("voice_action")


def test_seed_creates_the_eight_agents_each_with_an_active_bootstrap_v1(platform):
    sheets = load_sheets()
    assert len(sheets) == 8
    agents = {a.agent_code: a for a in platform.scalars(select(VoiceAgent))
              if a.agent_code in {s.agent_id for s in sheets}}
    assert set(agents) == {s.agent_id for s in sheets}
    for sheet in sheets:
        versions = list(platform.scalars(select(AgentVersion).where(
            AgentVersion.voice_agent_id == agents[sheet.agent_id].voice_agent_id)))
        assert len(versions) == 1
        v = versions[0]
        assert (v.version, v.status, v.bootstrap) == (1, "ACTIVE", True)
        assert v.config["owns_codes"] == sorted(sheet.owns_codes)
        assert v.config["tools"] == sorted(sheet.tools)
        assert v.config_hash == config_hash(v.config)


def test_seed_is_idempotent(platform):
    before = platform.scalar(select(__import__("sqlalchemy").func.count(AgentVersion.agent_version_id)))
    seed_voice_platform(platform)
    seed_voice_platform(platform)
    after = platform.scalar(select(__import__("sqlalchemy").func.count(AgentVersion.agent_version_id)))
    assert before == after == 8


def test_every_catalogue_code_has_exactly_one_active_owner(platform):
    owners = code_owners(platform)
    assert set(owners) == set(BY_CODE)
    assert all(len(v) == 1 for v in owners.values())


def test_tool_contracts_are_published_and_all_implemented(platform):
    rows = {r.tool_name: r for r in platform.scalars(select(ToolContract))}
    assert set(rows) == {c.name for c in TOOL_CONTRACTS}
    assert {r.status for r in rows.values()} == {"ACTIVE"}
    assert sync_tool_contracts(platform)["created"] == 0   # second sync changes nothing


# ---------------------------------------------------------------------------
# drift
# ---------------------------------------------------------------------------
def test_seeded_platform_has_no_drift(platform):
    assert drift_problems(platform) == []


def test_drift_is_detected_when_a_sheet_changes(platform):
    from dataclasses import replace

    sheets = load_sheets()
    changed = [replace(s, tools=s.tools + ("get_account_overview",))
               if s.agent_id == "complaint_specialist" else s for s in sheets]
    problems = drift_problems(platform, sheets=changed)
    assert any("complaint_specialist" in p and "tools differ" in p for p in problems)


def test_drift_is_detected_when_a_published_contract_is_stale(platform):
    row = platform.get(ToolContract, "get_account_overview")
    row.content_hash = "0" * 64
    platform.flush()
    assert any("get_account_overview" in p and "stale" in p for p in drift_problems(platform))


# ---------------------------------------------------------------------------
# release rules enforced by the database
# ---------------------------------------------------------------------------
def test_database_refuses_a_second_active_version(platform):
    agent = platform.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == "query_specialist"))
    config = {"model": "m", "owns_codes": [], "tools": [], "requires_verification": True,
              "prompt_components": {}}
    platform.add(AgentVersion(
        agent_version_id=new("agent_version"), voice_agent_id=agent.voice_agent_id,
        version=2, status="ACTIVE", config=config, config_hash=config_hash(config)))
    with pytest.raises(IntegrityError):
        platform.flush()
    platform.rollback()


def test_a_released_config_cannot_be_edited_in_place(platform):
    active = platform.scalar(select(AgentVersion).where(AgentVersion.status == "ACTIVE"))
    active.config = {**active.config, "temperature": 0.9}
    with pytest.raises(IllegalState) as err:
        platform.flush()
    assert err.value.code == "VERSION_IMMUTABLE"
    platform.rollback()


# ---------------------------------------------------------------------------
# conversation store
# ---------------------------------------------------------------------------
def test_turns_are_masked_capped_and_numbered(platform, call):
    store = ConversationStore(platform)
    t1 = store.append_turn(call.voice_session_id, "CUSTOMER",
                           "my card is 4111 1111 1111 1111 and dob 12/04/1990")
    t2 = store.append_turn(call.voice_session_id, "AGENT", "x" * 5000, agent_code="coordinator")
    assert "4111 1111" not in t1.text and "1990" not in t1.text and "****1111" in t1.text
    assert (t1.sequence_no, t2.sequence_no) == (1, 2)
    assert len(t2.text) == 2000
    assert call.turn_count == 2


def test_tool_calls_are_masked_and_verify_caller_arguments_are_never_stored(platform, call):
    store = ConversationStore(platform)
    ok = store.record_tool_call(
        call.voice_session_id, agent_code="query_specialist", tool_name="answer_customer_query",
        arguments={"query_code": "MINIMUM_DUE", "note": "call 9876543210"},
        result={"ok": True, "mobile": "9876543210"}, latency_ms=42)
    assert ok.arguments["note"] == "call ******3210"
    assert ok.result["mobile"] == "****3210"
    verify = store.record_tool_call(
        call.voice_session_id, agent_code="coordinator", tool_name="verify_caller",
        arguments={"dob": "1990-04-12", "card_last4": "4242"}, result={"verified": True})
    assert verify.arguments is None          # omitted entirely, not masked


def test_an_oversized_result_is_truncated_visibly_and_checkably(platform, call):
    big = {"ok": True, "rows": [{"n": i, "text": "lorem ipsum " * 5} for i in range(400)]}
    row = ConversationStore(platform).record_tool_call(
        call.voice_session_id, agent_code="query_specialist",
        tool_name="answer_customer_query", result=big)
    assert row.result_truncated is True
    assert row.result == {"_truncated": True, "preview": row.result["preview"]}
    assert row.result_size_bytes > RESULT_MAX_BYTES
    blob = json.dumps(big, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert row.result_sha256 == hashlib.sha256(blob.encode()).hexdigest()


def test_arguments_are_capped(platform, call):
    row = ConversationStore(platform).record_tool_call(
        call.voice_session_id, agent_code="x", tool_name="log_service_request",
        arguments={"reason": "word " * 5000})
    assert len(json.dumps(row.arguments)) <= ARGUMENTS_MAX_BYTES + 100


def test_spans_roll_tokens_and_cost_up_to_the_session(platform, call):
    store = ConversationStore(platform)
    store.record_span(call.voice_session_id, span_type="COORDINATOR", name="route",
                      input_tokens=1200, output_tokens=80, cost_usd_micros=250, latency_ms=400)
    store.record_span(call.voice_session_id, span_type="SPECIALIST", name="answer",
                      input_tokens=3000, output_tokens=200, cost_usd_micros=700, latency_ms=900)
    assert (call.input_tokens, call.output_tokens, call.cost_usd_micros) == (4200, 280, 950)


def test_closing_a_session_computes_its_duration(platform, call):
    call.started_at = datetime.now(timezone.utc) - timedelta(seconds=90)
    platform.flush()
    ConversationStore(platform).close_session(call.voice_session_id)
    assert call.session_status == "COMPLETED"
    assert 89 <= call.duration_seconds <= 95


# ---------------------------------------------------------------------------
# retention and foreign keys
# ---------------------------------------------------------------------------
def test_retention_purges_detail_but_keeps_summaries_actions_and_memory(platform, call, account):
    store = ConversationStore(platform)
    old = datetime.now(timezone.utc) - timedelta(days=120)
    turn = store.append_turn(call.voice_session_id, "CUSTOMER", "hello")
    tool = store.record_tool_call(call.voice_session_id, agent_code="x",
                                  tool_name="get_account_overview", turn_id=turn.turn_id)
    span = store.record_span(call.voice_session_id, span_type="LLM", name="n", turn_id=turn.turn_id)
    turn.spoken_at = tool.started_at = span.started_at = old
    call.summary = "Asked about the due date."
    action = VoiceAction(voice_action_id=new("voice_action"), session_id=call.voice_session_id,
                         action_type="QUERY", tool_call_id=tool.tool_call_id)
    keep = CustomerMemory(
        memory_id=new("customer_memory"), customer_id=account["customer"].customer_id,
        memory_key="PREFERRED_LANGUAGE", value="hi-IN", source_session_id=call.voice_session_id)
    expired = CustomerMemory(
        memory_id=new("customer_memory"), customer_id=account["customer"].customer_id,
        memory_key="OPEN_TOPIC", value="x", expires_at=datetime.now(timezone.utc) - timedelta(days=1))
    platform.add_all([action, keep, expired])
    platform.flush()

    counts = purge_expired(platform, days=90)
    platform.expire_all()

    assert counts == {"spans": 1, "tool_calls": 1, "turns": 1, "memories": 1}
    assert platform.get(VoiceSession, call.voice_session_id).summary == "Asked about the due date."
    kept_action = platform.get(VoiceAction, action.voice_action_id)
    assert kept_action is not None and kept_action.tool_call_id is None   # SET NULL
    assert platform.get(CustomerMemory, keep.memory_id) is not None
    assert platform.get(CustomerMemory, expired.memory_id) is None


def test_deleting_a_session_keeps_the_memory_that_came_from_it(platform, call, account):
    memory = CustomerMemory(
        memory_id=new("customer_memory"), customer_id=account["customer"].customer_id,
        memory_key="CONTACT_PREFERENCE", value="sms", source_session_id=call.voice_session_id)
    platform.add(memory)
    ConversationStore(platform).append_turn(call.voice_session_id, "CUSTOMER", "hi")
    platform.flush()

    platform.execute(delete(VoiceSession).where(
        VoiceSession.voice_session_id == call.voice_session_id))
    platform.expire_all()

    survivor = platform.get(CustomerMemory, memory.memory_id)
    assert survivor is not None and survivor.source_session_id is None
    assert platform.scalar(select(VoiceTurn).where(
        VoiceTurn.session_id == call.voice_session_id)) is None        # cascaded


# ---------------------------------------------------------------------------
# /chat end to end: stored, masked, and nothing leaks
# ---------------------------------------------------------------------------
def test_chat_stores_masked_turns_and_tool_calls_and_leaks_nothing(client, session, account, caplog):
    acc_id = account["account"].account_id
    session.commit()
    secret_text = ("What is my available limit? my mobile is 9876543210 and card "
                   "4111 1111 1111 1111, dob 12/04/1990, mail priya.sharma@gmail.com")
    from agents.harness.llm import ScriptedEngine, set_engine
    from cms.seed import seed_voice_platform
    from cms.tests.harness_support import coord

    seed_voice_platform(session)
    session.commit()
    engine = ScriptedEngine()
    set_engine(engine)
    engine.add(coord(intents=["GREETING"], reply="Happy to help. Please give me your details."))
    try:
        with caplog.at_level("DEBUG"):
            r = client.post("/api/cms/v1/unhold/chat", json={
                "account_id": acc_id, "mode": "INBOUND", "message": secret_text})
    finally:
        set_engine(None)
    assert r.status_code == 200
    sid = r.json()["session_id"]

    with __import__("cms.core.db", fromlist=["session_scope"]).session_scope() as db:
        turns = list(db.scalars(select(VoiceTurn).where(VoiceTurn.session_id == sid)
                                .order_by(VoiceTurn.sequence_no)))
        calls = list(db.scalars(select(AgentToolCall).where(AgentToolCall.session_id == sid)))
        assert [t.speaker for t in turns] == ["CUSTOMER", "AGENT"]
        stored = json.dumps([t.text for t in turns] + [c.arguments for c in calls]
                            + [c.result for c in calls], default=str)
        session_row = db.get(VoiceSession, sid)
        stored += session_row.summary or ""
        for raw in ("9876543210", "4111 1111", "4111111111111111", "12/04/1990",
                    "priya.sharma@gmail.com"):
            assert raw not in stored, f"{raw!r} leaked into the stored conversation"
        assert session_row.turn_count == 2

    replay = client.get(f"/api/cms/v1/unhold/sessions/{sid}").json()
    blob = json.dumps(replay)
    for raw in ("9876543210", "4111 1111", "12/04/1990", "priya.sharma@gmail.com"):
        assert raw not in blob
    for raw in ("9876543210", "4111 1111", "12/04/1990", "priya.sharma@gmail.com"):
        assert raw not in caplog.text
