"""Card blocks without policy, loan policy, e-mail OTP, fraud alerts, card
activation, offers, care signals and agent confidence."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from cms.core.errors import ApiError
from cms.models import (
    AccountLimits,
    Card,
    CommunicationLog,
    CustomerSignal,
    Offer,
    OtpChallenge,
    OutboundCampaignTask,
    Policy,
    VoiceSession,
)
from cms.seed import PROGRAM_CC, PROGRAM_CL

API = "/api/cms/v1"
H = {"X-Actor": "admin"}


def _spend(session, account_id, amount, merchant="Croma", mcc="5732"):
    from cms.services.authorisations import AuthorisationService, SettlementService

    auth = AuthorisationService(session).authorise(
        account_id=account_id, amount_paise=amount, merchant_name=merchant, mcc=mcc)
    SettlementService(session).settle(auth.authorisation_id)
    return auth


# ---- card blocks need no policy; loans follow theirs -------------------------

def test_card_block_skips_policy_lookup(account, session, monkeypatch, outbound_agent):
    from agents import tools
    from cms.services.sr_policy import POLICY_FREE_CODES

    assert {"CARD_BLOCK", "TEMP_CARD_BLOCK_UNBLOCK"} <= POLICY_FREE_CODES

    def boom(*a, **k):
        raise AssertionError("card blocks must not look up a policy")

    monkeypatch.setattr(tools.DEFAULT_GATEWAY, "evaluate_sr_policy", boom)
    session.commit()
    acc = account["account"].account_id
    res = tools.log_service_request(
        acc, "CARD_BLOCK", "Lost my card",
        parameters_json=f'{{"card_id": "{account["card"].card_id}", "mode": "TEMPORARY"}}')
    assert res["ok"] is True, res


def test_loan_quote_refused_without_a_conversion_policy(client, account, session):
    acc = account["account"].account_id
    entry = _spend(session, acc, 900_000)
    for pol in session.scalars(select(Policy).where(
            Policy.program_id == PROGRAM_CC,
            Policy.policy_code == "SR_PERMISSIBLE_LOAN_CONVERSION")):
        session.delete(pol)
    session.commit()
    from cms.models import LedgerEntry

    entry_id = session.scalar(select(LedgerEntry.entry_id).where(
        LedgerEntry.account_id == acc, LedgerEntry.ledger_code == "PRINCIPAL"))
    r = client.post(f"{API}/accounts/{acc}/loans/quotes", headers=H,
                    json={"entry_ids": [entry_id], "tenure_months": 6})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "POLICY_NOT_CONFIGURED"
    assert entry


def test_credit_line_has_no_loan_policies(db_ready, session):
    codes = set(session.scalars(select(Policy.policy_code).where(
        Policy.program_id == PROGRAM_CL)))
    assert "SR_PERMISSIBLE_LOAN_CONVERSION" not in codes
    assert "OFFER_PERSONAL_LOAN" not in codes
    assert "OFFER_CREDIT_LIMIT_INCREASE" in codes


# ---- e-mail change OTP -------------------------------------------------------

def _send(client, acc, email="new.me@example.com"):
    r = client.post(f"{API}/accounts/{acc}/otp/email-change", headers=H, json={"email": email})
    assert r.status_code == 201, r.text
    return r.json()


def test_email_change_needs_a_verified_code(client, account, session):
    session.commit()
    acc = account["account"].account_id
    r = client.post(f"{API}/accounts/{acc}/service-requests", headers=H, json={
        "catalogue_code": "EMAIL_ADDRESS_CHANGE", "parameters": {"email": "x@example.com"}})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "OTP_REQUIRED"

    otp = _send(client, acc)
    assert otp["sent_to"].endswith("9999") and "dev_code" in otp
    # A code issued for one address cannot approve another.
    r = client.post(f"{API}/accounts/{acc}/otp/email-change/verify", headers=H, json={
        "challenge_id": otp["challenge_id"], "code": otp["dev_code"], "email": "other@example.com"})
    assert r.json()["error"]["code"] == "OTP_MISMATCH"
    ok = client.post(f"{API}/accounts/{acc}/otp/email-change/verify", headers=H, json={
        "challenge_id": otp["challenge_id"], "code": otp["dev_code"], "email": "New.Me@example.com"})
    assert ok.status_code == 200 and ok.json()["verified"]
    r = client.post(f"{API}/accounts/{acc}/service-requests", headers=H, json={
        "catalogue_code": "EMAIL_ADDRESS_CHANGE",
        "parameters": {"email": "new.me@example.com", "otp_challenge_id": otp["challenge_id"],
                       "otp_code": otp["dev_code"]}})
    assert r.status_code == 201, r.text
    body = r.json()
    params = (body.get("request") or body).get("parameters") or {}
    assert "otp_code" not in params  # never stored
    # The same code cannot be used twice.
    again = client.post(f"{API}/accounts/{acc}/service-requests", headers=H, json={
        "catalogue_code": "EMAIL_ADDRESS_CHANGE",
        "parameters": {"email": "new.me@example.com", "otp_challenge_id": otp["challenge_id"]}})
    assert again.json()["error"]["code"] == "OTP_USED"
    session.expire_all()
    assert session.scalar(select(CommunicationLog)) is None  # OTPs are not statement e-mails


def test_wrong_codes_are_counted_and_lock(client, account, session):
    session.commit()
    acc = account["account"].account_id
    otp = _send(client, acc)
    wrong = "000000" if otp["dev_code"] != "000000" else "111111"
    codes = []
    for _ in range(5):
        r = client.post(f"{API}/accounts/{acc}/otp/email-change/verify", headers=H, json={
            "challenge_id": otp["challenge_id"], "code": wrong, "email": "new.me@example.com"})
        assert r.status_code == 422
        codes.append(r.json()["error"]["code"])
    assert codes[:4] == ["OTP_WRONG_CODE"] * 4 and codes[4] == "OTP_LOCKED"
    session.expire_all()
    row = session.get(OtpChallenge, otp["challenge_id"])
    assert row.attempts == 5 and row.status == "LOCKED"  # survived the 422 rollbacks
    r = client.post(f"{API}/accounts/{acc}/otp/email-change/verify", headers=H, json={
        "challenge_id": otp["challenge_id"], "code": otp["dev_code"], "email": "new.me@example.com"})
    assert r.json()["error"]["code"] == "OTP_LOCKED"


def test_otp_sends_are_rate_limited(client, account, session):
    session.commit()
    acc = account["account"].account_id
    for i in range(3):
        _send(client, acc, f"n{i}@example.com")
    r = client.post(f"{API}/accounts/{acc}/otp/email-change", headers=H,
                    json={"email": "n9@example.com"})
    assert r.status_code == 429 and r.json()["error"]["code"] == "OTP_RATE_LIMITED"


# ---- fraud alert -------------------------------------------------------------

def test_out_of_character_spend_queues_a_fraud_call(account, session):
    acc = account["account"].account_id
    for amt in (200_000, 250_000, 180_000):
        _spend(session, acc, amt, "Swiggy", "5812")
    small = _spend(session, acc, 300_000, "Amazon")
    big = _spend(session, acc, 4_000_000, "Unknown Electronics")
    tasks = {t.reference_id: t for t in session.scalars(select(OutboundCampaignTask).where(
        OutboundCampaignTask.campaign_type == "FRAUD_ALERT"))}
    assert small.authorisation_id not in tasks
    assert big.authorisation_id in tasks
    assert "usual spend" in tasks[big.authorisation_id].trigger_reason


def test_reporting_fraud_blocks_the_card_and_logs_a_complaint(account, session):
    from cms.services.outreach import OutreachService

    acc = account["account"].account_id
    card = account["card"]
    from cms.services.authorisations import AuthorisationService

    auth = AuthorisationService(session).authorise(
        account_id=acc, amount_paise=7_000_000, card_id=card.card_id, merchant_name="Casino",
        mcc="7995")
    task = session.scalar(select(OutboundCampaignTask).where(
        OutboundCampaignTask.reference_id == auth.authorisation_id))
    assert task is not None
    out = OutreachService(session).report_fraud(task.task_id, actor="test")
    assert out["status"] == "FRAUD_REPORTED" and out["card_block_request_id"] and out["complaint_id"]
    from cms.models import AppliedBlockCode, BlockCode

    aliases = set(session.scalars(select(BlockCode.block_code_alias_name).join(
        AppliedBlockCode, AppliedBlockCode.block_code_id == BlockCode.block_code_id).where(
        AppliedBlockCode.card_id == card.card_id)))
    assert "CARD_FRAUD_BLOCK" in aliases
    with pytest.raises(ApiError):
        OutreachService(session).confirm_genuine(task.task_id, actor="test")


def test_fraud_policy_validation():
    from cms.core.errors import ValidationFailed
    from cms.services.policy import validate_rules

    with pytest.raises(ValidationFailed):
        validate_rules("CAMPAIGN", {"campaign_type": "FRAUD_ALERT", "min_amount_paise": 0})
    validate_rules("CAMPAIGN", {"campaign_type": "FRAUD_ALERT", "min_amount_paise": 100000,
                                "multiple_of_average": 4})


# ---- card activation ---------------------------------------------------------

def test_unactivated_card_gets_a_call_and_can_be_activated(client):
    from cms.core.db import session_scope
    from cms.models import Client, Program
    from cms.seed import seed_scenarios
    from cms.services.outreach import OutreachService

    with session_scope() as s:
        demo = seed_scenarios(s, {"client": s.scalar(select(Client)),
                                  "cc": s.get(Program, PROGRAM_CC),
                                  "cl": s.get(Program, PROGRAM_CL)})
    with session_scope() as s:
        task = s.scalar(select(OutboundCampaignTask).where(
            OutboundCampaignTask.campaign_type == "CARD_ACTIVATION"))
        assert task and task.reference_id == demo["card_unactivated"]
        assert not OutreachService(s).run_card_activation(as_of=date.today())  # no duplicate
        task_id = task.task_id
    r = client.post(f"{API}/unhold/campaigns/tasks/{task_id}/call", headers=H, json={})
    assert r.json()["error"]["code"] == "RESPONSE_REQUIRED"
    r = client.post(f"{API}/unhold/campaigns/tasks/{task_id}/call", headers=H,
                    json={"customer_response": "Yes I got it, please activate it"})
    assert r.status_code == 200, r.text
    assert r.json()["task"]["status"] == "CARD_ACTIVATED"
    assert "confidence" in r.json()["agent_turn"]
    with session_scope() as s:
        assert s.get(Card, demo["card_unactivated"]).card_status == "ACTIVATED"


# ---- offers ------------------------------------------------------------------

def test_offers_need_a_policy(client, db_ready):
    r = client.post(f"{API}/offers/generate", headers=H,
                    json={"program_id": PROGRAM_CL, "offer_type": "PERSONAL_LOAN"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "OFFER_POLICY_MISSING"
    types = client.get(f"{API}/offers/types", headers=H).json()["items"]
    assert {(t["program_id"], t["offer_type"]) for t in types} >= {
        (PROGRAM_CC, "CREDIT_LIMIT_INCREASE"), (PROGRAM_CC, "EMI_CONVERSION"),
        (PROGRAM_CC, "PERSONAL_LOAN"), (PROGRAM_CL, "CREDIT_LIMIT_INCREASE")}


def test_limit_offer_generate_call_and_accept(client, account, session):
    session.commit()
    acc = account["account"].account_id
    r = client.post(f"{API}/offers/generate", headers=H,
                    json={"program_id": PROGRAM_CC, "offer_type": "CREDIT_LIMIT_INCREASE"})
    assert r.status_code == 201, r.text
    gen = r.json()
    mine = [o for o in gen["offers"] if o["account_id"] == acc]
    assert mine and mine[0]["amount_paise"] == 2_500_000  # 25% of 1 lakh
    # Generating again does not duplicate an open offer.
    again = client.post(f"{API}/offers/generate", headers=H,
                        json={"program_id": PROGRAM_CC, "offer_type": "CREDIT_LIMIT_INCREASE"})
    assert again.json()["skipped"].get("Already has an open offer", 0) >= 1
    camp = client.post(f"{API}/offers/campaign", headers=H, json={"batch_id": gen["batch_id"]})
    assert camp.status_code == 201 and camp.json()["queued"] == gen["created"]
    task_id = client.get(f"{API}/offers?account_id={acc}", headers=H).json()["items"][0]["task_id"]
    r = client.post(f"{API}/unhold/campaigns/tasks/{task_id}/call", headers=H,
                    json={"customer_response": "Yes please, go ahead"})
    assert r.status_code == 200, r.text
    assert r.json()["task"]["status"] == "OFFER_ACCEPTED"
    session.expire_all()
    lim = session.scalar(select(AccountLimits).where(AccountLimits.account_id == acc))
    assert lim.account_allocated_limit == 12_500_000
    offer = session.scalar(select(Offer).where(Offer.account_id == acc))
    assert offer.status == "ACCEPTED" and offer.decided_via == "VOICE"


def test_emi_and_personal_loan_offers_book_loans(client, account, session):
    from cms.models import Customer, Loan
    from cms.seed import PROGRAM_PL
    from cms.services.offers import OfferService

    acc = account["account"].account_id
    _spend(session, acc, 900_000, "Croma")
    svc = OfferService(session)
    emi = svc.generate(PROGRAM_CC, "EMI_CONVERSION", actor="test", account_ids=[acc])
    assert emi["created"] == 1
    out = svc.accept(emi["offers"][0]["offer_id"], actor="test", tenure_months=9)
    assert out["result"]["loan_id"]
    pl = svc.generate(PROGRAM_CC, "PERSONAL_LOAN", actor="test", account_ids=[acc])
    assert pl["created"] == 1, pl
    res = svc.accept(pl["offers"][0]["offer_id"], actor="test")["result"]
    loan = session.get(Loan, res["loan_id"])
    assert loan.program_id == PROGRAM_PL
    rel = account["customer"].relationship_id
    assert session.scalar(select(Customer).where(Customer.relationship_id == rel,
                                                 Customer.program_id == PROGRAM_PL))


def test_offers_skip_customers_who_need_care(account, session):
    from cms.services.offers import OfferService
    from cms.services.signals import SignalService

    acc = account["account"].account_id
    SignalService(session).raise_signal(acc, "BEREAVEMENT", severity="HIGH", actor="test")
    res = OfferService(session).generate(PROGRAM_CC, "CREDIT_LIMIT_INCREASE", actor="test",
                                         account_ids=[acc])
    assert res["created"] == 0 and res["skipped"] == {"Customer needs care": 1}


def test_offer_policy_validation():
    from cms.core.errors import ValidationFailed
    from cms.services.policy import validate_rules

    with pytest.raises(ValidationFailed):
        validate_rules("OFFER", {"offer_type": "CREDIT_LIMIT_INCREASE", "validity_days": 30})
    with pytest.raises(ValidationFailed):
        validate_rules("OFFER", {"offer_type": "PERSONAL_LOAN", "validity_days": 30,
                                 "target_program_code": "PL_STD", "min_amount_paise": 10,
                                 "max_amount_paise": 5, "tenure_months": 12})


# ---- care signals and confidence -------------------------------------------------

def test_signal_detection_and_scores():
    from agents.guardrails import detect_signals, score_utterance

    kinds = {s.signal_type for s in detect_signals("My husband passed away last month")}
    assert kinds == {"BEREAVEMENT"}
    assert {s.signal_type for s in detect_signals("I lost my job and can't afford this")} \
        == {"HARDSHIP"}
    assert not detect_signals("I lost my card yesterday")
    assert score_utterance("Please block my card, I lost it").pct >= 90
    assert score_utterance("umm not sure, maybe").low
    assert score_utterance("??? !!").low


def test_bereavement_hands_the_call_to_a_person(client, voice_world, scripted_engine, session):
    acc = voice_world.acc
    r = client.post(f"{API}/unhold/chat", headers=H, json={
        "account_id": acc, "message": "My wife passed away and I need help with her card"})
    assert r.status_code == 200, r.text
    turn = r.json()
    assert turn["engine"] == "care_handoff"
    assert turn["confidence"]["escalated"] is True
    # no model and no account tool ran; the hand-off is the one traced call
    assert scripted_engine.calls == []
    assert [t["tool"] for t in turn["tool_traces"]] == ["handoff_to_human"]
    assert turn["state"] == "ESCALATED"
    session.expire_all()
    sig = session.scalar(select(CustomerSignal).where(CustomerSignal.account_id == acc))
    assert sig.signal_type == "BEREAVEMENT" and sig.status == "ACTIVE"
    vs = session.get(VoiceSession, turn["session_id"])
    assert vs.escalated and vs.care_flag == "BEREAVEMENT" and vs.state == "ESCALATED"
    assert vs.session_status == "ESCALATED"
    # one hand-off, recorded once (the care stop and the confidence step do not both log it)
    escalations = [a for a in turn["logged_actions"] if a["action_type"] == "ESCALATION"]
    assert len(escalations) == 1 and "bereavement" in escalations[0]["description"].lower()
    # Signals are listed and can be closed by staff.
    items = client.get(f"{API}/accounts/{acc}/signals", headers=H).json()["items"]
    done = client.post(f"{API}/signals/{items[0]['signal_id']}/resolve", headers=H,
                       json={"note": "Spoke to the family"})
    assert done.status_code == 200 and done.json()["status"] == "RESOLVED"
    # the call is over for the automation: a further turn is answered with a fixed line
    again = client.post(f"{API}/unhold/chat", headers=H, json={
        "account_id": acc, "message": "hello?", "session_id": turn["session_id"]}).json()
    assert again["state"] == "ESCALATED" and scripted_engine.calls == []


def test_guard_refuses_changes_but_allows_protection(account, session, outbound_agent):
    """The outbound agents run in legacy mode: the turn guard reaches the tools through
    CURRENT_TURN_GUARD, and the checkpoint refuses a change but lets protection through."""
    from agents import tools

    session.commit()
    acc = account["account"].account_id
    tok_acc = tools.CURRENT_ACCOUNT_ID.set(acc)
    tok = tools.CURRENT_TURN_GUARD.set("CUSTOMER_NEEDS_CARE")
    try:
        sale = tools.log_service_request(acc, "LIMIT_INCREASE", "more limit",
                                         requested_amount_paise=20_000_000)
        assert sale["error"] == "CUSTOMER_NEEDS_CARE"
        block = tools.log_service_request(
            acc, "CARD_BLOCK", "lost card",
            parameters_json=f'{{"card_id": "{account["card"].card_id}"}}')
        assert block["ok"] is True, block
        tools.CURRENT_TURN_GUARD.set("LOW_CONFIDENCE")
        assert tools.send_email_change_otp(acc, "a@b.co")["error"] == "LOW_CONFIDENCE"
    finally:
        tools.CURRENT_TURN_GUARD.reset(tok)
        tools.CURRENT_ACCOUNT_ID.reset(tok_acc)


def test_two_unclear_turns_escalate(client, voice_world, scripted_engine):
    """Unclear turns still run the model (nothing is refused for being unclear except a
    change); two in a row hand the call to a person."""
    from cms.tests.harness_support import coord

    acc = voice_world.acc
    scripted_engine.add(coord(intents=["CLARIFY"], reply="Sorry, could you say that again?"))
    first = client.post(f"{API}/unhold/chat", headers=H,
                        json={"account_id": acc, "message": "umm not sure"}).json()
    assert first["confidence"]["low"] and not first["confidence"]["escalated"]
    assert first["state"] == "LISTENING"
    scripted_engine.add(coord(intents=["CLARIFY"], reply="Could you tell me a bit more?"))
    second = client.post(f"{API}/unhold/chat", headers=H, json={
        "account_id": acc, "message": "maybe, I don't know", "session_id": first["session_id"]})
    body = second.json()
    assert body["confidence"]["escalated"] is True and body["confidence"]["low_turns_in_a_row"] == 2
    assert body["state"] == "ESCALATED"
    assert body["reply"].startswith("Could you tell me a bit more?")
    assert "colleague" in body["reply"]                     # the caller is told it is handed over


def test_collections_skip_customers_who_need_care(account, session):
    from cms.services.campaigns import CampaignService

    held = CampaignService(session)._care_held([account["customer"].customer_id])
    assert held == set()
    from cms.services.signals import SignalService

    SignalService(session).raise_signal(account["account"].account_id, "HARDSHIP", actor="t")
    assert CampaignService(session)._care_held([account["customer"].customer_id])


# ---- access --------------------------------------------------------------------

@pytest.fixture()
def rbac_client(monkeypatch, db_ready):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    import app as application

    stub = SimpleNamespace(actor_secret=None, enforce_rbac=True, expose_docs=True,
                           allowed_origins=["*"], app_name="test", environment="test",
                           default_currency="INR")
    monkeypatch.setattr("cms.core.security.settings", stub)
    return TestClient(application.app)


def test_support_agents_can_view_but_not_generate_offers(rbac_client):
    r = rbac_client.post(f"{API}/offers/generate", headers={"X-Actor": "crm.agent"},
                         json={"program_id": PROGRAM_CC, "offer_type": "CREDIT_LIMIT_INCREASE"})
    assert r.status_code == 403
    r = rbac_client.post(f"{API}/offers/generate", headers={"X-Actor": "ops.approver"},
                         json={"program_id": PROGRAM_CC, "offer_type": "CREDIT_LIMIT_INCREASE"})
    assert r.status_code == 201, r.text


# ---- review fixes ------------------------------------------------------------------

def test_policy_values_of_the_wrong_type_are_refused_not_crashed():
    from cms.core.errors import ValidationFailed
    from cms.services.policy import validate_rules

    for category, rules in [
            ("OFFER", {"offer_type": "CREDIT_LIMIT_INCREASE", "validity_days": "x"}),
            ("OFFER", {"offer_type": "EMI_CONVERSION", "validity_days": 5,
                       "tenure_months": ["a"], "min_txn_amount_paise": 500000}),
            ("CAMPAIGN", {"campaign_type": "FRAUD_ALERT", "min_amount_paise": "lots"}),
            ("WAIVER", {"max_amount_paise": "z"})]:
        with pytest.raises(ValidationFailed):
            validate_rules(category, rules)


def test_accepting_a_limit_offer_adds_to_todays_limit(account, session):
    from cms.services.offers import OfferService

    acc = account["account"].account_id
    svc = OfferService(session)
    offer = svc.generate(PROGRAM_CC, "CREDIT_LIMIT_INCREASE", actor="test",
                         account_ids=[acc])["offers"][0]
    lim = session.scalar(select(AccountLimits).where(AccountLimits.account_id == acc))
    lim.account_allocated_limit = 20_000_000  # raised elsewhere after the offer
    session.flush()
    svc.accept(offer["offer_id"], actor="test")
    session.expire_all()
    lim = session.scalar(select(AccountLimits).where(AccountLimits.account_id == acc))
    assert lim.account_allocated_limit == 20_000_000 + offer["amount_paise"]


def test_a_care_signal_covers_every_product_of_the_person(account, session):
    from cms.services.accounts import AccountService
    from cms.services.customers import CustomerService
    from cms.services.signals import SignalService

    rel = account["relationship"].relationship_id
    other = CustomerService(session).open_customer(
        relationship_id=rel, program_id=PROGRAM_CL, first_name="Test", last_name="User",
        mobile="9999999999")
    cl = AccountService(session).create(customer_id=other.customer_id, program_id=PROGRAM_CL,
                                        allocated_limit_paise=5_000_000)
    svc = SignalService(session)
    svc.raise_signal(account["account"].account_id, "BEREAVEMENT", actor="test")
    assert [s.signal_type for s in svc.active_for_account(cl.account_id)] == ["BEREAVEMENT"]
    assert other.customer_id in svc.customers_with_active_signal([other.customer_id])
    # Raising the same type from the other product does not open a second signal.
    svc.raise_signal(cl.account_id, "BEREAVEMENT", severity="HIGH", actor="test")
    assert len(svc.list_for_account(cl.account_id)) == 1


def test_single_offer_endpoint(client, account, session):
    session.commit()
    acc = account["account"].account_id
    gen = client.post(f"{API}/offers/generate", headers=H, json={
        "program_id": PROGRAM_CC, "offer_type": "CREDIT_LIMIT_INCREASE",
        "account_ids": [acc]}).json()
    oid = gen["offers"][0]["offer_id"]
    r = client.get(f"{API}/offers/{oid}", headers=H)
    assert r.status_code == 200 and r.json()["offer_id"] == oid
    assert client.get(f"{API}/offers/ofr_missing", headers=H).status_code == 404
