"""End-to-end coverage tests for all Core CMS Queries, Requests, and Complaints."""
from __future__ import annotations

from datetime import date

import pytest

from cms.core.errors import Conflict
from cms.core.ids import new
from cms.domain import catalogue
from cms.models import Card, Customer, UpiHandle
from cms.services.accounts import AccountService
from cms.services.authorisations import AuthorisationService, SettlementService
from cms.services.blockcodes import BlockCodeService
from cms.services.limits import LimitsService
from cms.services.queries import QueryService
from cms.services.service_requests import ServiceRequestService
from cms.services.teams import TeamService


def test_every_catalogue_query_has_a_handler(session, account):
    qs = QueryService(session)
    acc_id = account["account"].account_id
    queries = [e for e in catalogue.ENTRIES if e.category == "QUERY"]
    assert len(queries) >= 45

    for entry in queries:
        assert hasattr(qs, f"_{entry.code.lower()}"), f"Missing handler for query {entry.code}"

    # Execute all parameterless queries end-to-end (including all 17 new enterprise BFSI queries)
    for code in (
        "SURPLUS_BALANCE",
        "BILLING_CYCLE_INFO",
        "BLOCK_CODE_STATUS",
        "CHANNEL_CONTROLS_STATUS",
        "RECENT_TRANSACTIONS",
        "REPAYMENT_APPORTIONMENT",
        "DISPUTE_STATUS",
        "WAIVER_HISTORY",
        "ACCOUNT_CLOSURE_READINESS",
        "LAST_BILLED_AMOUNT",
        "BILL_HISTORY",
        "UNBILLED_TRANSACTIONS",
        "PENDING_AUTHORISATIONS",
        "REWARDS_BALANCE",
        "REWARDS_HISTORY",
        "INTEREST_AND_APR_DETAILS",
        "FEE_SCHEDULE",
        "LOAN_FORECLOSURE_QUOTE",
        "CARD_LIST_AND_DETAILS",
        "UPI_HANDLE_STATUS",
        "LIMIT_UTILISATION_BREAKDOWN",
        "REPAYMENT_HISTORY",
        "COMMUNICATION_HISTORY",
        "PROFILE_AND_KYC_DETAILS",
        "PROGRAM_FEATURES_AND_BENEFITS",
        "NEXT_STATEMENT_DATE",
    ):
        res = qs.answer(acc_id, code)
        assert res["answered"] is True, f"Query {code} failed: {res}"
        assert res["service_request_id"]


def test_stp_requests_limit_card_contact_upi_and_noc(session, account):
    acc = account["account"]
    acc_id = acc.account_id
    sr = ServiceRequestService(session)

    # 1. LIMIT_DECREASE (STP): 1,00,000 -> 75,000
    r_dec = sr.create(
        account_id=acc_id, catalogue_code="LIMIT_DECREASE",
        parameters={"requested_limit_paise": 7_500_000, "reason": "Lower spend cap"},
    )
    assert r_dec.service_request_status == "RESOLVED"
    assert LimitsService(session).snapshot(acc_id)["total_paise"] == 7_500_000

    # 2. CASH_LIMIT_ADJUSTMENT (STP): -> 15,000
    r_cash = sr.create(
        account_id=acc_id, catalogue_code="CASH_LIMIT_ADJUSTMENT",
        parameters={"requested_cash_limit_paise": 1_500_000, "reason": "Adjust cash cap"},
    )
    assert r_cash.service_request_status == "RESOLVED"
    assert LimitsService(session).snapshot(acc_id)["cash_total_paise"] == 1_500_000

    # 3. CARD_ACTIVATION (STP) on an ISSUED card
    new_card = Card(
        card_id=new("card"), account_id=acc_id, program_id=acc.program_id,
        card_network="VISA", card_category="PHYSICAL_PERSONALISED",
        card_status="ISSUED", card_last_four_digits="8888",
        card_expiry_date=date(2030, 12, 31), card_customer_name="TEST USER",
    )
    session.add(new_card)
    session.flush()
    r_act = sr.create(
        account_id=acc_id, catalogue_code="CARD_ACTIVATION",
        parameters={"card_id": new_card.card_id},
    )
    assert r_act.service_request_status == "RESOLVED"
    assert session.get(Card, new_card.card_id).card_status == "ACTIVATED"

    # 4. ADDRESS_CHANGE & CONTACT_UPDATE (STP)
    r_addr = sr.create(
        account_id=acc_id, catalogue_code="ADDRESS_CHANGE",
        parameters={"line1": "42 MG Road", "city": "Bengaluru", "state": "Karnataka", "pincode": "560001"},
    )
    assert r_addr.service_request_status == "RESOLVED"
    assert r_addr.response_payload["executed"] == "ADDRESS_CHANGE"

    from cms.services.otp import OtpService

    otp = OtpService(session)
    sent = otp.issue_email_change(acc_id, "updated@sunrise.example")
    assert otp.verify_email_change(acc_id, sent["challenge_id"], sent["dev_code"],
                                   "updated@sunrise.example")["verified"]
    r_contact = sr.create(
        account_id=acc_id, catalogue_code="CONTACT_UPDATE",
        parameters={"mobile": "9876543210", "email": "updated@sunrise.example",
                    "otp_challenge_id": sent["challenge_id"]},
    )
    assert r_contact.service_request_status == "RESOLVED"
    cust = session.get(Customer, acc.customer_id)
    assert cust.customer_mobile_number == "9876543210"
    assert cust.customer_email_id == "updated@sunrise.example"

    # 5. UPI_HANDLE_TOGGLE (STP)
    handle = UpiHandle(
        upi_handle_id=new("upi_handle"), account_id=acc_id,
        card_id=account["card"].card_id, vpa="test.4242@sunrise",
        handle_status="ACTIVE", device_ref="dev-1",
    )
    session.add(handle)
    session.flush()
    r_upi = sr.create(
        account_id=acc_id, catalogue_code="UPI_HANDLE_TOGGLE",
        parameters={"enabled": False, "reason": "Pause UPI"},
    )
    assert r_upi.service_request_status == "RESOLVED"
    assert session.get(UpiHandle, handle.upi_handle_id).handle_status == "SUSPENDED"

    # 6. BILLING_CYCLE_CHANGE (STP): rejects invalid day, updates open cycle on valid day
    with pytest.raises(Conflict):
        sr.create(
            account_id=acc_id, catalogue_code="BILLING_CYCLE_CHANGE",
            parameters={"preferred_cycle_day": 31, "reason": "Invalid day"},
        )
    r_bc = sr.create(
        account_id=acc_id, catalogue_code="BILLING_CYCLE_CHANGE",
        parameters={"preferred_cycle_day": 18, "reason": "Align with salary date"},
    )
    assert r_bc.service_request_status == "RESOLVED"
    assert r_bc.workflow_type == "STP"
    assert r_bc.response_payload["preferred_cycle_day"] == 18
    assert r_bc.response_payload["new_period_end"].endswith("-18")

    # 7. NOC_CLOSURE_CERTIFICATE: refused while open, issued once closed
    with pytest.raises(Conflict):
        sr.create(account_id=acc_id, catalogue_code="NOC_CLOSURE_CERTIFICATE")

    AccountService(session).close(acc_id, reason="Customer closed", actor="ops.one")
    r_noc = sr.create(account_id=acc_id, catalogue_code="NOC_CLOSURE_CERTIFICATE")
    assert r_noc.service_request_status == "RESOLVED"
    assert r_noc.response_payload["status"] == "ISSUED"
    assert r_noc.response_payload["certificate_number"].startswith("NOC-")


def test_account_block_unblock_and_complaints_execution(session, account):
    acc = account["account"]
    acc_id = acc.account_id
    sr = ServiceRequestService(session)
    teams = TeamService(session)
    ops_user = teams.user_by_code("ops.one")
    disputes_user = teams.user_by_code("disputes.one")

    # 1. ACCOUNT_TEMP_BLOCK (STP) -> ACCOUNT_UNBLOCK (NSTP approved by CARD_OPS)
    r_blk = sr.create(
        account_id=acc_id, catalogue_code="ACCOUNT_TEMP_BLOCK",
        parameters={"reason": "Travelling abroad"},
    )
    assert r_blk.service_request_status == "RESOLVED"
    assert len(BlockCodeService(session).active_codes(acc_id)) == 1

    r_unblk = sr.create(
        account_id=acc_id, catalogue_code="ACCOUNT_UNBLOCK",
        parameters={"reason": "Back home"},
    )
    assert r_unblk.service_request_status == "PENDING_APPROVAL"
    resolved_unblk = sr.resolve(
        r_unblk.service_request_id, resolution="APPROVED",
        actor_user_id=ops_user.user_id, reason="Verified identity",
    )
    assert resolved_unblk.service_request_status == "RESOLVED"
    assert len(BlockCodeService(session).active_codes(acc_id)) == 0

    # 2. UNRECOGNISED_AUTHORISATION (NSTP approved by DISPUTES -> releases hold)
    auth = AuthorisationService(session).authorise(
        account_id=acc_id, amount_paise=250_000, channel="ECOM",
        merchant_name="Unknown Store", card_id=account["card"].card_id,
    )
    assert LimitsService(session).snapshot(acc_id)["authorisation_hold_paise"] == 250_000

    r_auth = sr.create(
        account_id=acc_id, catalogue_code="UNRECOGNISED_AUTHORISATION",
        parameters={"authorisation_id": auth.authorisation_id, "reason": "Did not authorise"},
    )
    resolved_auth = sr.resolve(
        r_auth.service_request_id, resolution="APPROVED",
        actor_user_id=disputes_user.user_id, reason="Confirmed unauthorised hold",
    )
    assert resolved_auth.service_request_status == "RESOLVED"
    assert resolved_auth.response_payload["released_paise"] == 250_000
    assert LimitsService(session).snapshot(acc_id)["authorisation_hold_paise"] == 0

    # 3. PAYMENT_NOT_REFLECTED (NSTP approved by CARD_OPS -> credits repayment)
    auth2 = AuthorisationService(session).authorise(
        account_id=acc_id, amount_paise=300_000, channel="POS",
        merchant_name="Cafe", card_id=account["card"].card_id,
    )
    SettlementService(session).settle(auth2.authorisation_id)
    r_pay = sr.create(
        account_id=acc_id, catalogue_code="PAYMENT_NOT_REFLECTED",
        parameters={"amount_paise": 100_000, "reference": "UTR-998877", "reason": "Paid via NEFT"},
    )
    resolved_pay = sr.resolve(
        r_pay.service_request_id, resolution="APPROVED",
        actor_user_id=ops_user.user_id, reason="NEFT UTR verified",
    )
    assert resolved_pay.service_request_status == "RESOLVED"
    assert resolved_pay.response_payload["executed"] == "PAYMENT_NOT_REFLECTED"
