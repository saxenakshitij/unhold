"""Queries over offers, outbound calls, fee waivers, interest, promises to pay,
settlements, limit changes and consents."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from cms.core.ids import new
from cms.models import (
    AccountLimitAudit,
    CustomerConsent,
    FinancialCharge,
    OutboundCampaignTask,
)
from cms.seed import PROGRAM_CC
from cms.services.queries import QueryService

API = "/api/cms/v1"
H = {"X-Actor": "admin"}
NEW_QUERIES = ("PRE_APPROVED_OFFERS", "CALL_VERIFICATION", "FEE_WAIVER_ELIGIBILITY",
               "INTEREST_CHARGE_EXPLANATION", "PROMISE_TO_PAY_STATUS", "SETTLEMENT_STATUS",
               "LIMIT_CHANGE_HISTORY", "CONSENTS_ON_FILE")


def _spend(session, account_id, amount):
    from cms.services.authorisations import AuthorisationService, SettlementService

    auth = AuthorisationService(session).authorise(
        account_id=account_id, amount_paise=amount, merchant_name="Croma", mcc="5732")
    SettlementService(session).settle(auth.authorisation_id)


def _ask(session, account_id, code):
    return QueryService(session).answer(account_id, code)["result"]


def test_every_new_query_answers_an_empty_account_over_the_api(client, account, session):
    session.commit()
    acc = account["account"].account_id
    for code in NEW_QUERIES:
        r = client.post(f"{API}/accounts/{acc}/queries", headers=H, json={"query_code": code})
        assert r.status_code == 201, (code, r.text)
        assert r.json()["service_request_id"]


def test_offers_query_lists_open_offers_and_holds_them_for_care(account, session):
    from cms.services.offers import OfferService
    from cms.services.signals import SignalService

    acc = account["account"].account_id
    OfferService(session).generate(PROGRAM_CC, "CREDIT_LIMIT_INCREASE", actor="t",
                                   account_ids=[acc])
    res = _ask(session, acc, "PRE_APPROVED_OFFERS")
    assert res["count"] == 1 and res["offers"][0]["type"] == "CREDIT_LIMIT_INCREASE"
    SignalService(session).raise_signal(acc, "BEREAVEMENT", actor="t")
    held = _ask(session, acc, "PRE_APPROVED_OFFERS")
    assert held["on_hold"] and held["offers"] == []


def test_call_verification_counts_only_calls_that_were_placed(account, session):
    acc = account["account"]

    def task(campaign, status):
        session.add(OutboundCampaignTask(
            task_id=new("campaign_task"), program_id=acc.program_id,
            account_id=acc.account_id, customer_id=acc.customer_id,
            campaign_type=campaign, policy_code="X", trigger_reason="t", status=status,
            scheduled_for=date.today()))
        session.flush()

    task("PRE_DUE_REMINDER", "QUEUED")
    task("OFFER_INTIMATION", "EXPIRED")
    assert _ask(session, acc.account_id, "CALL_VERIFICATION")["called_recently"] is False
    task("FRAUD_ALERT", "CONFIRMED_GENUINE")
    res = _ask(session, acc.account_id, "CALL_VERIFICATION")
    assert res["called_recently"] and [c["campaign_type"] for c in res["calls"]] == ["FRAUD_ALERT"]
    assert "OTP" in res["safety"]


def test_fee_waiver_eligibility_says_how_much_more_to_spend(account, session):
    acc = account["account"].account_id
    res = _ask(session, acc, "FEE_WAIVER_ELIGIBILITY")
    annual = next(f for f in res["fees"] if f["fee_code"] == "ANNUAL_MEMBERSHIP_FEE")
    assert annual["eligible"] is False and annual["still_to_spend_paise"] > 0
    _spend(session, acc, annual["still_to_spend_paise"])
    after = next(f for f in _ask(session, acc, "FEE_WAIVER_ELIGIBILITY")["fees"]
                 if f["fee_code"] == "ANNUAL_MEMBERSHIP_FEE")
    assert after["still_to_spend_paise"] == 0


def test_interest_explanation_splits_charged_and_accruing(account, session):
    acc = account["account"].account_id
    today = date.today()
    for i in range(3):
        session.add(FinancialCharge(
            financial_charge_id=new("finance_charge"), account_id=acc,
            accrual_date=today - timedelta(days=10 + i), basis_paise=1_000_000, rate_bp=3600,
            amount_paise=986, charge_state="LIQUIDATED", liquidated_on=today - timedelta(days=5)))
    session.add(FinancialCharge(
        financial_charge_id=new("finance_charge"), account_id=acc, accrual_date=today,
        basis_paise=2_000_000, rate_bp=3600, amount_paise=1972, charge_state="ACCRUED"))
    session.flush()
    res = _ask(session, acc, "INTEREST_CHARGE_EXPLANATION")
    assert res["last_interest_charged"]["days"] == 3
    assert res["last_interest_charged"]["interest_paise"] == 2958
    assert res["last_interest_charged"]["rate_pct_annual"] == 36.0
    assert res["interest_accruing_now"]["average_balance_paise"] == 2_000_000


def test_promises_from_collections_and_calls_are_both_listed(account, session):
    from cms.services.collections import CollectionsService

    acc = account["account"]
    _spend(session, acc.account_id, 500_000)
    CollectionsService(session).promise_to_pay(
        acc.account_id, ptp_date=date.today() + timedelta(days=3), amount_paise=200_000,
        actor="collections.one")
    session.add(OutboundCampaignTask(
        task_id=new("campaign_task"), program_id=acc.program_id, account_id=acc.account_id,
        customer_id=acc.customer_id, campaign_type="PRE_DUE_REMINDER", policy_code="X",
        trigger_reason="t", status="PTP_CAPTURED", scheduled_for=date.today(),
        ptp_date=date.today() + timedelta(days=7), ptp_amount_paise=150_000))
    session.flush()
    res = _ask(session, acc.account_id, "PROMISE_TO_PAY_STATUS")
    assert sorted(p["source"] for p in res["promises"]) == ["CALL", "COLLECTIONS"]
    assert all(p["status"] == "OPEN" for p in res["promises"])
    assert res["open"]["shortfall_paise"] > 0


def test_settlement_status_shows_what_is_left(account, session):
    from cms.services.delinquency import DelinquencyService

    acc = account["account"].account_id
    _spend(session, acc, 500_000)
    DelinquencyService(session).create_ots_case(
        acc, agreed_settlement_paise=300_000, payment_due_date=date.today() + timedelta(days=15),
        approval_ref="sr_test")
    res = _ask(session, acc, "SETTLEMENT_STATUS")
    case = res["settlements"][0]
    assert case["settlement_paise"] == 300_000 and case["left_to_pay_paise"] == 300_000
    assert case["waived_paise"] == 200_000


def test_limit_history_ignores_changes_in_usage(account, session):
    acc = account["account"].account_id

    def audit(old, new_):
        session.add(AccountLimitAudit(
            account_limit_audit_id=new("limit_audit"), account_id=acc,
            account_old_allocated_limit=old, account_new_allocated_limit=new_,
            account_old_available_limit=0, account_new_available_limit=0,
            account_old_hold_limit=0, account_new_hold_limit=0,
            account_old_used_limit=0, account_new_used_limit=1, change_reason="r",
            changed_by="t"))

    audit(10_000_000, 10_000_000)  # a purchase: usage moved, limit did not
    audit(10_000_000, 12_500_000)
    session.flush()
    res = _ask(session, acc, "LIMIT_CHANGE_HISTORY")
    assert res["count"] == 1 and res["changes"][0]["direction"] == "UP"


def test_consents_on_file(account, session):
    acc = account["account"]
    session.add(CustomerConsent(
        customer_consent_id=new("consent"), customer_id=acc.customer_id,
        program_id=acc.program_id, customer_consent_type="BUREAU_PULL",
        customer_consent_timestamp=datetime.now(timezone.utc)))
    session.flush()
    res = _ask(session, acc.account_id, "CONSENTS_ON_FILE")
    assert res["count"] == 1 and res["consents"][0]["label"] == "Credit bureau check"


def test_fallback_agent_routes_these_questions_to_queries():
    from agents.runtime import _status_query_code as route

    assert route("did you call me this morning?") == "CALL_VERIFICATION"
    assert route("do i have any offers?") == "PRE_APPROVED_OFFERS"
    assert route("will my annual fee be waived?") == "FEE_WAIVER_ELIGIBILITY"
    assert route("why was i charged interest?") == "INTEREST_CHARGE_EXPLANATION"
    assert route("what is my settlement status?") == "SETTLEMENT_STATUS"
    assert route("why was my limit reduced?") == "LIMIT_CHANGE_HISTORY"
    # Requests still go to their request branches.
    assert route("i want a one time settlement") is None
    assert route("please waive my annual fee") is None
    assert route("why was i charged interest? please waive it") is None
