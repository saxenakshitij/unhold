"""The three dashboards' backends: policies, Unhold."""
from datetime import datetime, timedelta, timezone

import pytest

from cms.core.ids import new
from cms.models import VoiceAction, VoiceAgent, VoiceSession
from cms.seed import PROGRAM_CC


@pytest.fixture
def voice(session):
    """One agent, two calls, a handful of actions."""
    agent = VoiceAgent(voice_agent_id=new("voice_agent"), agent_code="TESS",
                       agent_name="Tess", persona="Test agent",
                       languages=["en-IN"], handled_intents=["outstanding"])
    session.add(agent)
    session.flush()
    for index, outcome in enumerate(("ANSWERED", "WAIVED")):
        started = datetime.now(timezone.utc) - timedelta(hours=index + 1)
        call = VoiceSession(voice_session_id=new("voice_session"),
                            agent_id=agent.voice_agent_id, channel="VOICE",
                            started_at=started, ended_at=started + timedelta(seconds=60),
                            duration_seconds=60, session_status="COMPLETED",
                            intent="outstanding", outcome=outcome,
                            sentiment="positive", summary="Test call")
        session.add(call)
        session.flush()
        for kind, amount in (("QUERY", 0), ("SERVICE_REQUEST", 0),
                             ("SETTLEMENT", 75_000 if index else 0)):
            session.add(VoiceAction(
                voice_action_id=new("voice_action"), session_id=call.voice_session_id,
                action_type=kind, reference_type="TEST", description=f"{kind} in call",
                amount_paise=amount, acted_at=started + timedelta(seconds=30)))
    session.flush()
    return agent


def test_policy_versions_are_immutable(client):
    before = client.get(f"/api/cms/v1/programs/{PROGRAM_CC}/policies").json()["items"]
    original = next(p for p in before if p["policy_code"] == "JOINING_FEE")
    assert original["status"] == "ACTIVE"

    created = client.post(f"/api/cms/v1/programs/{PROGRAM_CC}/policies", json={
        "policy_code": "JOINING_FEE", "policy_category": "FEE",
        "policy_name": "Joining fee (revised)",
        "rules": {"fee_type": "JOINING_FEE", "fee_method": "FLAT",
                  "gst_bp": 1800, "flat_amount_paise": 70000},
        "effective_from": "2026-01-01"}).json()
    assert created["version"] == original["version"] + 1
    assert created["status"] == "DRAFT"

    after = client.get(f"/api/cms/v1/programs/{PROGRAM_CC}/policies").json()["items"]
    same = next(p for p in after if p["policy_id"] == original["policy_id"])
    # the attached version is untouched
    assert same["rules"] == original["rules"]
    assert same["status"] == "ACTIVE"
    assert same["version"] == original["version"]


def test_policies_cannot_be_edited(client):
    policy = client.get(f"/api/cms/v1/programs/{PROGRAM_CC}/policies").json()["items"][0]
    for method in (client.put, client.patch):
        response = method(f"/api/cms/v1/policies/{policy['policy_id']}",
                          json={"rules": {"tampered": True}})
        assert response.status_code in (404, 405), response.status_code


def test_policy_validation_refuses_bad_rules(client):
    response = client.post(f"/api/cms/v1/programs/{PROGRAM_CC}/policies", json={
        "policy_code": "JOINING_FEE", "policy_category": "FEE",
        "policy_name": "Broken", "rules": {"fee_method": "NOT_A_METHOD"}})
    assert response.status_code == 422


def test_unhold_agents_expose_their_footprint(voice, session):
    from cms.api.r_unhold import agents

    data = agents(session=session)
    assert data["count"] >= 1
    # The built-in Unhold agents are listed too; this is the fixture's agent.
    agent = next(a for a in data["items"] if a["voice_agent_id"] == voice.voice_agent_id)
    assert agent["sessions"] >= 2
    assert agent["actions"] >= agent["sessions"]
    assert isinstance(agent["actions_by_type"], dict)


def test_unhold_sessions_and_detail(voice, session):
    from cms.api.r_unhold import session_detail, sessions

    listing = sessions(limit=100, session=session)
    assert listing["count"] >= 2
    first = listing["items"][0]
    detail = session_detail(first["session_id"], db_session=session)
    assert detail["session"]["session_id"] == first["session_id"]
    assert detail["actions"]


def test_unhold_footprint_totals(voice, session):
    from cms.api.r_unhold import footprint

    totals = footprint(session=session)
    assert totals["sessions"] >= 2
    assert totals["actions"] >= totals["sessions"]
    assert totals["contained"] + totals["escalated"] <= totals["sessions"]
    assert "QUERY" in totals["actions_by_type"]


def test_unhold_sessions_filter_by_agent(voice, session):
    from cms.api.r_unhold import agents, sessions

    agent = next(a for a in agents(session=session)["items"]
                 if a["voice_agent_id"] == voice.voice_agent_id)
    filtered = sessions(agent_id=agent["voice_agent_id"], limit=100, session=session)
    assert filtered["count"] == agent["sessions"]
    assert all(s["agent_id"] == agent["voice_agent_id"] for s in filtered["items"])


def test_temporary_and_permanent_card_blocks(client):
    from cms.tests.test_api import _setup

    ids = _setup(client, mobile="9876501234")
    issued = client.post(f"/api/cms/v1/accounts/{ids['account']}/cards", json={})
    assert issued.status_code == 201, issued.text
    card = issued.json()["card"] if "card" in issued.json() else issued.json()

    temp = client.post(f"/api/cms/v1/cards/{card['card_id']}/block?mode=TEMPORARY",
                       json={"reason": "misplaced"}).json()
    assert temp["alias"] == "CARD_TEMP_BLOCK"

    perm = client.post(f"/api/cms/v1/cards/{card['card_id']}/block?mode=PERMANENT",
                       json={"reason": "fraud"}).json()
    assert perm["alias"] == "CARD_PERMANENT_BLOCK"

    released = client.post(f"/api/cms/v1/cards/{card['card_id']}/unblock").json()
    assert temp["applied_block_code_id"] in released["released"]
    # the permanent block cannot be lifted
    assert perm["applied_block_code_id"] in released["kept"]

    restrictions = client.get(
        f"/api/cms/v1/accounts/{ids['account']}/restrictions").json()
    assert restrictions is not None


def test_temporary_account_block_and_lift(client):
    from cms.tests.test_api import _setup

    ids = _setup(client, mobile="9876501244")
    blocked = client.post(f"/api/cms/v1/accounts/{ids['account']}/block?mode=TEMPORARY",
                          json={"reason": "under review"}).json()
    assert blocked["alias"] == "ACCOUNT_TEMP_BLOCK"

    released = client.post(f"/api/cms/v1/accounts/{ids['account']}/unblock").json()
    assert blocked["applied_block_code_id"] in released["released"]


def test_a_blocked_account_refuses_authorisation(client):
    from cms.tests.test_api import _setup

    ids = _setup(client, mobile="9876501255")
    client.post(f"/api/cms/v1/accounts/{ids['account']}/block?mode=TEMPORARY",
                json={"reason": "under review"})
    response = client.post(f"/api/cms/v1/accounts/{ids['account']}/authorisations",
                           json={"amount_paise": 100_000, "merchant_name": "Test"})
    assert response.status_code in (409, 403, 422)


def test_loan_actions_are_reachable_for_the_simulator(client):
    from cms.tests.test_api import _authorise_and_settle, _setup

    ids = _setup(client, mobile="9876501266")
    acc = ids["account"]
    _authorise_and_settle(client, acc, 1_200_000)
    entries = client.get(f"/api/cms/v1/accounts/{acc}/ledger").json()["items"]
    purchase = next(e for e in entries if e["ledger_code"] == "PRINCIPAL"
                    and e["component"] == "PURCHASE" and e["due_amount_paise"] > 0)

    quote = client.post(f"/api/cms/v1/accounts/{acc}/loans/quotes", json={
        "entry_ids": [purchase["entry_id"]], "tenure_months": 6}).json()
    converted = client.post(f"/api/cms/v1/accounts/{acc}/loans", json={
        "quote_id": quote["quote_id"], "consent_ref": "C1"})
    assert converted.status_code == 201
    loan = converted.json()["loan"]

    foreclosure = client.post(f"/api/cms/v1/loans/{loan['loan_id']}/foreclosure-quotes",
                              json={})
    assert foreclosure.status_code == 201
