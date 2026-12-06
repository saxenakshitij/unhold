from __future__ import annotations

from cms.seed import PROGRAM_CC, PROGRAM_CL


def _setup(client, mobile="9876500000"):
    """Create relationship → customer → account through the API."""
    client_row = client.get("/api/cms/v1/clients").json()["items"][0]
    client_id = client_row["client_id"]
    relationship = client.post("/api/cms/v1/relationships", json={
        "client_id": client_id, "full_name": "API Tester",
        "primary_mobile": mobile}).json()["relationship"]["relationship_id"]
    customer = client.post("/api/cms/v1/customers", json={
        "relationship_id": relationship, "program_id": PROGRAM_CC,
        "first_name": "API", "last_name": "Tester",
        "mobile": mobile}).json()["customer"]["customer_id"]
    account = client.post("/api/cms/v1/accounts", json={
        "customer_id": customer, "program_id": PROGRAM_CC,
        "allocated_limit_paise": 10_000_000,
        "cash_limit_paise": 2_500_000}).json()["account"]["account_id"]
    return {"relationship": relationship, "customer": customer, "account": account}


def _authorise_and_settle(client, account_id, amount=1_000_000):
    auth = client.post(f"/api/cms/v1/accounts/{account_id}/authorisations",
                       json={"amount_paise": amount, "merchant_name": "Test Merchant"})
    assert auth.status_code == 201, auth.text
    aid = auth.json()["authorisation"]["authorisation_id"]
    settlement = client.post(f"/api/cms/v1/authorisations/{aid}/settle", json={})
    assert settlement.status_code == 201, settlement.text
    return aid, settlement.json()


def test_health_and_openapi_cover_the_new_surfaces(client):
    assert client.get("/health").json()["status"] == "ok"
    spec = client.get("/openapi.json").json()
    blob = str(spec)
    for tag in ["Authorisation", "Settlement", "Waivers", "Customer Management",
                "Bill Management", "EMI and Loan Management", "Block Code Management"]:
        assert tag in blob


def test_client_product_program_hierarchy(client):
    clients = client.get("/api/cms/v1/clients").json()["items"]
    assert clients[0]["client_name"] == "Sunrise Small Finance Bank"

    products = client.get("/api/cms/v1/products").json()["items"]
    types = {p["product_type"] for p in products}
    assert {"CREDIT_CARD", "CREDIT_LINE", "PREPAID_CARD"} <= types
    assert {"PERSONAL_LOAN", "AUTO_LOAN", "HOME_LOAN"} <= types

    program = client.get(f"/api/cms/v1/programs/{PROGRAM_CC}").json()
    assert program["program"]["program_name"] == "Sapphiro Credit Card"
    assert program["program"]["product_id"] == "prd_card"


def test_program_capabilities_reflect_policies(client):
    card = client.get(f"/api/cms/v1/programs/{PROGRAM_CC}/capabilities").json()
    line = client.get(f"/api/cms/v1/programs/{PROGRAM_CL}/capabilities").json()
    assert card["can_lend"] is True
    assert line["can_lend"] is False        # no loan policy on the credit line
    assert len(card["fees"]) == 10
    assert {"WAIVER_FEE", "WAIVER_CHARGE", "WAIVER_EMI_INTEREST"} <= set(card["waivers"])


def test_policy_validation_rejects_a_bad_fee_method(client):
    r = client.post(f"/api/cms/v1/programs/{PROGRAM_CC}/policies", json={
        "policy_category": "FEE", "policy_code": "FINANCIAL_CHARGE_V2",
        "policy_name": "FC flat", "rules": {"fee_type": "FINANCIAL_CHARGE",
                                            "fee_method": "FLAT",
                                            "flat_amount_paise": 100},
        "effective_from": "2026-01-01"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "FEE_METHOD_NOT_ALLOWED"


def test_authorisation_has_no_ledger_effect(client):
    ids = _setup(client)
    auth = client.post(f"/api/cms/v1/accounts/{ids['account']}/authorisations",
                       json={"amount_paise": 2_000_000})
    assert auth.status_code == 201
    body = auth.json()
    assert body["ledger_effect"] == "none"
    assert body["limits"]["account_hold_limit_paise"] == 2_000_000

    ledger = client.get(f"/api/cms/v1/accounts/{ids['account']}/ledger").json()
    assert ledger["count"] == 0
    balance = client.get(f"/api/cms/v1/accounts/{ids['account']}/balance").json()
    assert balance["total_outstanding_paise"] == 0
    assert balance["authorised_paise"] == 2_000_000


def test_settlement_posts_and_reads_back(client):
    ids = _setup(client)
    aid, settlement = _authorise_and_settle(client, ids["account"], 1_500_000)

    assert settlement["settlement"]["status"] == "POSTED"
    assert settlement["settlement"]["authorisation_id"] == aid
    codes = {e["ledger_code"]: e for e in settlement["entries"]}
    assert codes["PRINCIPAL"]["direction"] == "D"
    assert codes["MERCHANT_PAYABLE"]["direction"] == "C"

    voucher = client.get(f"/api/cms/v1/vouchers/{settlement['voucher_id']}").json()
    assert voucher["total_debit_paise"] == voucher["total_credit_paise"] == 1_500_000
    # The transaction page tells customer-side lines from the bank's own books.
    legs = {e["ledger_code"]: e for e in voucher["entries"]}
    assert legs["PRINCIPAL"]["customer_side"] is True
    assert legs["MERCHANT_PAYABLE"]["customer_side"] is False

    books = {b["ledger_code"]: b for b in
             client.get(f"/api/cms/v1/accounts/{ids['account']}/ledgers").json()["books"]}
    assert books["PRINCIPAL"]["balance_paise"] == 1_500_000
    assert books["PRINCIPAL"]["account_class"] == "ASSET"
    assert books["MERCHANT_PAYABLE"]["account_class"] == "LIABILITY"


def test_sub_ledger_endpoint_returns_its_own_entries(client):
    ids = _setup(client)
    _authorise_and_settle(client, ids["account"], 700_000)
    book = client.get(
        f"/api/cms/v1/accounts/{ids['account']}/ledgers/GST_CGST").json()
    assert book["book"]["debit_total_paise"] == 0
    assert book["entries"] == []

    principal = client.get(
        f"/api/cms/v1/accounts/{ids['account']}/ledgers/PRINCIPAL").json()
    assert len(principal["entries"]) == 1
    assert principal["entries"][0]["transaction_amount_paise"] == 700_000


def test_idempotent_settlement(client):
    ids = _setup(client)
    auth = client.post(f"/api/cms/v1/accounts/{ids['account']}/authorisations",
                       json={"amount_paise": 900_000}).json()
    aid = auth["authorisation"]["authorisation_id"]
    headers = {"Idempotency-Key": "settle-1"}
    first = client.post(f"/api/cms/v1/authorisations/{aid}/settle", json={},
                        headers=headers)
    after_first = client.get(f"/api/cms/v1/accounts/{ids['account']}/ledger").json()
    second = client.post(f"/api/cms/v1/authorisations/{aid}/settle", json={},
                         headers=headers)
    assert first.json()["settlement"]["settlement_id"] == \
        second.json()["settlement"]["settlement_id"]
    assert second.json()["replayed"] is True

    # The replay posts nothing: the purchase voucher (principal + merchant payable)
    # and the rewards accrual voucher (liability + expense) appear once each.
    ledger = client.get(f"/api/cms/v1/accounts/{ids['account']}/ledger").json()
    # One purchase pair and one reward-earn pair, not two of each.
    codes = sorted(e["ledger_code"] for e in ledger["items"])
    assert codes == ["MERCHANT_PAYABLE", "PRINCIPAL", "REWARDS_EXPENSE", "REWARDS_LIABILITY"]


def test_fee_charge_and_gst_split_over_the_api(client):
    ids = _setup(client)
    fee = client.post(f"/api/cms/v1/accounts/{ids['account']}/fees",
                      json={"fee_code": "ANNUAL_MEMBERSHIP_FEE"})
    assert fee.status_code == 201, fee.text
    body = fee.json()["fee"]
    assert body["fee_amount_paise"] == 99_900
    assert body["cgst_paise"] + body["sgst_paise"] == body["gst_paise"] == 17_982
    assert body["igst_paise"] == 0


def test_waiver_denied_above_policy_cap(client):
    ids = _setup(client)
    fee = client.post(f"/api/cms/v1/accounts/{ids['account']}/fees",
                      json={"fee_code": "LOAN_PROCESSING_FEE",
                            "base_amount_paise": 10_000_000}).json()["fee"]
    eligibility = client.get(
        f"/api/cms/v1/fees/{fee['fee_charge_id']}/waiver-eligibility").json()
    assert eligibility["eligible"] is False
    assert eligibility["reason"] == "POLICY_DENIED"

    waiver = client.post(f"/api/cms/v1/fees/{fee['fee_charge_id']}/waive", json={
        "reason": "too big", "approved_by": "approver.one"})
    assert waiver.status_code == 403
    assert waiver.json()["error"]["code"] == "POLICY_DENIED"


def test_service_request_flow(client):
    ids = _setup(client)
    created = client.post("/api/crm/v1/service-requests", json={
        "customer_id": ids["customer"], "account_id": ids["account"],
        "category": "REQUEST", "request_type": "FEE_WAIVER",
        "subject": "Waiver request", "priority": "HIGH"})
    assert created.status_code == 201
    request_id = created.json()["request"]["service_request_id"]

    illegal = client.patch(f"/api/crm/v1/service-requests/{request_id}",
                           json={"status": "RESOLVED"})
    assert illegal.status_code == 409
    assert illegal.json()["error"]["code"] == "RESOLUTION_REQUIRED"

    # Maker-checker: creator cannot self-approve a pending NSTP request
    self_approve = client.patch(f"/api/crm/v1/service-requests/{request_id}",
                                json={"status": "RESOLVED", "resolution": "Done"})
    assert self_approve.status_code == 403
    assert self_approve.json()["error"]["code"] == "MAKER_CHECKER_VIOLATION"

    resolved = client.patch(f"/api/crm/v1/service-requests/{request_id}",
                            headers={"X-Actor": "ops.approver"},
                            json={"status": "RESOLVED", "resolution": "Done"})
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "RESOLVED"


def test_support_context_is_one_call(client):
    ids = _setup(client)
    _authorise_and_settle(client, ids["account"], 400_000)
    context = client.get(f"/api/crm/v1/accounts/{ids['account']}/context").json()
    assert context["customer"]["customer_id"] == ids["customer"]
    assert context["relationship"]["relationship_id"] == ids["relationship"]
    assert any(b["ledger_code"] == "PRINCIPAL" and b["entry_count"] == 1
               for b in context["books"])
    assert context["balance"]["total_outstanding_paise"] == 400_000


def test_relationship_can_hold_customers_in_two_programs(client):
    ids = _setup(client, mobile="9876500001")
    second = client.post("/api/cms/v1/customers", json={
        "relationship_id": ids["relationship"], "program_id": PROGRAM_CL,
        "first_name": "API", "last_name": "Tester", "mobile": "9876500001"})
    assert second.status_code == 201, second.text

    duplicate = client.post("/api/cms/v1/customers", json={
        "relationship_id": ids["relationship"], "program_id": PROGRAM_CL,
        "first_name": "API", "last_name": "Tester", "mobile": "9876500001"})
    assert duplicate.status_code == 409

    profile = client.get(
        f"/api/cms/v1/customers/{ids['customer']}/profile").json()
    assert len(profile["customers"]) == 2


def test_individual_ledger_rows_have_no_due_amount(client):
    """Due amount belongs to the main ledger only."""
    ids = _setup(client, mobile="9876500002")
    _authorise_and_settle(client, ids["account"], 400_000)

    sub = client.get(f"/api/cms/v1/accounts/{ids['account']}/ledgers/PRINCIPAL").json()
    assert sub["entries"]
    assert "due_amount_paise" not in sub["entries"][0]
    assert sub["entries"][0]["transaction_amount_paise"] == 400_000
    # the book itself carries debits, credits and a balance, nothing else
    assert set(sub["book"]) >= {"ledger_code", "debit_total_paise",
                               "credit_total_paise", "balance_paise"}
    assert "due_amount_paise" not in sub["book"]

    main = client.get(f"/api/cms/v1/accounts/{ids['account']}/ledger").json()
    principal = next(x for x in main["items"] if x["ledger_code"] == "PRINCIPAL")
    assert principal["due_amount_paise"] == 400_000


def test_cycle_dates_endpoint_lists_the_program_calendar(client):
    ids = _setup(client, mobile="9876500003")
    calendar = client.get(
        f"/api/cms/v1/accounts/{ids['account']}/cycle-dates").json()
    assert calendar["count"] > 10
    assert calendar["next_cycle_date"]
    statuses = {item["status"] for item in calendar["items"]}
    assert "NEXT" in statuses
    assert all(item["date"] for item in calendar["items"])


def test_job_schedule_is_exposed_over_the_api(client):
    schedule = client.get("/api/cms/v1/jobs/schedule").json()
    day_types = {block["day_type"]: block["jobs"] for block in schedule["day_types"]}
    assert set(day_types) == {"NORMAL", "BILLING_CYCLE_END",
                              "PAYMENT_DUE_DATE", "REAL_DUE_DATE"}
    assert [j["job_code"] for j in day_types["BILLING_CYCLE_END"]][:4] == [
        "EOD_SNAPSHOT_BALANCES", "FINANCIAL_CHARGE_ACCRUAL",
        "FINANCIAL_CHARGE_LIQUIDATION", "BILL_GENERATION"]
    assert day_types["PAYMENT_DUE_DATE"][-2]["job_code"] == "LATE_PAYMENT_CHARGE_ACCRUAL"
    assert day_types["REAL_DUE_DATE"][-2]["job_code"] == "LATE_PAYMENT_CHARGE_LIQUIDATION"
    assert all(jobs[-1]["job_code"] == "SURPLUS_REFUND_SCAN" for jobs in day_types.values())


def test_day_type_endpoint_and_eod_run(client):
    resolved = client.get("/api/cms/v1/jobs/day-type",
                          params={"business_date": "2026-11-20"}).json()
    assert resolved["day_type"] in {"NORMAL", "BILLING_CYCLE_END",
                                    "PAYMENT_DUE_DATE", "REAL_DUE_DATE"}

    run = client.post("/api/cms/v1/jobs/run-eod",
                      json={"business_date": "2026-11-20"})
    assert run.status_code == 201, run.text
    body = run.json()["day_run"]
    assert body["status"] == "EOD_COMPLETED"
    assert all(job["phase"] == "EOD" for job in body["jobs"])

    again = client.post("/api/cms/v1/jobs/run-eod",
                        json={"business_date": "2026-11-20"})
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "EOD_ALREADY_COMPLETE"


def test_sod_over_the_api_requires_eod(client):
    response = client.post("/api/cms/v1/jobs/run-sod",
                           json={"business_date": "2026-12-30"})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "EOD_NOT_RUN"


def test_delinquency_buckets_endpoint(client):
    ids = _setup(client, mobile="9876500004")
    _authorise_and_settle(client, ids["account"], 900_000)
    client.post(f"/api/cms/v1/accounts/{ids['account']}/fees",
                json={"fee_code": "JOINING_FEE"})
    client.post(f"/api/cms/v1/accounts/{ids['account']}/bills/run", json={})
    client.post(f"/api/cms/v1/accounts/{ids['account']}/delinquency/run", json={})

    buckets = client.get(
        f"/api/cms/v1/accounts/{ids['account']}/delinquency/buckets").json()
    assert buckets["count"] == 1
    item = buckets["items"][0]
    assert item["principal_paise"] == 900_000
    assert item["fee_paise"] == 50_000
    assert item["gst_paise"] == 9_000
    assert item["total_paise"] == 959_000
    assert item["max_dpd"] >= 0
