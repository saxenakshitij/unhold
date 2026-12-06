"""Fixes from the full-build audit: who an agent action is credited to, and a
stalled agent turn not hanging the chat request."""
from __future__ import annotations

import asyncio

from sqlalchemy import select
from datetime import UTC, datetime

from cms.core.ids import new
from cms.models import VoiceAction, VoiceAgent, VoiceSession

API = "/api/cms/v1"
H = {"X-Actor": "admin"}


def _call(session, agent, action_types):
    call = VoiceSession(voice_session_id=new("voice_session"), agent_id=agent.voice_agent_id,
                        channel="VOICE", started_at=datetime.now(UTC),
                        session_status="COMPLETED")
    session.add(call)
    session.flush()
    for kind in action_types:
        session.add(VoiceAction(voice_action_id=new("voice_action"), session_id=call.voice_session_id,
                                action_type=kind, reference_type="TEST", description=kind,
                                amount_paise=0, acted_at=datetime.now(UTC)))
    session.flush()
    return call


def _harness_call(session, coordinator, credits):
    """A call the coordinator answered, with one action per ``(action_type, specialist code)``:
    each action caused by a tool call of that specialist, which also answered a turn."""
    from cms.models_agent import AgentToolCall  # noqa: F401  (the table the credit reads)
    from cms.services.conversation_store import ConversationStore

    call = _call(session, coordinator, [])
    store = ConversationStore(session)
    for kind, code in credits:
        store.append_turn(call.voice_session_id, "AGENT", "answer", agent_code=code)
        tool = store.record_tool_call(call.voice_session_id, agent_code=code,
                                      tool_name="answer_customer_query", status="OK")
        session.add(VoiceAction(voice_action_id=new("voice_action"), session_id=call.voice_session_id,
                                action_type=kind, reference_type="TEST", description=kind,
                                amount_paise=0, acted_at=datetime.now(UTC),
                                tool_call_id=tool.tool_call_id))
    session.flush()
    return call


def test_outbound_agent_actions_are_credited_to_that_agent(session):
    """An outbound agent runs the whole call, so everything on it is credited to that agent. On
    a harness call the coordinator answers, but each action is credited to the specialist whose
    tool call caused it, and the coordinator keeps none of them."""
    from cms.api.r_unhold import agent_detail, agents, session_detail
    from cms.seed import seed_voice_platform

    seed_voice_platform(session)
    fraud = session.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == "outbound.fraud"))
    if fraud is None:                      # the seed creates the outbound roster; tolerate a bare database
        fraud = VoiceAgent(voice_agent_id=new("voice_agent"), agent_code="outbound.fraud",
                           agent_name="Unusual Spend Agent", persona="t", agent_status="ACTIVE")
        session.add(fraud)
        session.flush()
    fraud_call = _call(session, fraud, ["COMPLAINT", "SERVICE_REQUEST"])
    coordinator = session.query(VoiceAgent).filter_by(agent_code="coordinator").one()
    inbound = _harness_call(session, coordinator, [("QUERY", "query_specialist"),
                                                   ("COMPLAINT", "complaint_specialist")])

    by_code = {a["code"]: a for a in agents(session=session)["items"]}
    assert by_code["outbound.fraud"]["actions"] == 2
    assert by_code["outbound.fraud"]["sessions"] == 1
    # The coordinator's own call credits its specialists, not itself.
    assert by_code["coordinator"]["sessions"] == 1 and by_code["coordinator"]["actions"] == 0
    assert by_code["query_specialist"]["actions"] == 1
    assert by_code["complaint_specialist"]["actions"] == 1
    assert by_code["card_specialist"]["actions"] == 0

    detail = agent_detail(fraud.voice_agent_id, session=session)
    assert {a["specialist_agent_code"] for a in detail["actions"]} == {"outbound.fraud"}
    call = session_detail(fraud_call.voice_session_id, db_session=session)
    assert {a["specialist_agent_code"] for a in call["actions"]} == {"outbound.fraud"}
    harness = session_detail(inbound.voice_session_id, db_session=session)
    assert {a["specialist_agent_code"] for a in harness["actions"]} == {
        "query_specialist", "complaint_specialist"}


def test_a_stalled_agent_turn_returns_a_timeout_not_a_hang(client, account, session, monkeypatch):
    """Inbound turns run on the harness: a turn that stalls beyond its deadlines still does not
    hold the request (and the operator's Send button) open."""
    from agents.harness import orchestrator
    from cms.api import r_unhold

    async def stalled(*args, **kwargs):
        await asyncio.sleep(5)

    session.commit()
    monkeypatch.setattr(orchestrator, "run_turn", stalled)
    monkeypatch.setattr(r_unhold, "_CHAT_TURN_TIMEOUT_S", 0.05)
    r = client.post(f"{API}/unhold/chat", headers=H, json={
        "account_id": account["account"].account_id, "message": "What is my balance?"})
    assert r.status_code == 504
    assert r.json()["error"]["code"] == "AGENT_TIMEOUT"
    assert "Send the message again" in r.json()["error"]["message"]
