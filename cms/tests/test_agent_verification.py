"""Caller verification: attempts, lockout, cooldown, scope, expiry, nothing stored."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from cms.core.ids import new
from cms.models import VoiceAgent, VoiceSession
from cms.models_agent import AgentToolCall
from cms.seed import seed_voice_platform
from cms.services.conversation_store import ConversationStore
from cms.services.verification import VerificationService

DOB = date(1990, 4, 12)


@pytest.fixture()
def acct(session, account):
    """The standard test account, given a date of birth (card 4242, mobile 9999999999)."""
    account["customer"].customer_dob = DOB
    seed_voice_platform(session)
    session.flush()
    return account


def _call(session, acct, *, started=None) -> VoiceSession:
    agent = session.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == "coordinator"))
    vs = VoiceSession(
        voice_session_id=new("voice_session"), agent_id=agent.voice_agent_id,
        customer_id=acct["customer"].customer_id, account_id=acct["account"].account_id,
        channel="CHAT", direction="INBOUND",
        started_at=started or datetime.now(timezone.utc), session_status="ACTIVE")
    session.add(vs)
    session.flush()
    return vs


def _aid(acct) -> str:
    return acct["account"].account_id


def test_dob_and_card_last_four_verify_the_caller(session, acct):
    vs = _call(session, acct)
    svc = VerificationService(session)
    out = svc.attempt(vs.voice_session_id, _aid(acct), dob="1990-04-12", card_last4="4242")
    assert out == {"verified": True, "locked": False, "method": "DOB+CARD_LAST4"}
    assert svc.is_verified(vs.voice_session_id, _aid(acct))


def test_dob_and_mobile_last_four_also_verify(session, acct):
    vs = _call(session, acct)
    out = VerificationService(session).attempt(
        vs.voice_session_id, _aid(acct), dob=DOB, mobile_last4="9999")
    assert out["verified"] is True and out["method"] == "DOB+MOBILE_LAST4"


@pytest.mark.parametrize("dob,card,mobile", [
    ("1991-04-12", "4242", None),        # wrong DOB
    ("1990-04-12", "0000", None),        # wrong card digits
    ("1990-04-12", None, "0000"),        # wrong mobile digits
    ("not a date", None, None),          # one wrong detail alone
    ("not a date", "4242", None),        # a right detail does not rescue a wrong one
    (None, None, None),                  # nothing given
])
def test_any_mismatch_fails_without_saying_which_part(session, acct, dob, card, mobile):
    vs = _call(session, acct)
    out = VerificationService(session).attempt(
        vs.voice_session_id, _aid(acct), dob=dob, card_last4=card, mobile_last4=mobile)
    assert out == {"verified": False, "locked": False, "attempts_left": 2}


def test_three_failures_lock_the_session_even_for_correct_details(session, acct):
    vs = _call(session, acct)
    svc = VerificationService(session)
    left = [svc.attempt(vs.voice_session_id, _aid(acct), dob="2000-01-01",
                        card_last4="4242")["attempts_left"] for _ in range(3)]
    assert left == [2, 1, 0]
    assert vs.verification_locked_at is not None
    again = svc.attempt(vs.voice_session_id, _aid(acct), dob="1990-04-12", card_last4="4242")
    assert again["verified"] is False and again["locked"] is True
    assert not svc.is_verified(vs.voice_session_id, _aid(acct))


def test_verification_is_scoped_to_one_account(session, acct):
    vs = _call(session, acct)
    svc = VerificationService(session)
    svc.attempt(vs.voice_session_id, _aid(acct), dob=DOB, card_last4="4242")
    assert svc.is_verified(vs.voice_session_id, _aid(acct))
    assert not svc.is_verified(vs.voice_session_id, "acc_someone_else")
    out = svc.attempt(vs.voice_session_id, "acc_someone_else", dob=DOB, card_last4="4242")
    assert out["error"] == "ACCOUNT_MISMATCH" and out["verified"] is False


def test_verification_is_never_carried_to_another_session(session, acct):
    first, second = _call(session, acct), _call(session, acct)
    svc = VerificationService(session)
    svc.attempt(first.voice_session_id, _aid(acct), dob=DOB, card_last4="4242")
    assert svc.is_verified(first.voice_session_id, _aid(acct))
    assert not svc.is_verified(second.voice_session_id, _aid(acct))


def test_five_failures_on_one_account_trigger_a_cooldown_across_sessions(session, acct):
    svc = VerificationService(session)
    for _ in range(2):                              # 2 sessions x 3 failures >= 5
        vs = _call(session, acct)
        for _ in range(3):
            svc.attempt(vs.voice_session_id, _aid(acct), dob="2000-01-01", card_last4="4242")
    fresh = _call(session, acct)
    out = svc.attempt(fresh.voice_session_id, _aid(acct), dob="1990-04-12", card_last4="4242")
    assert out["verified"] is False and out["locked"] is True and out["reason"] == "COOLDOWN"


def test_old_failures_do_not_count_toward_the_cooldown(session, acct):
    svc = VerificationService(session)
    vs = _call(session, acct)
    for _ in range(3):
        svc.attempt(vs.voice_session_id, _aid(acct), dob="2000-01-01", card_last4="4242")
    session.query(AgentToolCall).update(
        {AgentToolCall.started_at: datetime.now(timezone.utc) - timedelta(hours=30)})
    session.flush()
    fresh = _call(session, acct)
    assert svc.attempt(fresh.voice_session_id, _aid(acct), dob=DOB, card_last4="4242")["verified"]


def test_verification_expires_after_a_long_gap_but_survives_a_short_one(session, acct):
    vs = _call(session, acct)
    svc = VerificationService(session)
    svc.attempt(vs.voice_session_id, _aid(acct), dob=DOB, card_last4="4242")
    verified_at = vs.verified_at.replace(tzinfo=timezone.utc)

    assert svc.resume(vs.voice_session_id, now=verified_at + timedelta(minutes=2)) is True
    assert svc.is_verified(vs.voice_session_id, _aid(acct))

    assert svc.resume(vs.voice_session_id, now=verified_at + timedelta(minutes=6)) is False
    assert not svc.is_verified(vs.voice_session_id, _aid(acct))


def test_a_new_turn_keeps_verification_alive(session, acct):
    vs = _call(session, acct)
    svc = VerificationService(session)
    svc.attempt(vs.voice_session_id, _aid(acct), dob=DOB, card_last4="4242")
    turn = ConversationStore(session).append_turn(vs.voice_session_id, "CUSTOMER", "hello")
    turn.spoken_at = datetime.now(timezone.utc) + timedelta(minutes=10)
    session.flush()          # autoflush is off in this app
    assert svc.resume(vs.voice_session_id,
                      now=turn.spoken_at + timedelta(minutes=2)) is True


def test_credentials_are_never_stored_anywhere(session, acct):
    vs = _call(session, acct)
    VerificationService(session).attempt(
        vs.voice_session_id, _aid(acct), dob="1990-04-12", card_last4="4242",
        mobile_last4="9999")
    VerificationService(session).attempt(
        vs.voice_session_id, _aid(acct), dob="1985-01-01", card_last4="1111")
    rows = list(session.scalars(select(AgentToolCall).where(
        AgentToolCall.session_id == vs.voice_session_id)))
    assert len(rows) == 2 and {r.status for r in rows} == {"OK", "DENIED"}
    blob = json.dumps([[r.arguments, r.result] for r in rows])
    for secret in ("1990", "1985", "4242", "1111", "9999", "04-12"):
        assert secret not in blob
    assert all(r.arguments is None for r in rows)      # omitted, not masked


def test_a_simulated_account_can_be_given_a_dob_so_a_persona_can_verify(client):
    """The test personas are simulator accounts; without a DOB they could never verify."""
    from cms.core.db import session_scope
    from cms.models import Account, Card, Customer
    from cms.seed import PROGRAM_CC

    clients = client.get("/api/cms/v1/clients").json()["items"]
    sim = client.post("/api/cms/v1/simulations", json={
        "client_id": clients[0]["client_id"], "simulation_name": "Verify book",
        "start_date": "2026-10-20"}).json()
    created = client.post(f"/api/cms/v1/simulations/{sim['simulation_id']}/accounts", json={
        "program_id": PROGRAM_CC, "customer_name": "Sim Verify",
        "mobile": "9810000042", "dob": "1988-03-09"}).json()

    with session_scope() as db:
        seed_voice_platform(db)
        account = db.get(Account, created["account_id"])
        customer = db.get(Customer, account.customer_id)
        card = db.scalar(select(Card).where(Card.account_id == account.account_id))
        assert customer.customer_dob == date(1988, 3, 9)
        vs = _call(db, {"customer": customer, "account": account})
        out = VerificationService(db).attempt(
            vs.voice_session_id, account.account_id, dob="1988-03-09",
            card_last4=card.card_last_four_digits)
        assert out["verified"] is True


# ---- product decision PD-02: any ONE of the date of birth, the father's name, the card's last four ----
@pytest.mark.parametrize("given,method", [
    ({"dob": "1990-04-12"}, "DOB"),
    ({"card_last4": "4242"}, "CARD_LAST4"),
    ({"father_name": "rajesh"}, "FATHER_NAME"),            # a first name, any case
    ({"father_name": "Rajesh Mehta"}, "FATHER_NAME"),
    ({"dob": "1990-04-12", "father_name": "Rajesh Mehta"}, "DOB+FATHER_NAME"),
])
def test_any_one_identifying_detail_verifies_the_caller(session, acct, given, method):
    acct["customer"].customer_father_name = "Rajesh Mehta"
    session.flush()
    vs = _call(session, acct)
    out = VerificationService(session).attempt(vs.voice_session_id, _aid(acct), **given)
    assert out == {"verified": True, "locked": False, "method": method}


@pytest.mark.parametrize("given", [
    {"father_name": "Suresh"},                      # a name that is not the father's
    {"father_name": "Rajesh Gupta"},                # one wrong word
    {"dob": "1990-04-12", "father_name": "Suresh"},  # a right detail does not rescue a wrong one
    {"father_name": "R"},                           # too short to mean anything
])
def test_a_wrong_father_name_fails_and_counts_as_an_attempt(session, acct, given):
    acct["customer"].customer_father_name = "Rajesh Mehta"
    session.flush()
    vs = _call(session, acct)
    out = VerificationService(session).attempt(vs.voice_session_id, _aid(acct), **given)
    assert out == {"verified": False, "locked": False, "attempts_left": 2}


def test_no_father_name_on_file_never_matches(session, acct):
    acct["customer"].customer_father_name = None
    session.flush()
    vs = _call(session, acct)
    out = VerificationService(session).attempt(vs.voice_session_id, _aid(acct), father_name="Rajesh")
    assert out["verified"] is False
