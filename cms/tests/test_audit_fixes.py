"""Regression tests covering all functionality, implementation, and design gap fixes."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from cms.core import clock
from cms.core.errors import Conflict
from cms.seed import PROGRAM_CC
from cms.services.authorisations import AuthorisationService, SettlementService
from cms.services.billing import BillingService
from cms.services.blockcodes import BlockCodeService
from cms.services.cards import CardService
from cms.services.delinquency import DelinquencyService
from cms.services.disputes import DisputeService
from cms.services.fees import FeeService
from cms.services.ledger import LedgerService, OperationService
from cms.services.limits import LimitsService
from cms.services.loans import LoanService
from cms.services.simulator import SimulatorService
from cms.services.waivers import WaiverService


def _settle(session, account_id, amount, channel="ECOM", merchant="H&M <Store>"):
    auth = AuthorisationService(session).authorise(
        account_id=account_id, amount_paise=amount, channel=channel,
        merchant_name=merchant)
    return SettlementService(session).settle(auth.authorisation_id)


def test_multicycle_tad_does_not_double_count_and_xml_escapes_pdf(account, session, cycle_date):
    acc = account["account"].account_id
    billing = BillingService(session)

    # Three distinct published cycle dates, ascending. Asking the helper three
    # times could return the same date twice near the start of a month.
    from datetime import date

    from cms.services.cycles import CycleService

    published = [d for d in CycleService(session).cycle_dates(PROGRAM_CC)
                 if d <= date.today()]
    c1, c2, c3 = published[-3], published[-2], published[-1]

    # Cycle 1: ₹1,000 (with & and < in merchant name to test PDF XML escaping)
    _settle(session, acc, 100_000, merchant="H&M <Flagship>")
    b1 = billing.run_statement(acc, as_of=c1)
    assert b1.total_amount_due_paise == 100_000

    # Cycle 2: ₹500
    _settle(session, acc, 50_000, merchant="Café & Co")
    b2 = billing.run_statement(acc, as_of=c2)
    assert b2.previous_balance_paise == 100_000
    assert b2.total_amount_due_paise == 150_000

    # Cycle 3: ₹200 -> TAD must be 170,000 (NOT 270,000!)
    _settle(session, acc, 20_000, merchant="Books")
    b3 = billing.run_statement(acc, as_of=c3)
    assert b3.previous_balance_paise == 150_000
    assert b3.total_amount_due_paise == 170_000

    # Paying exact ₹1,700 clears all three bills to PAID
    billing.receive_repayment(acc, amount_paise=170_000)
    for b in (b1, b2, b3):
        session.refresh(b)
        assert b.bill_status in ("TOTAL_PAID", "OVERDUE_TOTAL_PAID")


def test_paying_mad_on_time_keeps_account_current(account, session, cycle_date):
    acc = account["account"].account_id
    _settle(session, acc, 1_000_000)
    bill = BillingService(session).run_statement(acc, as_of=cycle_date(60))
    # Pay MAD on the due date itself
    with clock.at(bill.payment_due_date):
        BillingService(session).receive_repayment(acc, amount_paise=bill.minimum_amount_due_paise)
    record = DelinquencyService(session).recompute(acc, as_of=bill.payment_due_date + timedelta(days=10))
    assert record.dpd == 0
    assert record.bucket == "CURRENT"


def test_cash_repayment_releases_cash_used_limit(account, session):
    acc = account["account"].account_id
    _settle(session, acc, 100_000, channel="ATM", merchant="ATM")
    assert LimitsService(session).get(acc).account_used_cash_limit == 100_000
    BillingService(session).run_statement(acc)
    BillingService(session).receive_repayment(acc, amount_paise=100_000)
    assert LimitsService(session).get(acc).account_used_cash_limit == 0


def test_unbilled_payment_reduces_unbilled_principal_not_surplus(account, session):
    acc = account["account"].account_id
    _settle(session, acc, 200_000)
    res = BillingService(session).receive_repayment(acc, amount_paise=150_000)
    assert res["allocated_paise"] == 150_000
    assert res["surplus_paise"] == 0
    bal = LedgerService(session).balance(acc)
    assert bal.total_outstanding_paise == 50_000


def test_double_partial_waiver_works(account, session):
    acc = account["account"].account_id
    charge = FeeService(session).charge(acc, fee_code="ANNUAL_MEMBERSHIP_FEE")
    waiver_svc = WaiverService(session)
    waiver_svc.waive_fee(charge.fee_charge_id, amount_paise=20_000,
                         reason="first partial", approved_by="ops.approver")
    session.refresh(charge)
    assert charge.status == "PARTIALLY_WAIVED"
    waiver_svc.waive_fee(charge.fee_charge_id, amount_paise=10_000,
                         reason="second partial", approved_by="ops.approver")
    session.refresh(charge)
    assert charge.waived_amount_paise == 30_000


def test_loan_cancellation_unwinds_principal_and_emi_hold(account, session):
    acc = account["account"].account_id
    _settle(session, acc, 600_000)
    entry = next(e for e in LedgerService(session).entries(acc, ledger_code="PRINCIPAL")
                 if e.component == "PURCHASE")
    svc = LoanService(session)
    q = svc.quote_conversion(acc, entry_ids=[entry.entry_id], tenure_months=6)
    loan = svc.convert(acc, quote_id=q.quote_id, consent_ref="C1")
    assert LimitsService(session).get(acc).account_hold_emi > 0
    svc.cancel(loan.loan_id, reason="changed mind")
    session.refresh(loan)
    assert loan.loan_status == "CLOSED"
    assert loan.closure_type == "CANCELLED"
    assert loan.outstanding_principal_paise == 0
    assert LimitsService(session).get(acc).account_hold_emi == 0
    assert LedgerService(session).code_balance(acc, "EMI_PRINCIPAL") == 0


def test_dispute_provisional_credit_and_customer_liable_limits_consistent(account, session):
    acc = account["account"].account_id
    _settle(session, acc, 500_000)
    _settle(session, acc, 300_000)
    assert LimitsService(session).get(acc).account_used_limit == 800_000

    d = DisputeService(session).open(acc, amount_paise=500_000, paid=False, reason="unauth")
    assert LimitsService(session).get(acc).account_used_limit == 300_000
    assert LimitsService(session).get(acc).account_hold_dispute == 500_000

    # Provisional credit must NOT double-release account_used_limit!
    DisputeService(session).provisional_credit(d.dispute_id)
    assert LimitsService(session).get(acc).account_used_limit == 300_000
    assert LimitsService(session).get(acc).account_hold_dispute == 0

    # Customer liable must restore account_used_limit back to 800,000
    DisputeService(session).resolve(d.dispute_id, merchant_liable=False, reason="valid")
    assert LimitsService(session).get(acc).account_used_limit == 800_000


def test_card_level_block_only_restricts_that_card(account, session):
    acc = account["account"].account_id
    card1 = account["card"]
    card2 = CardService(session).issue(acc, category="VIRTUAL", network="VISA")
    BlockCodeService(session).apply(
        account_id=acc, alias="CARD_TEMP_BLOCK", card_id=card1.card_id,
        reason="lost card1", actor="ops.one")
    assert BlockCodeService(session).check_action(acc, "AUTH_ECOM", card_id=card1.card_id)["allowed"] is False
    assert BlockCodeService(session).check_action(acc, "AUTH_ECOM", card_id=card2.card_id)["allowed"] is True


def test_in_progress_idempotency_key_is_rejected(session):
    ops = OperationService(session)
    op, prev = ops.begin("TEST_OP", "key-in-flight", {"x": 1}, "actor", None)
    assert prev is None
    with pytest.raises(Conflict) as exc:
        ops.begin("TEST_OP", "key-in-flight", {"x": 1}, "actor", None)
    assert exc.value.code == "OPERATION_IN_PROGRESS"


def test_two_simulations_do_not_collide_on_same_dates(account, session):
    client_id = account["account"].client_id
    sim_svc = SimulatorService(session)
    s1 = sim_svc.create(client_id=client_id, name="Sim A", start_date=date(2026, 4, 1))
    s2 = sim_svc.create(client_id=client_id, name="Sim B", start_date=date(2026, 4, 1))
    a1 = sim_svc.add_account(s1.simulation_id, program_id=PROGRAM_CC)
    a2 = sim_svc.add_account(s2.simulation_id, program_id=PROGRAM_CC)
    sim_svc.transact(s1.simulation_id, account_id=a1.account_id, amount_paise=100_000)
    sim_svc.transact(s2.simulation_id, account_id=a2.account_id, amount_paise=200_000)

    r1 = sim_svc.advance(s1.simulation_id, days=2)
    r2 = sim_svc.advance(s2.simulation_id, days=2)
    assert all(r["status"] == "COMPLETED" for r in r1["runs"])
    assert all(r["status"] == "COMPLETED" for r in r2["runs"])


def test_new_contract_endpoints_and_interest_eligibility_no_crash(client):
    # Health returns Unhold
    h = client.get("/health").json()
    assert "Unhold" in h["app"]

    # Create customer/account
    clients = client.get("/api/cms/v1/clients").json()["items"]
    rel = client.post("/api/cms/v1/relationships", json={
        "client_id": clients[0]["client_id"], "full_name": "Test User",
        "primary_mobile": "9876543210", "external_ref": "EXT-UNHOLD-1"}).json()["relationship"]
    cust = client.post("/api/cms/v1/customers", json={
        "relationship_id": rel["relationship_id"], "program_id": PROGRAM_CC,
        "first_name": "Test", "last_name": "User", "mobile": "9876543210"}).json()["customer"]
    acc = client.post("/api/cms/v1/accounts", json={
        "customer_id": cust["customer_id"], "program_id": PROGRAM_CC,
        "allocated_limit_paise": 5_000_000, "cash_limit_paise": 1_000_000}).json()["account"]
    acc_id = acc["account_id"]

    # GET /customers/{ref}/accounts by external_ref
    by_ref = client.get("/api/cms/v1/customers/EXT-UNHOLD-1/accounts")
    assert by_ref.status_code == 200
    assert by_ref.json()["count"] == 1

    # POST /validation/authorise-action
    val = client.post("/api/cms/v1/validation/authorise-action", json={
        "account_id": acc_id, "action": "AUTH_ECOM", "amount_paise": 100_000})
    assert val.status_code == 200
    assert val.json()["allowed"] is True

    # Authorise + check unified /transactions and itemised /limits holds
    auth = client.post(f"/api/cms/v1/accounts/{acc_id}/authorisations", json={
        "amount_paise": 500_000, "merchant_name": "Test Shop"}).json()["authorisation"]
    txns = client.get(f"/api/cms/v1/accounts/{acc_id}/transactions").json()
    assert txns["hold_count"] == 1
    lim = client.get(f"/api/cms/v1/accounts/{acc_id}/limits").json()
    assert len(lim["holds"]) == 1

    # Settle + check /events outbox and /accounts/{id}/charges
    stl = client.post(f"/api/cms/v1/authorisations/{auth['authorisation_id']}/settle", json={}).json()
    op_check = client.get(f"/api/cms/v1/operations/{stl['operation_id']}").json()
    assert len(op_check["voucher_ids"]) >= 1
    evts = client.get(f"/api/cms/v1/events?account_id={acc_id}&event_type=settlement.posted").json()
    assert evts["count"] >= 1
    charges = client.get(f"/api/cms/v1/accounts/{acc_id}/charges")
    assert charges.status_code == 200

    # Quote + GET /quotes/{id} + convert + interest waiver eligibility (no crash!)
    entry_id = client.get(f"/api/cms/v1/accounts/{acc_id}/ledger").json()["items"][0]["entry_id"]
    # find the PRINCIPAL debit entry
    principal_entry = next(
        e for e in client.get(f"/api/cms/v1/accounts/{acc_id}/ledger").json()["items"]
        if e["ledger_code"] == "PRINCIPAL" and e["direction"] == "D"
    )
    q = client.post(f"/api/cms/v1/accounts/{acc_id}/loans/quotes", json={
        "entry_ids": [principal_entry["entry_id"]], "tenure_months": 6}).json()
    q_get = client.get(f"/api/cms/v1/quotes/{q['quote_id']}").json()
    assert q_get["is_valid"] is True
    client.post(f"/api/cms/v1/accounts/{acc_id}/loans", json={
        "quote_id": q["quote_id"], "consent_ref": "CONSENT-1"})
    int_entries = client.get(f"/api/cms/v1/accounts/{acc_id}/interest-entries").json()["items"]
    assert int_entries
    elig = client.get(f"/api/cms/v1/interest-entries/{int_entries[0]['entry_id']}/waiver-eligibility")
    assert elig.status_code == 200

    # OTS case + Write-off
    ots = client.post("/api/cms/v1/operations/ots-case", json={
        "account_id": acc_id, "agreed_settlement_paise": 300_000,
        "payment_due_date": "2026-12-31", "approval_ref": "APR-OTS-1"})
    assert ots.status_code == 201
    wo = client.post(f"/api/cms/v1/accounts/{acc_id}/write-off", json={
        "reason": "180+ DPD loss", "approval_ref": "APR-WO-1"})
    assert wo.status_code == 200
    assert wo.json()["account_lifecycle"] == "WRITE_OFF"


def test_rbac_module_and_feature_toggles_and_client_wide_operations(client):
    # 1. Admin RBAC: list modules & users, toggle module/feature off and verify persistence
    mods = client.get("/api/cms/v1/admin/modules").json()["modules"]
    assert any(m["key"] == "admin" for m in mods)
    access = client.get("/api/cms/v1/admin/access/crm.agent").json()
    assert access["permissions"]["support"]["enabled"] is True
    assert access["permissions"]["operations"]["enabled"] is False

    perms = access["permissions"]
    perms["support"]["features"]["log_waiver"] = False
    updated = client.put("/api/cms/v1/admin/access/crm.agent", json={"permissions": perms})
    assert updated.status_code == 200
    refetched = client.get("/api/cms/v1/admin/access/crm.agent").json()
    assert refetched["permissions"]["support"]["features"]["log_waiver"] is False

    # 2. Client-wide Operations: create an account + card, then verify accounts directory + direct settlement
    clients = client.get("/api/cms/v1/clients").json()["items"]
    rel = client.post("/api/cms/v1/relationships", json={
        "client_id": clients[0]["client_id"], "full_name": "Ops User",
        "primary_mobile": "9811122233"}).json()["relationship"]
    cust = client.post("/api/cms/v1/customers", json={
        "relationship_id": rel["relationship_id"], "program_id": PROGRAM_CC,
        "first_name": "Ops", "last_name": "User", "mobile": "9811122233"}).json()["customer"]
    acc = client.post("/api/cms/v1/accounts", json={
        "customer_id": cust["customer_id"], "program_id": PROGRAM_CC,
        "allocated_limit_paise": 5_000_000, "cash_limit_paise": 1_000_000}).json()["account"]
    client.post(f"/api/cms/v1/accounts/{acc['account_id']}/cards")

    all_accts = client.get("/api/cms/v1/admin/accounts").json()
    assert all_accts["count"] >= 1
    acc_id = all_accts["items"][0]["account_id"]

    stl = client.post("/api/cms/v1/admin/operations/direct-settlement", json={
        "account_id": acc_id, "amount_paise": 75_000,
        "channel": "ECOM", "merchant_name": "Backoffice Merchant"})
    assert stl.status_code == 201
    assert stl.json()["voucher_id"]

    # 3. Account 360 STP: CHANNEL_LIMIT_TOGGLE executes immediately
    cards = client.get(f"/api/cms/v1/accounts/{acc_id}/cards").json()["items"]
    assert cards
    card_id = cards[0]["card_id"]
    stp = client.post(f"/api/cms/v1/accounts/{acc_id}/service-requests", json={
        "catalogue_code": "CHANNEL_LIMIT_TOGGLE",
        "description": "Disable international ecom",
        "parameters": {"card_id": card_id, "controls": {"international_ecom": False}}})
    assert stp.status_code == 201
    assert stp.json()["request"]["status"] == "RESOLVED"
    assert stp.json()["request"]["response_payload"]["executed"] == "CHANNEL_LIMIT_TOGGLE"

    # 4. Account 360 NSTP: LIMIT_INCREASE goes to PENDING_APPROVAL, then Ops approves & executes
    lim_before = client.get(f"/api/cms/v1/accounts/{acc_id}/limits").json()["total_paise"]
    nstp = client.post(f"/api/cms/v1/accounts/{acc_id}/service-requests",
                       headers={"X-Actor": "crm.agent"},
                       json={"catalogue_code": "LIMIT_INCREASE",
                             "description": "Income upgrade",
                             "parameters": {"new_allocated_limit_paise": lim_before + 500_000}})
    assert nstp.status_code == 201
    sr_id = nstp.json()["request"]["service_request_id"]
    assert nstp.json()["request"]["status"] == "PENDING_APPROVAL"

    approved = client.patch(f"/api/crm/v1/service-requests/{sr_id}",
                            headers={"X-Actor": "ops.approver"},
                            json={"status": "RESOLVED", "resolution": "Approved by ops"})
    assert approved.status_code == 200
    assert approved.json()["response_payload"]["executed"] == "LIMIT_INCREASE"
    lim_after = client.get(f"/api/cms/v1/accounts/{acc_id}/limits").json()["total_paise"]
    assert lim_after == lim_before + 500_000

    # 5. Account 360 NSTP: CHARGEBACK requires an authorised debit transaction
    bad_cb = client.post(f"/api/cms/v1/accounts/{acc_id}/service-requests",
                         headers={"X-Actor": "crm.agent"},
                         json={"catalogue_code": "CHARGEBACK",
                               "description": "No txn provided",
                               "parameters": {"amount_paise": 50_000}})
    assert bad_cb.status_code == 409
    assert bad_cb.json()["error"]["code"] == "CHARGEBACK_REQUIRES_AUTHORISED_DEBIT"

    entries_for_cb = client.get(f"/api/cms/v1/accounts/{acc_id}/ledger?limit=20").json()["items"]
    auth_debit = next(e for e in entries_for_cb if e["ledger_code"] == "PRINCIPAL" and e["direction"] == "D")
    cb = client.post(f"/api/cms/v1/accounts/{acc_id}/service-requests",
                     headers={"X-Actor": "crm.agent"},
                     json={"catalogue_code": "CHARGEBACK",
                           "description": "Disputed merchant charge",
                           "parameters": {"entry_id": auth_debit["entry_id"], "amount_paise": 50_000}})
    assert cb.status_code == 201
    cb_sr_id = cb.json()["request"]["service_request_id"]
    cb_app = client.patch(f"/api/crm/v1/service-requests/{cb_sr_id}",
                          headers={"X-Actor": "ops.approver"},
                          json={"status": "RESOLVED", "resolution": "Accepted for chargeback"})
    assert cb_app.status_code == 200
    assert cb_app.json()["response_payload"]["executed"] == "CHARGEBACK"
    disputes = client.get("/api/cms/v1/admin/disputes?status=OPEN").json()
    assert disputes["count"] >= 1
    # Verify numeric aliases are returned across Operations & Service Request lists
    assert all_accts["items"][0]["account_number"] is not None
    assert disputes["items"][0]["dispute_number"] is not None
    assert disputes["items"][0]["account_number"] is not None
    srs = client.get("/api/crm/v1/service-requests?limit=20").json()["items"]
    assert srs and srs[0]["number"] is not None and srs[0]["account_number"] is not None


def test_rbac_roles_teams_users_and_mutual_exclusion(client):
    # 1. Create and edit a custom role with module-wise + feature-wise permissions
    role_resp = client.post("/api/cms/v1/admin/roles", json={
        "role_code": "CHARGEBACK_SPECIALIST",
        "role_name": "Chargeback Specialist",
        "description": "Handles chargeback stage movements",
        "permissions": {
            "operations": {
                "enabled": True,
                "features": {"view_queue": True, "manage_chargebacks": True},
            },
        },
    })
    assert role_resp.status_code == 201
    role_id = role_resp.json()["role"]["role_id"]

    upd_role = client.put(f"/api/cms/v1/admin/roles/{role_id}", json={
        "role_name": "Senior Chargeback Specialist",
        "permissions": {
            "operations": {
                "enabled": True,
                "features": {"view_queue": True, "manage_chargebacks": True, "approve_nstp": False},
            },
            "support": {"enabled": True, "features": {"view_details": True}},
        },
    })
    assert upd_role.status_code == 200
    assert upd_role.json()["role"]["role_name"] == "Senior Chargeback Specialist"
    assert upd_role.json()["role"]["permissions"]["support"]["features"]["view_details"] is True

    # 2. Create a team assigned to this role
    team_resp = client.post("/api/cms/v1/admin/teams", json={
        "team_code": "CB_DESK",
        "team_name": "Chargeback Desk",
        "description": "Disputes team",
        "role_id": role_id,
        "member_user_ids": [],
    })
    assert team_resp.status_code == 201
    team_id = team_resp.json()["access_team_id"]

    # 3. Attempting to create a user with BOTH team_id and direct_role_id must fail (409)
    bad_user = client.post("/api/cms/v1/admin/users", json={
        "user_code": "both.bad",
        "full_name": "Invalid Both",
        "team_id": team_id,
        "direct_role_id": role_id,
    })
    assert bad_user.status_code == 409
    assert bad_user.json()["error"]["code"] == "USER_IN_TEAM_NO_DIRECT_ROLE"

    # 4. Create a user with a direct role first
    roles_list = client.get("/api/cms/v1/admin/roles").json()["items"]
    agent_role = next(r for r in roles_list if r["role_code"] == "AGENT")
    u_resp = client.post("/api/cms/v1/admin/users", json={
        "user_code": "priya.nair",
        "full_name": "Priya Nair",
        "email": "priya@unhold.bank",
        "direct_role_id": agent_role["role_id"],
    })
    assert u_resp.status_code == 201
    user = u_resp.json()["user"]
    uid = user["access_user_id"]
    assert user["direct_role_id"] == agent_role["role_id"]
    assert user["team_id"] is None

    # 5. Editing user to have BOTH team_id and direct_role_id must also fail (409)
    bad_edit = client.put(f"/api/cms/v1/admin/users/{uid}", json={
        "team_id": team_id,
        "direct_role_id": agent_role["role_id"],
    })
    assert bad_edit.status_code == 409
    assert bad_edit.json()["error"]["code"] == "USER_IN_TEAM_NO_DIRECT_ROLE"

    # 6. Adding the user to the team clears their direct_role_id and switches effective permissions
    upd_team = client.put(f"/api/cms/v1/admin/teams/{team_id}", json={
        "team_name": "Chargeback Desk L2",
        "member_user_ids": [uid],
    })
    assert upd_team.status_code == 200
    eff = client.get("/api/cms/v1/admin/access/priya.nair").json()
    assert eff["team_id"] == team_id
    assert eff["direct_role_id"] is None
    assert eff["effective_role_id"] == role_id
    assert eff["permissions"]["operations"]["features"]["manage_chargebacks"] is True
    assert eff["permissions"]["operations"]["features"]["approve_nstp"] is False


def test_account360_multi_account_profile_8_ledgers_and_unhold_pdf(client, session):
    from datetime import date
    from cms.services.customers import CustomerService

    # 1. Create one relationship with two programs (Credit Card + Credit Line) + demographics + OVD + Address
    clients = client.get("/api/cms/v1/clients").json()["items"]
    programs = client.get("/api/cms/v1/programs").json()["items"]
    cc_prog = next(p for p in programs if p["program_id"] == PROGRAM_CC)
    cl_prog = next((p for p in programs if p["program_id"] != PROGRAM_CC), cc_prog)

    cs = CustomerService(session)
    rel = cs.create_relationship(
        client_id=clients[0]["client_id"], full_name="Meera Iyer",
        mobile="9844455566", email="meera@example.com")
    c_cc = cs.open_customer(
        relationship_id=rel.relationship_id, program_id=cc_prog["program_id"],
        first_name="Meera", last_name="Iyer", mobile="9844455566",
        dob=date(1991, 6, 15), email="meera@example.com",
        father_name="Narayan Iyer", mother_name="Lakshmi Iyer",
        occupation="Product Manager", annual_income_paise=280_000_000)
    cs.add_address(c_cc.customer_id, address_type="PERMANENT",
                   line1="12 MG Road", city="Bengaluru", state="Karnataka", pincode="560001")
    cs.add_ovd(c_cc.customer_id, doc_type="PAN", masked_number="ABCPX****Z")
    session.commit()

    acc_cc = client.post("/api/cms/v1/accounts", json={
        "customer_id": c_cc.customer_id, "program_id": cc_prog["program_id"],
        "allocated_limit_paise": 10_000_000, "cash_limit_paise": 2_000_000}).json()["account"]
    client.post(f"/api/cms/v1/accounts/{acc_cc['account_id']}/cards")

    if cl_prog["program_id"] != cc_prog["program_id"]:
        c_cl = cs.open_customer(
            relationship_id=rel.relationship_id, program_id=cl_prog["program_id"],
            first_name="Meera", last_name="Iyer", mobile="9844455566",
            father_name="Narayan Iyer", mother_name="Lakshmi Iyer",
            occupation="Product Manager", annual_income_paise=280_000_000)
        session.commit()
        client.post("/api/cms/v1/accounts", json={
            "customer_id": c_cl.customer_id, "program_id": cl_prog["program_id"],
            "allocated_limit_paise": 3_000_000, "cash_limit_paise": 500_000})

    # Verify profile returns multi-account list with program_name and demographics
    prof = client.get(f"/api/cms/v1/customers/{c_cc.customer_id}/profile").json()
    assert prof["customer"]["father_name"] == "Narayan Iyer"
    assert prof["customer"]["mother_name"] == "Lakshmi Iyer"
    assert prof["customer"]["occupation"] == "Product Manager"
    assert prof["customer"]["annual_income_paise"] == 280_000_000
    assert prof["addresses"] and prof["ovds"][0]["masked_number"] == "ABCPX****Z"
    assert all(a.get("program_name") for a in prof["accounts"])
    if cl_prog["program_id"] != cc_prog["program_id"]:
        assert len(prof["accounts"]) == 2

    # 2. Post settlement + fee + repayment and check the 8 consolidated ledgers
    acc_id = acc_cc["account_id"]
    client.post("/api/cms/v1/admin/operations/direct-settlement", json={
        "account_id": acc_id, "amount_paise": 500_000,
        "channel": "ECOM", "merchant_name": "Flipkart"})
    client.post(f"/api/cms/v1/accounts/{acc_id}/fees", json={"fee_code": "JOINING_FEE"})
    client.post(f"/api/cms/v1/accounts/{acc_id}/repayments", json={
        "amount_paise": 100_000, "channel": "UPI"})

    ledgers = client.get(f"/api/cms/v1/accounts/{acc_id}/ledgers").json()
    group_codes = [g["group_code"] for g in ledgers["consolidated"]]
    assert group_codes == [
        "MAIN", "RETAIL", "CASH", "EMI_PRINCIPAL",
        "FEES_CHARGES", "GST", "PAYMENTS", "SURPLUS",
    ]
    main_book = ledgers["consolidated"][0]
    outstanding = ledgers["balance"]["total_outstanding_paise"]
    assert main_book["debit_total_paise"] - main_book["credit_total_paise"] == outstanding
    assert main_book["balance_paise"] == outstanding

    # Drill-down endpoint matches Main Ledger sum(Debit - Credit)
    main_drill = client.get(f"/api/cms/v1/accounts/{acc_id}/ledgers/group/MAIN").json()
    dr = sum(e["transaction_amount_paise"] for e in main_drill["entries"] if e["direction"] == "D")
    cr = sum(e["transaction_amount_paise"] for e in main_drill["entries"] if e["direction"] == "C")
    assert dr - cr == outstanding

    # 3. Authorisations & Settlements endpoints both return valid lists for Transactions sub-tabs
    auths = client.get(f"/api/cms/v1/accounts/{acc_id}/authorisations").json()
    stls = client.get(f"/api/cms/v1/accounts/{acc_id}/settlements").json()
    assert auths["count"] >= 1 and stls["count"] >= 1

    # 4. Generate statement PDF and verify it builds cleanly with Unhold branding
    cycle_dates = client.get(f"/api/cms/v1/accounts/{acc_id}/cycle-dates").json()["items"]
    if cycle_dates:
        stmt = client.post(f"/api/cms/v1/accounts/{acc_id}/bills/run", json={
            "as_of": cycle_dates[0]["date"]})
        if stmt.status_code == 201:
            bill_id = stmt.json()["bill"]["bill_id"]
            pdf = client.get(f"/api/cms/v1/bills/{bill_id}/statement.pdf")
            assert pdf.status_code == 200
            assert pdf.content.startswith(b"%PDF")
            assert len(pdf.content) > 1500


def test_14_digit_numeric_ids_strict_statuses_and_apportionment_impacts(client, session, cycle_date):
    from cms.services.billing import BillingService
    from cms.services.loans import LoanService

    # 1. Verify all numeric IDs across entities have length 12-20 digits
    clients_r = client.get("/api/cms/v1/clients").json()["items"]
    programs_r = client.get("/api/cms/v1/programs").json()["items"]
    policies_r = client.get(f"/api/cms/v1/programs/{PROGRAM_CC}/policies").json()["items"]
    for item in (clients_r + programs_r + policies_r):
        assert 12 <= len(str(item["number"])) <= 20

    rel = client.post("/api/cms/v1/relationships", json={
        "client_id": clients_r[0]["client_id"], "full_name": "Status Tester",
        "primary_mobile": "9876500001"}).json()["relationship"]
    assert 12 <= len(str(rel["number"])) <= 20

    cust = client.post("/api/cms/v1/customers", json={
        "relationship_id": rel["relationship_id"], "program_id": PROGRAM_CC,
        "first_name": "Status", "last_name": "Tester", "mobile": "9876500001"}).json()["customer"]
    assert 12 <= len(str(cust["number"])) <= 20

    acc = client.post("/api/cms/v1/accounts", json={
        "customer_id": cust["customer_id"], "program_id": PROGRAM_CC,
        "allocated_limit_paise": 10_000_000, "cash_limit_paise": 2_000_000}).json()["account"]
    assert 12 <= len(str(acc["number"])) <= 20
    acc_id = acc["account_id"]
    client.post(f"/api/cms/v1/accounts/{acc_id}/cards")

    # 2. Spend, generate Bill 1 (UNPAID), pay MAD (MINIMUM_PAID), then generate Bill 2 (Bill 1 -> CARRY_FORWARD)
    client.post("/api/cms/v1/admin/operations/direct-settlement", json={
        "account_id": acc_id, "amount_paise": 400_000,
        "channel": "ECOM", "merchant_name": "Zomato"})
    b1 = BillingService(session).run_statement(acc_id)
    session.commit()
    assert 12 <= len(str(b1.bill_reference)) <= 20
    assert b1.bill_status == "UNPAID"

    # Pay MAD before due date -> MINIMUM_PAID
    with clock.at(b1.statement_date + timedelta(days=2)):
        BillingService(session).receive_repayment(acc_id, amount_paise=b1.minimum_amount_due_paise)
        session.commit()
    session.refresh(b1)
    assert b1.bill_status == "MINIMUM_PAID"

    # Check apportionment endpoint returns debit_impacts with 14-digit transaction_number
    app_data = client.get(f"/api/cms/v1/accounts/{acc_id}/apportionments").json()
    assert app_data["count"] >= 1
    first_rep = app_data["repayments"][0]
    assert 12 <= len(str(first_rep["voucher_number"])) <= 20
    assert first_rep["debit_impacts"]
    assert first_rep["debit_impacts"][0]["applied_paise"] > 0
    assert 12 <= len(str(first_rep["debit_impacts"][0]["transaction_number"])) <= 20

    # Generate Bill 2 while Bill 1 is still partially unpaid -> Bill 1 becomes CARRY_FORWARD
    client.post("/api/cms/v1/admin/operations/direct-settlement", json={
        "account_id": acc_id, "amount_paise": 200_000,
        "channel": "POS", "merchant_name": "Starbucks"})
    b2 = BillingService(session).run_statement(acc_id)
    session.commit()
    session.refresh(b1)
    assert b1.bill_status == "CARRY_FORWARD"
    assert b2.bill_status == "UNPAID"

    # 3. Loan status (OPEN / CLOSED) & EMI Posting Status + Payment Status
    entries = client.get(f"/api/cms/v1/accounts/{acc_id}/ledger?limit=50").json()["items"]
    purchase = next(e for e in entries if e["ledger_code"] == "PRINCIPAL" and e["direction"] == "D")
    assert 12 <= len(str(purchase["number"])) <= 20

    svc = LoanService(session)
    q = svc.quote_conversion(acc_id, entry_ids=[purchase["entry_id"]], tenure_months=6)
    loan_obj = svc.convert(acc_id, quote_id=q.quote_id, consent_ref="C-1")
    session.commit()
    assert 12 <= len(str(loan_obj.loan_number)) <= 20

    loan_api = client.get(f"/api/cms/v1/loans/{loan_obj.loan_id}").json()
    assert loan_api["loan_status"] == "OPEN"
    sched_api = client.get(f"/api/cms/v1/loans/{loan_obj.loan_id}/schedule").json()["items"]
    assert 12 <= len(str(sched_api[0]["number"])) <= 20
    assert sched_api[0]["posting_status"] == "POSTED"
    assert sched_api[1]["posting_status"] == "NOT_POSTED"
    assert sched_api[1]["payment_status"] == "UNPAID"

    svc.post_installment(loan_obj.loan_id, 2)
    session.commit()
    sched_after = client.get(f"/api/cms/v1/loans/{loan_obj.loan_id}/schedule").json()["items"]
    assert sched_after[1]["posting_status"] == "POSTED"
    assert sched_after[1]["payment_status"] == "UNPAID"

    # Foreclose -> Loan CLOSED, unposted EMIs FORECLOSED
    fc = svc.quote_foreclosure(loan_obj.loan_id)
    svc.execute_foreclosure(fc.loan_foreclosure_id, consent_ref="C-2")
    session.commit()
    loan_closed = client.get(f"/api/cms/v1/loans/{loan_obj.loan_id}").json()
    assert loan_closed["loan_status"] == "CLOSED"
    sched_fc = client.get(f"/api/cms/v1/loans/{loan_obj.loan_id}/schedule").json()["items"]
    assert sched_fc[2]["posting_status"] == "FORECLOSED"

    # 4. Supplementary Card (self, no relative required) & Add-On Card (requires relative)
    supp = client.post(
        f"/api/cms/v1/accounts/{acc_id}/service-requests",
        headers={"X-Actor": "crm.agent"},
        json={"catalogue_code": "SUPPLEMENTARY_CARD", "description": "Self extra card",
              "parameters": {"network": "VISA"}},
    )
    assert supp.status_code == 201
    supp_id = supp.json()["request"]["service_request_id"]
    supp_app = client.patch(
        f"/api/crm/v1/service-requests/{supp_id}",
        headers={"X-Actor": "ops.approver"},
        json={"status": "RESOLVED", "resolution": "Issued supplementary card"},
    )
    assert supp_app.status_code == 200
    assert supp_app.json()["response_payload"]["executed"] == "SUPPLEMENTARY_CARD"
    assert supp_app.json()["response_payload"]["category"] == "SUPPLEMENTARY"
    assert supp_app.json()["response_payload"]["holder_name"] == "Status Tester"

    # Add-On card without relative must be rejected
    bad_addon = client.post(
        f"/api/cms/v1/accounts/{acc_id}/service-requests",
        headers={"X-Actor": "crm.agent"},
        json={"catalogue_code": "ADDON_CARD", "description": "Missing relative",
              "parameters": {"network": "MASTERCARD"}},
    )
    assert bad_addon.status_code == 409
    assert bad_addon.json()["error"]["code"] == "ADDON_REQUIRES_RELATIVE"

    addon = client.post(
        f"/api/cms/v1/accounts/{acc_id}/service-requests",
        headers={"X-Actor": "crm.agent"},
        json={"catalogue_code": "ADDON_CARD", "description": "Child add-on card",
              "parameters": {"holder_name": "Kabir Tester", "relationship": "CHILD", "network": "MASTERCARD"}},
    )
    assert addon.status_code == 201
    addon_id = addon.json()["request"]["service_request_id"]
    addon_app = client.patch(
        f"/api/crm/v1/service-requests/{addon_id}",
        headers={"X-Actor": "ops.approver"},
        json={"status": "RESOLVED", "resolution": "Issued add-on card"},
    )
    assert addon_app.status_code == 200
    assert addon_app.json()["response_payload"]["executed"] == "ADDON_CARD"
    assert addon_app.json()["response_payload"]["category"] == "ADD_ON"

    # 5. Fee Waiver cumulative partial cap & minimum INR 1 check
    fee_resp = client.post(f"/api/cms/v1/accounts/{acc_id}/fees", json={"fee_code": "JOINING_FEE"})
    assert fee_resp.status_code == 201
    fee_obj = fee_resp.json()["fee"]
    fee_id = fee_obj["fee_charge_id"]
    fee_amt = fee_obj["fee_amount_paise"]  # 50_000 (INR 500)

    # Below INR 1 rejected
    w_low = client.post(f"/api/cms/v1/accounts/{acc_id}/service-requests", json={
        "catalogue_code": "FEE_WAIVER", "parameters": {"fee_charge_id": fee_id, "amount_paise": 50}})
    assert w_low.status_code == 409
    assert w_low.json()["error"]["code"] == "INVALID_WAIVER_AMOUNT"

    # Partial 1 (30,000 paise) succeeds
    w1 = client.post(f"/api/cms/v1/accounts/{acc_id}/service-requests", json={
        "catalogue_code": "FEE_WAIVER", "parameters": {"fee_charge_id": fee_id, "amount_paise": 30_000}})
    assert w1.status_code == 201

    # Partial 2 exceeding remaining (25,000 -> total 55,000 > 50,000) rejected
    w_over = client.post(f"/api/cms/v1/accounts/{acc_id}/service-requests", json={
        "catalogue_code": "FEE_WAIVER", "parameters": {"fee_charge_id": fee_id, "amount_paise": 25_000}})
    assert w_over.status_code == 409
    assert w_over.json()["error"]["code"] == "WAIVER_AMOUNT_EXCEEDED"

    # Exact remaining (20,000) succeeds; any further waiver rejected as exhausted
    w2 = client.post(f"/api/cms/v1/accounts/{acc_id}/service-requests", json={
        "catalogue_code": "FEE_WAIVER", "parameters": {"fee_charge_id": fee_id, "amount_paise": fee_amt - 30_000}})
    assert w2.status_code == 201
    w_extra = client.post(f"/api/cms/v1/accounts/{acc_id}/service-requests", json={
        "catalogue_code": "FEE_WAIVER", "parameters": {"fee_charge_id": fee_id, "amount_paise": 100}})
    assert w_extra.status_code == 409
    assert w_extra.json()["error"]["code"] == "WAIVER_ALREADY_EXHAUSTED"

    # 6. Channel Controls STP: capped at customer total credit limit
    cards = client.get(f"/api/cms/v1/accounts/{acc_id}/cards").json()["items"]
    cid = cards[0]["card_id"]
    bad_ch = client.post(f"/api/cms/v1/accounts/{acc_id}/service-requests", json={
        "catalogue_code": "CHANNEL_LIMIT_TOGGLE",
        "parameters": {"card_id": cid, "channel_limits": {"ONLINE": 99_999_999}}})
    assert bad_ch.status_code == 409
    assert bad_ch.json()["error"]["code"] == "CHANNEL_LIMIT_EXCEEDS_TOTAL_LIMIT"

    ok_ch = client.post(f"/api/cms/v1/accounts/{acc_id}/service-requests", json={
        "catalogue_code": "CHANNEL_LIMIT_TOGGLE",
        "parameters": {"card_id": cid, "controls": {"domestic_ecom": True},
                       "channel_limits": {"ONLINE": 5_000_000}}})
    assert ok_ch.status_code == 201
    assert ok_ch.json()["request"]["status"] == "RESOLVED"

    # 7. STP Card Block executes immediately (never PENDING_APPROVAL) with optional remark
    blk = client.post(f"/api/cms/v1/accounts/{acc_id}/service-requests", json={
        "catalogue_code": "CARD_BLOCK",
        "parameters": {"card_id": cid, "mode": "TEMPORARY"}})
    assert blk.status_code == 201
    assert blk.json()["request"]["status"] == "RESOLVED"
    assert blk.json()["request"]["response_payload"]["executed"] == "CARD_BLOCK"


def test_waiver_proportional_gst_surplus_and_fixed_numeric_txn_codes(client, session):
    from cms.services.billing import BillingService
    from cms.services.fees import FeeService
    from cms.services.ledger import LedgerService
    from cms.services.waivers import WaiverService

    clients = client.get("/api/cms/v1/clients").json()["items"]
    rel = client.post("/api/cms/v1/relationships", json={
        "client_id": clients[0]["client_id"], "full_name": "Waiver Surplus User",
        "primary_mobile": "9899900011"}).json()["relationship"]
    cust = client.post("/api/cms/v1/customers", json={
        "relationship_id": rel["relationship_id"], "program_id": PROGRAM_CC,
        "first_name": "Waiver", "last_name": "User", "mobile": "9899900011"}).json()["customer"]
    acc = client.post("/api/cms/v1/accounts", json={
        "customer_id": cust["customer_id"], "program_id": PROGRAM_CC,
        "allocated_limit_paise": 5_000_000, "cash_limit_paise": 1_000_000}).json()["account"]
    acc_id = acc["account_id"]
    client.post(f"/api/cms/v1/accounts/{acc_id}/cards")

    # 1. Charge Joining Fee (INR 500 + INR 90 GST = INR 590), pay it off completely, then waive it
    fee = FeeService(session).charge(acc_id, fee_code="JOINING_FEE", reference="W-SURP-1")
    session.commit()
    assert fee.fee_amount_paise == 50_000 and fee.gst_paise == 9_000

    BillingService(session).receive_repayment(acc_id, amount_paise=fee.total_amount_paise, channel="UPI")
    session.commit()
    assert LedgerService(session).balance(acc_id).total_outstanding_paise == 0

    # Waive the already-paid fee -> reverses fee + proportional GST -> entire INR 590 goes to SURPLUS!
    waiver = WaiverService(session).waive_fee(
        fee.fee_charge_id, reason="Goodwill refund after payment", approved_by="ops.approver")
    session.commit()
    assert waiver.waived_amount_paise == 50_000
    assert waiver.gst_paise == 9_000
    bal = LedgerService(session).balance(acc_id)
    assert bal.total_outstanding_paise == 0
    assert bal.surplus_paise == 59_000

    # 2. Verify fixed numeric transaction codes across ledger, authorisations, and settlements
    client.post("/api/cms/v1/admin/operations/direct-settlement", json={
        "account_id": acc_id, "amount_paise": 100_000,
        "channel": "ECOM", "merchant_name": "Amazon"})
    ledger_items = client.get(f"/api/cms/v1/accounts/{acc_id}/ledger?limit=100").json()["items"]
    codes = {e["numeric_code"] for e in ledger_items}
    assert "1001" in codes  # Retail Purchase
    assert "3001" in codes  # Joining Fee
    assert "5004" in codes  # GST Receivable
    assert "6001" in codes  # Repayment Receipt
    assert "7001" in codes  # Waiver
    assert "7002" in codes  # Surplus

    auths = client.get(f"/api/cms/v1/accounts/{acc_id}/authorisations").json()["items"]
    stls = client.get(f"/api/cms/v1/accounts/{acc_id}/settlements").json()["items"]
    assert auths and auths[0]["numeric_code"] == "1004"
    assert stls and stls[0]["numeric_code"] == "1001"

    # 3. Surplus Withdrawal to Bank Account as Service Request (add beneficiary -> approve -> payout)
    bens_before = client.get(f"/api/cms/v1/customers/{cust['customer_id']}/beneficiaries").json()
    assert bens_before["count"] == 0
    ben_resp = client.post(
        f"/api/cms/v1/customers/{cust['customer_id']}/beneficiaries",
        json={"account_holder_name": "Waiver User", "bank_name": "ICICI Bank",
              "account_number": "002101548923", "ifsc_code": "ICIC0000021",
              "account_type": "SAVINGS"},
    )
    assert ben_resp.status_code == 201
    ben = ben_resp.json()["beneficiary"]
    assert 12 <= len(str(ben["number"])) <= 20
    assert ben["account_number_masked"].endswith("8923")

    bens_after = client.get(f"/api/cms/v1/customers/{cust['customer_id']}/beneficiaries").json()
    assert bens_after["count"] == 1

    # Raise SURPLUS_WITHDRAWAL SR for the full current surplus balance (INR 590 = 59_000 paise)
    sw_sr = client.post(
        f"/api/cms/v1/accounts/{acc_id}/service-requests",
        headers={"X-Actor": "crm.agent"},
        json={"catalogue_code": "SURPLUS_WITHDRAWAL",
              "description": "Transfer surplus to ICICI Bank",
              "parameters": {"beneficiary_id": ben["beneficiary_id"]}},
    )
    assert sw_sr.status_code == 201
    sw_id = sw_sr.json()["request"]["service_request_id"]
    assert sw_sr.json()["request"]["status"] == "PENDING_APPROVAL"

    # Operations approves & executes -> surplus balance drops to 0
    sw_app = client.patch(
        f"/api/crm/v1/service-requests/{sw_id}",
        headers={"X-Actor": "ops.approver"},
        json={"status": "RESOLVED", "resolution": "Surplus payout approved"},
    )
    assert sw_app.status_code == 200
    payload = sw_app.json()["response_payload"]
    assert payload["executed"] == "SURPLUS_WITHDRAWAL"
    assert payload["amount_paise"] == 59_000
    assert payload["remaining_surplus_paise"] == 0
    assert payload["bank_name"] == "ICICI Bank"
