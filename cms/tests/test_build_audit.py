"""Fixes from the full-build audit: who an agent action is credited to, and a
stalled agent turn not hanging the chat request."""
from __future__ import annotations

import asyncio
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


def test_outbound_agent_actions_are_credited_to_that_agent(session):
    from cms.api.r_unhold import (
        _ensure_unhold_roster,
        agent_detail,
        agents,
        session_detail,
    )

    roster = {a.agent_code: a for a in _ensure_unhold_roster(session)}
    fraud = VoiceAgent(voice_agent_id=new("voice_agent"), agent_code="outbound.fraud",
                       agent_name="Unusual Spend Agent", persona="t", agent_status="ACTIVE")
    session.add(fraud)
    session.flush()
    fraud_call = _call(session, fraud, ["COMPLAINT", "SERVICE_REQUEST"])
    _call(session, roster["adk.inbound"], ["QUERY", "COMPLAINT"])

    by_code = {a["code"]: a for a in agents(session=session)["items"]}
    assert by_code["outbound.fraud"]["actions"] == 2
    assert by_code["outbound.fraud"]["sessions"] == 1
    # The coordinator's own call still credits its specialists.
    assert by_code["adk.query_specialist"]["actions"] == 1
    assert by_code["adk.complaint_specialist"]["actions"] == 1
    assert by_code["adk.support_specialist"]["actions"] == 0

    detail = agent_detail(fraud.voice_agent_id, session=session)
    assert {a["specialist_agent_code"] for a in detail["actions"]} == {"outbound.fraud"}
    call = session_detail(fraud_call.voice_session_id, db_session=session)
    assert {a["specialist_agent_code"] for a in call["actions"]} == {"outbound.fraud"}


def test_a_stalled_agent_turn_returns_a_timeout_not_a_hang(client, account, session, monkeypatch):
    from agents import runtime
    from cms.api import r_unhold

    async def stalled(*args, **kwargs):
        await asyncio.sleep(5)

    session.commit()
    monkeypatch.setattr(runtime, "run_agent_turn", stalled)
    monkeypatch.setattr(r_unhold, "_CHAT_TURN_TIMEOUT_S", 0.05)
    r = client.post(f"{API}/unhold/chat", headers=H, json={
        "account_id": account["account"].account_id, "message": "What is my balance?"})
    assert r.status_code == 504
    assert r.json()["error"]["code"] == "AGENT_TIMEOUT"
    assert "Send the message again" in r.json()["error"]["message"]
