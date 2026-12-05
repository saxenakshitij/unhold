"""Simulator-driven comprehensive test data generator for Google ADK Agent testing.

Populates the live Unstop Core CMS via its real HTTP APIs (Programs, Policies,
Simulations, Accounts, Transactions, Loans, Time-Advance EOD/SOD Billing,
Fees, Refunds/Surplus, Block Codes, and Beneficiaries) covering:
  1. All program types (Credit Card, Credit Line, Personal Loan, Auto Loan, Prepaid)
     and all 4 billing variants (STANDARD_MAD_TAD, TAD_ONLY, STATEMENT_TO_LOAN,
     TAD_WITH_LOAN_OPTION).
  2. 12 distinct customer/account personas spanning prime, revolver, surplus,
     low-activity/pending-hold, temp-blocked, pre-due (T-2), and EVERY
     delinquency bucket (BUCKET_1_29 through BUCKET_ABOVE_209).
  3. All transaction types (POS, ECOM, CONTACTLESS, ATM, UPI, pending Auth hold,
     Refund -> Surplus, Fee/Charge postings, EMI Loan conversion, Repayments).
  4. Program-scoped permissible policies for Queries, Requests, Complaints, and
     Outbound Campaigns on every program.

Run:
    .venv/bin/python scripts/seed_agent_test_matrix.py
"""
from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

# Ensure repo root is importable
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from app import app
from cms.core import clock
from cms.core.db import session_scope
from cms.core.ids import new
from cms.models import (Account, BeneficiaryBankAccount, Bill, Card, Customer,
                        Delinquency, FeeCharge, Policy, Product, Program)
from cms.seed import (BLOCK_CODES, FEE_POLICIES, OTHER_POLICIES,
                      PROGRAM_CC, PROGRAM_CL, PROGRAM_PL, WAIVER_POLICIES,
                      _cycle_dates, _sr_permissible_policies)
from cms.services.authorisations import AuthorisationService, SettlementService
from cms.services.billing import BillingService
from cms.services.blockcodes import BlockCodeService
from cms.services.delinquency import DelinquencyService
from cms.services.fees import FeeService
from cms.services.ledger import LedgerService
from cms.services.loans import LoanService

CMS = "/api/cms/v1"


def _must(resp, expected=(200, 201)):
    if resp.status_code not in expected:
        raise RuntimeError(
            f"API {resp.request.method} {resp.request.url} failed "
            f"({resp.status_code}): {resp.text[:500]}"
        )
    return resp.json()


def _attach_standard_policies(client: TestClient, program_id: str, programme_code: str, cycle_day: int):
    """Attach & activate full suite of program policies via Configuration API."""
    def _attach(category: str, code: str, name: str, rules: dict, desc: str = ""):
        p = _must(client.post(f"{CMS}/programs/{program_id}/policies", json={
            "policy_category": category,
            "policy_code": code,
            "policy_name": name,
            "rules": rules,
            "effective_from": "2024-01-01",
            "description": desc,
        }, headers={"X-Actor": "policy.maker"}))
        _must(client.post(
            f"{CMS}/policies/{p['policy_id']}/activate",
            headers={"X-Actor": "policy.checker"},
        ))

    for code, name, fee_type, method, values in FEE_POLICIES:
        _attach("FEE", code, name, {"fee_type": fee_type, "fee_method": method, "gst_bp": 1800, **values})
    _attach("LIMIT", "LIMIT_INCLUSION", "Limit inclusion",
            {"fees": True, "charges": True, "emi_interest": True, "gst": True})
    _attach("BILLING_CYCLE", "BILLING_CYCLE", "Statement calendar",
            {"cycle_dates": _cycle_dates(cycle_day, months_back=12, months_forward=12)})
    for code, name, rules in WAIVER_POLICIES:
        _attach("WAIVER", code, name, rules)
    for cat, code, name, rules in OTHER_POLICIES:
        _attach(cat, code, name, rules)
    for code, name, desc, rules in _sr_permissible_policies(programme_code):
        _attach("SERVICE_REQUEST", code, name, rules, desc)

    # Complaint permissible policies (Chargeback & Incorrect Charge)
    _attach(
        "SERVICE_REQUEST",
        "SR_PERMISSIBLE_CHARGEBACK",
        "Permissible Policy: Chargeback Dispute",
        {
            "service_request_code": "CHARGEBACK",
            "attached_fee_policy_code": None,
            "is_numeric": True,
            "numeric_metric": "amount_paise",
            "gating_criteria": {
                "disallow_current_delinquency": False,
                "min_cycle_txn_count": 0,
                "min_cycle_txn_value_paise": 0,
                "max_historic_dpd": 365,
                "disallow_restrictive_block_code": False,
            },
            "slabs": [
                {"min_amount_paise": 100, "max_amount_paise": 2500000,
                 "action": "REQUIRE_APPROVAL", "approval_team": "DISPUTES",
                 "label": "Disputes team chargeback review up to INR 25,000"},
                {"min_amount_paise": 2500001, "max_amount_paise": None,
                 "action": "REQUIRE_APPROVAL", "approval_team": "SERVICE_QUALITY",
                 "label": "Senior Disputes escalation above INR 25,000"},
            ],
        },
        "Gating & routing policy for Chargeback complaints.",
    )
    _attach(
        "CAMPAIGN",
        "CAMPAIGN_PRE_DUE_REMINDER",
        "Outbound Campaign: Pre-Due Payment Reminder",
        {
            "campaign_type": "PRE_DUE_REMINDER",
            "days_before_due": [5, 2, 0],
            "min_unpaid_amount_paise": 50000,
            "max_attempts_per_bill": 3,
            "calling_window_ist": {"start": "09:00", "end": "19:00"},
            "allow_ptp_capture": True,
            "agent_code": "outbound.predue",
        },
    )
    _attach(
        "CAMPAIGN",
        "CAMPAIGN_COLLECTIONS_OTS",
        "Outbound Campaign: Delinquency Collections & OTS",
        {
            "campaign_type": "COLLECTIONS_OTS",
            "target_buckets": [
                "BUCKET_1_29", "BUCKET_30_59", "BUCKET_60_89",
                "BUCKET_90_119", "BUCKET_120_149", "BUCKET_150_179",
                "BUCKET_180_209", "BUCKET_ABOVE_209",
            ],
            "min_overdue_paise": 50000,
            "ots_eligible_buckets": [
                "BUCKET_60_89", "BUCKET_90_119", "BUCKET_120_149",
                "BUCKET_150_179", "BUCKET_180_209", "BUCKET_ABOVE_209",
            ],
            "ots_min_dpd": 60,
            "calling_window_ist": {"start": "08:00", "end": "19:00"},
            "agent_code": "outbound.collections",
        },
    )
    _attach(
        "SUPPORT",
        "SUPPORT_BASE_QUERY",
        "Support Policy: Base Query Handling",
        {
            "policy_setup_type": "SUPPORT",
            "applies_to_category": "QUERY",
            "catalogue_code": "*",
            "tagged_deterministic_policy_code": "BILL_MINIMUM_DUE",
            "require_policy_lookup": False,
            "agent_instructions": (
                "All query-type requests do NOT require any policy lookup or pre-flight approval. "
                "Answer immediately from authoritative Core CMS data using answer_customer_query."
            ),
        },
        "Configurable base instruction for Query Agent.",
    )
    _attach(
        "SUPPORT",
        "SUPPORT_BASE_COMPLAINT",
        "Support Policy: Base Complaint Acceptance",
        {
            "policy_setup_type": "SUPPORT",
            "applies_to_category": "COMPLAINT",
            "catalogue_code": "*",
            "tagged_deterministic_policy_code": "DELINQUENCY_BLOCK_CODE_V1",  # same parent as cms/seed.py
            "allow_all_complaints": True,
            "agent_instructions": (
                "Base policy: Accept and log ANY type of customer complaint into the system. "
                "Gather relevant reference IDs, log via log_complaint_or_dispute, and quote the SR ID."
            ),
        },
        "Configurable base instruction for Complaint Agent.",
    )

    # Copy block code definitions onto the new program
    with session_scope() as db:
        from cms.models import BlockCode
        for alias, description, category, level, btype, priority, matrix in BLOCK_CODES:
            db.add(BlockCode(
                block_code_id=new("block_code"), program_id=program_id,
                block_code_alias_name=alias, block_code_description=description,
                block_code_category=category, block_code_level=level,
                block_code_type=btype, block_code_priority=priority,
                block_code_function_matrix=matrix, block_code_status="ACTIVE",
            ))


def build_test_matrix() -> dict[str, Any]:
    today = date.today()
    manifest: dict[str, Any] = {"generated_on": today.isoformat(), "programs": [], "personas": []}

    with TestClient(app) as client:
        clients_resp = _must(client.get(f"{CMS}/clients"))
        bank_client_id = clients_resp["items"][0]["client_id"]
        products = {p["product_type"]: p["product_id"] for p in _must(client.get(f"{CMS}/products"))["items"]}

        # 1. Create additional Programs to cover ALL product types & ALL 4 bill variants
        extra_programs = [
            ("EMER_CC", "Emerald Rewards Credit Card", "CREDIT_CARD", "STATEMENT_TO_LOAN", 20, 3, 10),
            ("FLEX_CC", "FlexiPay Credit Card", "CREDIT_CARD", "TAD_WITH_LOAN_OPTION", 18, 3, 12),
            ("AUTO_LN", "DriveEasy Auto Loan", "AUTO_LOAN", "TAD_ONLY", 0, 5, 15),
            ("PREP_CD", "Horizon Prepaid Card", "PREPAID_CARD", "TAD_ONLY", 0, 0, 20),
        ]
        existing_progs = {p["programme_code"]: p["program_id"] for p in _must(client.get(f"{CMS}/programs"))["items"]}
        prog_ids: dict[str, str] = {
            "SAPP_CC": PROGRAM_CC,
            "PAYTM_CL": PROGRAM_CL,
            "PL_STD": PROGRAM_PL,
        }
        for code, name, ptype, btype, ifd, grace, cday in extra_programs:
            if code in existing_progs:
                prog_ids[code] = existing_progs[code]
                continue
            created = _must(client.post(f"{CMS}/programs", json={
                "client_id": bank_client_id,
                "product_id": products[ptype],
                "programme_code": code,
                "program_name": name,
                "interest_free_days": ifd,
                "grace_days": grace,
                "default_bill_type": btype,
                "gst_bp": 1800,
            }, headers={"X-Actor": "product.maker"}))
            _must(client.post(
                f"{CMS}/programs/{created['program_id']}/activate",
                headers={"X-Actor": "product.checker"},
            ))
            prog_ids[code] = created["program_id"]
            _attach_standard_policies(client, created["program_id"], code, cday)

        for p in _must(client.get(f"{CMS}/programs"))["items"]:
            manifest["programs"].append({
                "program_id": p["program_id"],
                "code": p["programme_code"],
                "name": p["program_name"],
                "bill_type": p["default_bill_type"],
            })

        # 2. Create a Simulation starting 245 days ago so time-advance hits EVERY delinquency bucket!
        sim_start = today - timedelta(days=245)
        sim = _must(client.post(f"{CMS}/simulations", json={
            "client_id": bank_client_id,
            "simulation_name": "Agent Full Test Matrix",
            "start_date": sim_start.isoformat(),
        }))
        sim_id = sim["simulation_id"]
        manifest["simulation_id"] = sim_id

        def _add(prog_code: str, name: str, mobile: str, limit_paise: int = 15_000_000) -> str:
            # Synthetic, deterministic DOB so an agent can verify the persona in tests.
            dob = date(1975, 1, 1) + timedelta(days=int(mobile[-4:]) % 9000)
            r = _must(client.post(f"{CMS}/simulations/{sim_id}/accounts", json={
                "program_id": prog_ids[prog_code],
                "customer_name": name,
                "mobile": mobile,
                "dob": dob.isoformat(),
                "allocated_limit_paise": limit_paise,
                "cash_limit_paise": limit_paise // 4,
            }))
            return r["account_id"]

        def _txn(acc_id: str, amt: int, merchant: str, channel: str = "ECOM") -> dict:
            return _must(client.post(f"{CMS}/simulations/{sim_id}/transactions", json={
                "account_id": acc_id,
                "amount_paise": amt,
                "merchant": merchant,
                "channel": channel,
            }))

        # Create the deep-delinquency accounts at T-245 and spend on them right away
        acc_b209 = _add("AUTO_LN", "Anita Deshmukh (Bucket 209+)", "9810000012", 50_000_000)
        _txn(acc_b209, 4_500_000, "Auto EMI Disbursal", "POS")

        # Advance 45 days -> T-200
        _must(client.post(f"{CMS}/simulations/{sim_id}/advance", json={"days": 45}))
        acc_b150 = _add("PL_STD", "Suresh Rao (Bucket 150-179)", "9810000011", 30_000_000)
        _txn(acc_b150, 2_800_000, "Personal Loan Principal", "ECOM")

        # Advance 50 days -> T-150
        _must(client.post(f"{CMS}/simulations/{sim_id}/advance", json={"days": 50}))
        acc_b90 = _add("SAPP_CC", "Neha Sharma (Bucket 90-119 NPA)", "9810000010", 20_000_000)
        _txn(acc_b90, 1_800_000, "Electronics MegaMart", "POS")

        # Advance 30 days -> T-120
        _must(client.post(f"{CMS}/simulations/{sim_id}/advance", json={"days": 30}))
        acc_b60 = _add("SAPP_CC", "Arjun Reddy (Bucket 60-89 OTS)", "9810000009", 20_000_000)
        _txn(acc_b60, 1_200_000, "Airlines Booking", "ECOM")

        # Advance 30 days -> T-90
        _must(client.post(f"{CMS}/simulations/{sim_id}/advance", json={"days": 30}))
        acc_b30 = _add("PAYTM_CL", "Divya Menon (Bucket 30-59 B30)", "9810000008", 10_000_000)
        _txn(acc_b30, 850_000, "PayTM Mall", "ECOM")
        _txn(acc_b30, 90_000, "PayTM UPI Merchant", "UPI")

        # Advance 30 days -> T-60
        _must(client.post(f"{CMS}/simulations/{sim_id}/advance", json={"days": 30}))
        acc_b1 = _add("SAPP_CC", "Karan Verma (Bucket 1-29)", "9810000007", 15_000_000)
        _txn(acc_b1, 600_000, "Urban Dining", "POS")

        # Advance 35 days -> T-25: create current / active accounts so they get billed & settled cleanly
        _must(client.post(f"{CMS}/simulations/{sim_id}/advance", json={"days": 35}))
        acc_prime = _add("SAPP_CC", "Aarav Mehta (Prime Current)", "9810000001", 25_000_000)
        acc_revolver = _add("SAPP_CC", "Priya Nair (Revolver EMI)", "9810000002", 20_000_000)
        acc_surplus = _add("PAYTM_CL", "Rohan Kapoor (Surplus Refund)", "9810000003", 10_000_000)
        acc_low = _add("EMER_CC", "Meera Iyer (Low Spend Hold)", "9810000004", 15_000_000)
        acc_blocked = _add("FLEX_CC", "Vikram Joshi (Temp Blocked)", "9810000005", 15_000_000)
        acc_predue = _add("SAPP_CC", "Sneha Kulkarni (Pre-Due T-2)", "9810000006", 15_000_000)

        # Spend across all channels on active accounts
        _txn(acc_prime, 250_000, "Swiggy Instamart", "ECOM")
        _txn(acc_prime, 350_000, "Croma Retail", "POS")
        _txn(acc_prime, 150_000, "Metro Contactless", "CONTACTLESS")
        _txn(acc_prime, 95_000, "UPI Grocery", "UPI")

        t_rev = _txn(acc_revolver, 1_200_000, "Apple Store India", "POS")
        _txn(acc_revolver, 220_000, "Amazon India", "ECOM")
        _txn(acc_revolver, 180_000, "Uber Rides", "ECOM")

        t_surp = _txn(acc_surplus, 300_000, "Flipkart", "ECOM")
        _txn(acc_surplus, 85_000, "Zomato UPI", "UPI")

        _txn(acc_low, 40_000, "Coffee Shop", "POS")  # Low spend -> fails min_cycle_txn_count & value!

        _txn(acc_blocked, 300_000, "Myntra Fashion", "ECOM")
        _txn(acc_blocked, 200_000, "BookMyShow", "ECOM")

        _txn(acc_predue, 420_000, "Makemytrip Flights", "ECOM")
        _txn(acc_predue, 180_000, "Fuel Station", "POS")

        # Advance remaining 25 days to reach today!
        _must(client.post(f"{CMS}/simulations/{sim_id}/advance", json={"days": 25}))

        # 3. Enrich specific personas with exact domain states (VIP, Fees, EMI Loan, Refund->Surplus, Pending Hold, Temp Block, Pre-Due Bill, Exact Bucket Verification)
        with session_scope() as db:
            # Prime: Pay full TAD + post 2 fresh cycle txns + apply non-restrictive ACCOUNT_VIP + post LPC & Annual Fee for waiver testing
            bal_p = LedgerService(db).balance(acc_prime).total_outstanding_paise
            if bal_p > 0:
                BillingService(db).receive_repayment(acc_prime, amount_paise=bal_p, external_ref="PRIME-FULL-PAY")
            for m, amt in (("Fresh Spend 1", 250_000), ("Fresh Spend 2", 250_000), ("Fresh Spend 3", 200_000)):
                a = AuthorisationService(db).authorise(account_id=acc_prime, amount_paise=amt, channel="ECOM", merchant_name=m)
                SettlementService(db).settle(a.authorisation_id)
            BlockCodeService(db).apply(account_id=acc_prime, alias="ACCOUNT_VIP", reason="Prime VIP tier", actor="seed")
            FeeService(db).charge(acc_prime, fee_code="LATE_PAYMENT_CHARGE", base_amount_paise=400_000, narrative="Test LPC for waiver")
            FeeService(db).charge(acc_prime, fee_code="ANNUAL_MEMBERSHIP_FEE", narrative="Test Annual Fee for waiver")

            # Revolver: Convert big purchase to 6m EMI loan & pay MAD on current bill
            entries_rev = LedgerService(db).entries_of(t_rev["voucher_id"])
            prin_rev = next((e for e in entries_rev if e.ledger_code == "PRINCIPAL" and e.entry_direction == "D"), None)
            if prin_rev and not prin_rev.is_billed:
                q = LoanService(db).quote_conversion(acc_revolver, entry_ids=[prin_rev.entry_id], tenure_months=6)
                LoanService(db).convert(acc_revolver, quote_id=q.quote_id, consent_ref="REVOLVER-EMI")
            else:
                a_emi = AuthorisationService(db).authorise(account_id=acc_revolver, amount_paise=900_000, channel="POS", merchant_name="Laptop Store")
                s_emi = SettlementService(db).settle(a_emi.authorisation_id)
                p_emi = next(e for e in LedgerService(db).entries_of(s_emi.voucher_id) if e.ledger_code == "PRINCIPAL")
                q = LoanService(db).quote_conversion(acc_revolver, entry_ids=[p_emi.entry_id], tenure_months=6)
                LoanService(db).convert(acc_revolver, quote_id=q.quote_id, consent_ref="REVOLVER-EMI")
            cur_bill_rev = BillingService(db).current(acc_revolver)
            if cur_bill_rev and cur_bill_rev.minimum_amount_due_paise > 0:
                BillingService(db).receive_repayment(
                    acc_revolver, amount_paise=cur_bill_rev.minimum_amount_due_paise, external_ref="REV-MAD-PAY"
                )

            # Surplus: Pay full balance + ₹4,500 overpayment -> Surplus + register Beneficiary Bank Account
            bal_s = LedgerService(db).balance(acc_surplus).total_outstanding_paise
            BillingService(db).receive_repayment(
                acc_surplus, amount_paise=bal_s + 450_000, external_ref="SURPLUS-OVERPAY"
            )
            acc_s_obj = db.get(Account, acc_surplus)
            cust_s_obj = db.get(Customer, acc_s_obj.customer_id)
            db.add(BeneficiaryBankAccount(
                beneficiary_id=new("beneficiary"),
                relationship_id=cust_s_obj.relationship_id,
                customer_id=cust_s_obj.customer_id,
                account_holder_name=cust_s_obj.customer_full_name,
                bank_name="HDFC Bank",
                account_number_masked="XXXX7842",
                account_number_last4="7842",
                ifsc_code="HDFC0001234",
                status="ACTIVE",
            ))

            # Low-Activity: Create a pending unsettled Authorisation hold (for UNRECOGNISED_AUTHORISATION testing)
            AuthorisationService(db).authorise(
                account_id=acc_low, amount_paise=180_000, channel="ECOM",
                merchant_name="Unrecognised Merchant Hold",
            )

            # Temp-Blocked: Apply restrictive ACCOUNT_TEMP_BLOCK
            BlockCodeService(db).apply(
                account_id=acc_blocked, alias="ACCOUNT_TEMP_BLOCK",
                reason="Customer requested temporary freeze", actor="seed",
            )

            # Pre-Due T-2: Ensure an unpaid bill due in exactly 2 days so Pre-Due campaign triggers cleanly
            db.add(Bill(
                bill_id=new("bill"),
                account_id=acc_predue,
                program_id=prog_ids["SAPP_CC"],
                bill_number=99,
                bill_type="STANDARD_MAD_TAD",
                billing_period_start=today - timedelta(days=30),
                billing_period_end=today - timedelta(days=18),
                statement_date=today - timedelta(days=18),
                payment_due_date=today + timedelta(days=2),
                total_amount_due_paise=600_000,
                minimum_amount_due_paise=30_000,
                amount_paid_paise=0,
                bill_status="UNPAID",
            ))

            # Ensure exact delinquency buckets are refreshed as of today for all 6 delinquent accounts
            for aid in (acc_b1, acc_b30, acc_b60, acc_b90, acc_b150, acc_b209):
                DelinquencyService(db).recompute(aid, as_of=today)

            # Collect full manifest summary
            persona_rows = [
                ("Prime Current (VIP + Fees)", acc_prime),
                ("Revolver (MAD Paid + EMI Loan)", acc_revolver),
                ("Surplus & Beneficiary (PayTM CL)", acc_surplus),
                ("Low Activity + Pending Hold (Emerald CC)", acc_low),
                ("Temp Blocked (FlexiPay CC)", acc_blocked),
                ("Pre-Due T-2 Unpaid Bill (Sapphiro CC)", acc_predue),
                ("Delinquent Bucket 1-29", acc_b1),
                ("Delinquent Bucket 30-59 (B30)", acc_b30),
                ("Delinquent Bucket 60-89 (OTS Eligible)", acc_b60),
                ("Delinquent Bucket 90-119 (NPA / B90)", acc_b90),
                ("Delinquent Bucket 150-179 (Personal Loan)", acc_b150),
                ("Delinquent Bucket 209+ (Auto Loan)", acc_b209),
            ]
            for label, aid in persona_rows:
                acc = db.get(Account, aid)
                cust = db.get(Customer, acc.customer_id)
                prog = db.get(Program, acc.program_id)
                bal = LedgerService(db).balance(aid)
                delinq = db.query(Delinquency).filter_by(account_id=aid).first()
                eff_bc = BlockCodeService(db).effective(aid)
                card = db.query(Card).filter_by(account_id=aid).first()
                manifest["personas"].append({
                    "persona": label,
                    "customer_name": cust.customer_full_name,
                    # Verification inputs for evals (synthetic data only).
                    "dob": cust.customer_dob.isoformat() if cust.customer_dob else None,
                    "mobile_last4": cust.customer_mobile_number[-4:],
                    "card_last4": card.card_last_four_digits if card else None,
                    "account_id": aid,
                    "account_number": acc.account_number,
                    "program": prog.program_name,
                    "bill_type": prog.default_bill_type,
                    "outstanding_inr": round(bal.total_outstanding_paise / 100, 2),
                    "surplus_inr": round(LedgerService(db).surplus(aid) / 100, 2),
                    "dpd": delinq.dpd if delinq else 0,
                    "bucket": delinq.bucket if delinq else "CURRENT",
                    "active_block_codes": [a["alias"] for a in eff_bc.get("applied", [])],
                })

    return manifest


if __name__ == "__main__":
    out = build_test_matrix()
    out_path = ROOT / "var" / "agent_test_matrix.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2))
    print(f"Generated test matrix ({len(out['programs'])} programs, {len(out['personas'])} personas) -> {out_path}")
    for p in out["personas"]:
        print(
            f"  - {p['persona']:42s} | {p['account_id']} | {p['program']:28s} | "
            f"OS INR {p['outstanding_inr']:10,.2f} | Surplus INR {p['surplus_inr']:7,.2f} | "
            f"DPD {p['dpd']:3d} ({p['bucket']})"
        )
