"""Reproducible synthetic seed.

One client, three products, two programs (a credit card and a credit line), and
four relationships - one of which holds customers in both programs, which is the
point of the relationship/customer split.

Every figure is illustrative. No live data, no real bank.

Run:  python -m cms.seed --reset
"""
from __future__ import annotations

import argparse
import random
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from cms.core.db import init_db, reset_db, session_scope
from cms.core.ids import new
from cms.domain.enums import BlockCodeAction as A
from cms.models import (AccountFormFactor, BlockCode, Card, Client,
                        LedgerEntry,
                        Policy, Product, Program, RequestCatalogue,
                        ServiceRequest, UpiHandle, VoiceAction,
                        VoiceAgent, VoiceSession)
from cms.services.accounts import AccountService
from cms.services.authorisations import AuthorisationService, SettlementService
from cms.services.billing import BillingService
from cms.services.customers import CustomerService
from cms.services.delinquency import DelinquencyService
from cms.services.fees import FeeService
from cms.services.ledger import LedgerService
from cms.services.breakdown import DEFAULT_TIERS
from cms.services.loans import LoanService

CLIENT_CODE = "SSFB"
PRODUCT_CC = "prd_card"
PRODUCT_CL = "prd_line"
PROGRAM_CC = "prog_sapphiro_cc"
PROGRAM_PL = "prog_personal_loan"
PRODUCT_PL = "prod_personal_loan"
PROGRAM_CL = "prog_paytm_cl"

ALL_ALLOWED = {a.value: True for a in A}


def _cycle_dates(day: int, *, months_back: int = 12, months_forward: int = 12) -> list[str]:
    """A client-published list of statement dates, one per month."""
    today = date.today()
    out = []
    for offset in range(-months_back, months_forward + 1):
        month = today.month + offset
        year = today.year + (month - 1) // 12
        month = (month - 1) % 12 + 1
        out.append(date(year, month, min(day, 28)).isoformat())
    return sorted(set(out))


def _last_on_or_before(dates: list[str], target: date) -> date:
    eligible = [d for d in dates if date.fromisoformat(d) <= target]
    return date.fromisoformat(eligible[-1])


def _deny(matrix: dict[str, bool], *actions: A) -> dict[str, bool]:
    out = dict(matrix)
    for action in actions:
        out[action.value] = False
    return out


FEE_POLICIES = [
    # code, name, type, method, values
    ("FOREIGN_CURRENCY_MARKUP", "Foreign currency markup", "FOREIGN_CURRENCY_MARKUP",
     "PERCENTAGE", {"percentage_bp": 350, "fee_class": "CHARGE"}),
    ("CONVENIENCE_FEE", "Convenience fee", "CONVENIENCE_FEE", "PERCENTAGE",
     {"percentage_bp": 100, "cap_paise": 50000, "fee_class": "FEE"}),
    ("LOAN_PROCESSING_FEE", "Loan processing fee", "LOAN_PROCESSING_FEE",
     "PERCENTAGE", {"percentage_bp": 200, "cap_paise": 300000}),
    ("LOAN_FORECLOSURE_FEE", "Loan foreclosure fee", "LOAN_FORECLOSURE_FEE",
     "PERCENTAGE", {"percentage_bp": 300}),
    ("LOAN_CANCELLATION_FEE", "Loan cancellation fee", "LOAN_CANCELLATION_FEE",
     "FLAT", {"flat_amount_paise": 50000}),
    ("CARD_REPLACEMENT_FEE", "Card replacement fee", "CARD_REPLACEMENT_FEE",
     "FLAT", {"flat_amount_paise": 14900}),
    ("LATE_PAYMENT_CHARGE", "Late payment charge", "LATE_PAYMENT_CHARGE", "SLAB",
     {"slabs": [
         {"upto_paise": 500000, "amount_paise": 10000},
         {"upto_paise": 2000000, "amount_paise": 35000},
         {"upto_paise": None, "amount_paise": 75000}]}),
    ("FINANCIAL_CHARGE", "Financial charge", "FINANCIAL_CHARGE", "PERCENTAGE",
     {"percentage_bp": 3600, "mad_paid_percentage_bp": 3600,
      "mad_unpaid_percentage_bp": 4200, "apr_bp": 2400, "apr_basis": "ANNUAL",
      "exclude_emi_principal": True}),
    ("JOINING_FEE", "Joining fee", "JOINING_FEE", "FLAT",
     {"flat_amount_paise": 50000}),
    ("ANNUAL_MEMBERSHIP_FEE", "Annual membership fee", "ANNUAL_MEMBERSHIP_FEE",
     "FLAT", {"flat_amount_paise": 99900}),
]

WAIVER_POLICIES = [
    ("WAIVER_FEE", "Fee waiver", {
        "conditions": {"all": [
            {"fact": "prior_waiver_count", "op": "lte", "value": 2},
            {"fact": "account_lifecycle", "op": "in",
             "value": ["ACTIVE", "DELINQUENT", "NPA"]},
        ]},
        "max_amount_paise": 200000}),
    ("WAIVER_CHARGE", "Charge waiver", {
        "conditions": {"all": [
            {"fact": "prior_waiver_count", "op": "lte", "value": 1},
        ]},
        "max_amount_paise": 100000}),
    ("WAIVER_EMI_INTEREST", "EMI interest waiver", {
        "conditions": {"all": [
            {"fact": "prior_waiver_count", "op": "lte", "value": 2},
            {"fact": "amount_paise", "op": "lte", "value": 300000},
        ]}}),
]

OTHER_POLICIES = [
    ("LOAN", "LOAN_STANDARD", "Standard EMI conversion", {
        "roi_bp": 4200,
        "day_count": "ACTUAL_365", "foreclosable": True, "cancellable": True,
        "tenures": [{"months": 3, "apr_bp": 2400},
                           {"months": 6, "apr_bp": 2319},
                           {"months": 9, "apr_bp": 2238},
                           {"months": 12, "apr_bp": 2157},
                           {"months": 15, "apr_bp": 2076},
                           {"months": 18, "apr_bp": 1995},
                           {"months": 21, "apr_bp": 1914},
                           {"months": 24, "apr_bp": 1833},
                           {"months": 27, "apr_bp": 1752},
                           {"months": 30, "apr_bp": 1671},
                           {"months": 33, "apr_bp": 1590},
                           {"months": 36, "apr_bp": 1509},
                           {"months": 39, "apr_bp": 1428},
                           {"months": 42, "apr_bp": 1347},
                           {"months": 45, "apr_bp": 1266},
                           {"months": 48, "apr_bp": 1200}],
        "min_tenure_months": 3, "max_tenure_months": 48,
        "min_amount_paise": 100000, "max_amount_paise": 50000000,
        "processing_fee_code": "LOAN_PROCESSING_FEE",
        "conditions": {"all": [
            {"fact": "dpd", "op": "lte", "value": 30},
            {"fact": "account_lifecycle", "op": "in", "value": ["ACTIVE", "DELINQUENT"]},
        ]}}),
    ("FORECLOSURE", "LOAN_FORECLOSURE", "Loan foreclosure", {
        "fee_code": "LOAN_FORECLOSURE_FEE", "min_seasoning_days": 0}),
    ("CANCELLATION", "LOAN_CANCELLATION", "Loan cancellation", {
        "fee_code": "LOAN_CANCELLATION_FEE", "window_days": 7}),
    ("BILL", "BILL_MINIMUM_DUE", "Minimum amount due", {
        "minimum_due": {"percentage_bp": 500, "floor_paise": 20000,
                        "max_percentage_of_tad_bp": 10000}}),
    ("DELINQUENCY", "DELINQUENCY_BLOCK_CODE_V1", "Progressive restriction by DPD", {
        "apply_map": [
            {"min_dpd": 30, "block_code_alias": "ACCOUNT_DELINQUENT_B30"},
            {"min_dpd": 90, "block_code_alias": "ACCOUNT_DELINQUENT_B90"}]}),
]


def _sr_permissible_policies(programme_code: str) -> list[tuple[str, str, str, dict]]:
    """Per-program permissible service request policies.

    Waiver policies are attached to each specific individual fee/charge policy.
    Numeric policies carry configurable slabs for AUTO_RESOLVE (STP) vs
    REQUIRE_APPROVAL routed to specific teams.
    """
    is_premium = programme_code == "SAPP_CC"
    auto_waiver_cap = 50000 if is_premium else 25000       # ₹500 vs ₹250
    ops_waiver_cap = 200000 if is_premium else 100000      # ₹2,000 vs ₹1,000

    policies: list[tuple[str, str, str, dict]] = [
        # ---- Individual Fee & Charge Waiver Permissible Policies ----
        ("SR_WAIVER_LATE_PAYMENT_CHARGE", "Permissible Policy: Late Payment Charge Waiver",
         "Gating criteria and waiver slabs attached to Late Payment Charge policy.", {
             "service_request_code": "FEE_WAIVER",
             "attached_fee_policy_code": "LATE_PAYMENT_CHARGE",
             "is_numeric": True,
             "numeric_metric": "requested_amount_paise",
             "agent_instructions": (
                 "RBI & Bank Policy (Late Payment Charge Waiver): Per RBI Master Direction, late fees apply only after the 3-day grace window "
                 "on the unpaid balance remaining after due date and are never capitalized with interest. "
                 "Before granting or logging a goodwill Late Payment Charge waiver, run check_permissible_policy: "
                 "(1) Account must have NO current delinquency (0 DPD today — overdue balance cleared), "
                 "(2) Maximum historic delinquency must NOT exceed 60 DPD, "
                 "(3) At least 2 purchase transactions totalling >= INR 2,000 in the current billing cycle, "
                 "(4) No restrictive block codes active. "
                 f"If eligible: auto-approve (STP) up to INR {auto_waiver_cap // 100}, route to Card Ops up to INR {ops_waiver_cap // 100}, "
                 f"or escalate to Collections above INR {ops_waiver_cap // 100}. "
                 "If any gating check fails, politely decline the waiver and state the exact policy reason returned by the tool."
             ),
             "gating_criteria": {
                 "disallow_current_delinquency": True,
                 "min_cycle_txn_count": 2,
                 "min_cycle_txn_value_paise": 200000,
                 "max_historic_dpd": 60,
                 "disallow_restrictive_block_code": True,
                 "allowed_block_codes": ["ACCOUNT_VIP"],
             },
             "slabs": [
                 {"min_amount_paise": 100, "max_amount_paise": auto_waiver_cap,
                  "action": "AUTO_RESOLVE", "approval_team": None,
                  "label": f"Auto-resolve up to INR {auto_waiver_cap // 100}"},
                 {"min_amount_paise": auto_waiver_cap + 1, "max_amount_paise": ops_waiver_cap,
                  "action": "REQUIRE_APPROVAL", "approval_team": "CARD_OPS",
                  "label": f"Card Ops approval up to INR {ops_waiver_cap // 100}"},
                 {"min_amount_paise": ops_waiver_cap + 1, "max_amount_paise": None,
                  "action": "REQUIRE_APPROVAL", "approval_team": "COLLECTIONS",
                  "label": f"Collections escalation above INR {ops_waiver_cap // 100}"},
             ],
         }),
        ("SR_WAIVER_ANNUAL_MEMBERSHIP_FEE", "Permissible Policy: Annual Membership Fee Waiver",
         "Gating criteria and waiver slabs attached to Annual Membership Fee policy.", {
             "service_request_code": "FEE_WAIVER",
             "attached_fee_policy_code": "ANNUAL_MEMBERSHIP_FEE",
             "is_numeric": True,
             "numeric_metric": "requested_amount_paise",
             "agent_instructions": (
                 "Before granting or logging an Annual Membership Fee waiver, verify via check_permissible_policy: "
                 "(1) ZERO past or current delinquency (0 DPD today and max historic DPD = 0), "
                 "(2) ALL previous bills must be paid in full (TOTAL_PAID — partial or MAD-only payments disqualify), "
                 f"(3) Minimum {3 if is_premium else 2} transactions totalling >= INR {(5000 if is_premium else 2500):,} in the billing cycle. "
                 "If eligible: auto-waive (STP) up to INR 999; route to Card Ops above INR 999. "
                 "If any check fails, politely decline and explain which eligibility requirement was not met."
             ),
             "gating_criteria": {
                 "disallow_current_delinquency": True,
                 "require_all_previous_bills_total_paid": True,
                 "min_cycle_txn_count": 3 if is_premium else 2,
                 "min_cycle_txn_value_paise": 500000 if is_premium else 250000,
                 "max_historic_dpd": 0,
                 "disallow_restrictive_block_code": True,
                 "allowed_block_codes": ["ACCOUNT_VIP"],
             },
             "slabs": [
                 {"min_amount_paise": 100, "max_amount_paise": 99900,
                  "action": "AUTO_RESOLVE", "approval_team": None,
                  "label": "Auto-waive full annual fee up to INR 999"},
                 {"min_amount_paise": 99901, "max_amount_paise": None,
                  "action": "REQUIRE_APPROVAL", "approval_team": "CARD_OPS",
                  "label": "Card Ops approval above INR 999"},
             ],
         }),
        ("SR_WAIVER_JOINING_FEE", "Permissible Policy: Joining Fee Waiver",
         "Gating criteria and waiver slabs attached to Joining Fee policy.", {
             "service_request_code": "FEE_WAIVER",
             "attached_fee_policy_code": "JOINING_FEE",
             "is_numeric": True,
             "numeric_metric": "requested_amount_paise",
             "agent_instructions": (
                 "Before waiving a Joining Fee, verify via check_permissible_policy: "
                 "(1) No past or current delinquency (0 historic DPD), "
                 "(2) All previous bills paid in full (TOTAL_PAID), "
                 "(3) At least 1 transaction >= INR 1,000 in the cycle. "
                 "Auto-waive (STP) up to INR 500; route to Card Ops above INR 500. Decline politely if gating fails."
             ),
             "gating_criteria": {
                 "disallow_current_delinquency": True,
                 "require_all_previous_bills_total_paid": True,
                 "min_cycle_txn_count": 1,
                 "min_cycle_txn_value_paise": 100000,
                 "max_historic_dpd": 0,
                 "disallow_restrictive_block_code": True,
                 "allowed_block_codes": ["ACCOUNT_VIP"],
             },
             "slabs": [
                 {"min_amount_paise": 100, "max_amount_paise": 50000,
                  "action": "AUTO_RESOLVE", "approval_team": None,
                  "label": "Auto-waive joining fee up to INR 500"},
                 {"min_amount_paise": 50001, "max_amount_paise": None,
                  "action": "REQUIRE_APPROVAL", "approval_team": "CARD_OPS",
                  "label": "Card Ops approval above INR 500"},
             ],
         }),
        ("SR_WAIVER_CONVENIENCE_FEE", "Permissible Policy: Convenience Fee Waiver",
         "Gating criteria and waiver slabs attached to Convenience Fee policy.", {
             "service_request_code": "FEE_WAIVER",
             "attached_fee_policy_code": "CONVENIENCE_FEE",
             "is_numeric": True,
             "numeric_metric": "requested_amount_paise",
             "agent_instructions": (
                 "Before waiving a Convenience Fee, verify via check_permissible_policy: "
                 "(1) No current delinquency (0 DPD today), (2) Max historic delinquency <= 30 DPD, "
                 "(3) At least 1 transaction >= INR 1,000 in the cycle. "
                 f"Auto-waive (STP) up to INR {auto_waiver_cap // 100}; route to Card Ops above. Decline with exact reason if gating fails."
             ),
             "gating_criteria": {
                 "disallow_current_delinquency": True,
                 "min_cycle_txn_count": 1,
                 "min_cycle_txn_value_paise": 100000,
                 "max_historic_dpd": 30,
                 "disallow_restrictive_block_code": True,
                 "allowed_block_codes": ["ACCOUNT_VIP"],
             },
             "slabs": [
                 {"min_amount_paise": 100, "max_amount_paise": auto_waiver_cap,
                  "action": "AUTO_RESOLVE", "approval_team": None,
                  "label": f"Auto-resolve up to INR {auto_waiver_cap // 100}"},
                 {"min_amount_paise": auto_waiver_cap + 1, "max_amount_paise": None,
                  "action": "REQUIRE_APPROVAL", "approval_team": "CARD_OPS",
                  "label": "Card Ops approval"},
             ],
         }),
        ("SR_WAIVER_FOREIGN_CURRENCY_MARKUP", "Permissible Policy: Forex Markup Waiver",
         "Gating criteria and waiver slabs attached to Foreign Currency Markup policy.", {
             "service_request_code": "FEE_WAIVER",
             "attached_fee_policy_code": "FOREIGN_CURRENCY_MARKUP",
             "is_numeric": True,
             "numeric_metric": "requested_amount_paise",
             "agent_instructions": (
                 "Before waiving Foreign Currency Markup, verify via check_permissible_policy: "
                 "(1) Zero past or current delinquency (max historic DPD = 0), "
                 "(2) All previous bills paid in full (TOTAL_PAID), "
                 "(3) At least 2 transactions totalling >= INR 3,000 in the cycle. "
                 f"Auto-waive (STP) up to INR {auto_waiver_cap // 100}; route to Card Ops above. Decline if any criterion fails."
             ),
             "gating_criteria": {
                 "disallow_current_delinquency": True,
                 "require_all_previous_bills_total_paid": True,
                 "min_cycle_txn_count": 2,
                 "min_cycle_txn_value_paise": 300000,
                 "max_historic_dpd": 0,
                 "disallow_restrictive_block_code": True,
                 "allowed_block_codes": ["ACCOUNT_VIP"],
             },
             "slabs": [
                 {"min_amount_paise": 100, "max_amount_paise": auto_waiver_cap,
                  "action": "AUTO_RESOLVE", "approval_team": None,
                  "label": f"Auto-resolve up to INR {auto_waiver_cap // 100}"},
                 {"min_amount_paise": auto_waiver_cap + 1, "max_amount_paise": None,
                  "action": "REQUIRE_APPROVAL", "approval_team": "CARD_OPS",
                  "label": "Card Ops approval"},
             ],
         }),
        ("SR_WAIVER_FINANCIAL_CHARGE", "Permissible Policy: Financial Charge Waiver",
         "Gating criteria and waiver slabs attached to Financial Charge policy.", {
             "service_request_code": "FEE_WAIVER",
             "attached_fee_policy_code": "FINANCIAL_CHARGE",
             "is_numeric": True,
             "numeric_metric": "requested_amount_paise",
             "agent_instructions": (
                 "Before waiving a Financial Charge, verify via check_permissible_policy: "
                 "(1) No current delinquency (0 DPD today), "
                 "(2) Maximum historic delinquency must NOT exceed 60 DPD, "
                 "(3) At least 2 transactions totalling >= INR 2,500 in the billing cycle. "
                 f"Auto-waive (STP) up to INR {auto_waiver_cap // 100}; Card Ops up to INR {ops_waiver_cap // 100}; "
                 f"Collections approval above INR {ops_waiver_cap // 100}. Decline politely if currently overdue or historic DPD > 60."
             ),
             "gating_criteria": {
                 "disallow_current_delinquency": True,
                 "min_cycle_txn_count": 2,
                 "min_cycle_txn_value_paise": 250000,
                 "max_historic_dpd": 60,
                 "disallow_restrictive_block_code": True,
                 "allowed_block_codes": ["ACCOUNT_VIP"],
             },
             "slabs": [
                 {"min_amount_paise": 100, "max_amount_paise": auto_waiver_cap,
                  "action": "AUTO_RESOLVE", "approval_team": None,
                  "label": f"Auto-resolve up to INR {auto_waiver_cap // 100}"},
                 {"min_amount_paise": auto_waiver_cap + 1, "max_amount_paise": ops_waiver_cap,
                  "action": "REQUIRE_APPROVAL", "approval_team": "CARD_OPS",
                  "label": f"Card Ops approval up to INR {ops_waiver_cap // 100}"},
                 {"min_amount_paise": ops_waiver_cap + 1, "max_amount_paise": None,
                  "action": "REQUIRE_APPROVAL", "approval_team": "COLLECTIONS",
                  "label": f"Collections approval above INR {ops_waiver_cap // 100}"},
             ],
         }),
        ("SR_WAIVER_CARD_REPLACEMENT_FEE", "Permissible Policy: Card Replacement Fee Waiver",
         "Gating criteria and waiver slabs attached to Card Replacement Fee policy.", {
             "service_request_code": "FEE_WAIVER",
             "attached_fee_policy_code": "CARD_REPLACEMENT_FEE",
             "is_numeric": True,
             "numeric_metric": "requested_amount_paise",
             "gating_criteria": {
                 "disallow_current_delinquency": True,
                 "min_cycle_txn_count": 1,
                 "min_cycle_txn_value_paise": 50000,
                 "max_historic_dpd": 30,
                 "disallow_restrictive_block_code": True,
                 "allowed_block_codes": ["ACCOUNT_VIP"],
             },
             "slabs": [
                 {"min_amount_paise": 100, "max_amount_paise": 50000,
                  "action": "AUTO_RESOLVE", "approval_team": None,
                  "label": "Auto-waive up to INR 500"},
                 {"min_amount_paise": 50001, "max_amount_paise": None,
                  "action": "REQUIRE_APPROVAL", "approval_team": "CARD_OPS",
                  "label": "Card Ops approval above INR 500"},
             ],
         }),
        ("SR_WAIVER_LOAN_PROCESSING_FEE", "Permissible Policy: Loan Processing Fee Waiver",
         "Gating criteria and waiver slabs attached to Loan Processing Fee policy.", {
             "service_request_code": "FEE_WAIVER",
             "attached_fee_policy_code": "LOAN_PROCESSING_FEE",
             "is_numeric": True,
             "numeric_metric": "requested_amount_paise",
             "gating_criteria": {
                 "disallow_current_delinquency": True,
                 "min_cycle_txn_count": 1,
                 "min_cycle_txn_value_paise": 100000,
                 "max_historic_dpd": 30,
                 "disallow_restrictive_block_code": True,
                 "allowed_block_codes": ["ACCOUNT_VIP"],
             },
             "slabs": [
                 {"min_amount_paise": 100, "max_amount_paise": 50000,
                  "action": "AUTO_RESOLVE", "approval_team": None,
                  "label": "Auto-waive up to INR 500"},
                 {"min_amount_paise": 50001, "max_amount_paise": None,
                  "action": "REQUIRE_APPROVAL", "approval_team": "LOAN_OPS",
                  "label": "Loan Ops approval above INR 500"},
             ],
         }),

        # ---- EMI Interest Waiver ----
        ("SR_PERMISSIBLE_INTEREST_WAIVER", "Permissible Policy: EMI Interest Waiver",
         "Gating criteria and approval slabs for EMI Interest Waiver service requests.", {
             "service_request_code": "INTEREST_WAIVER",
             "attached_fee_policy_code": None,
             "is_numeric": True,
             "numeric_metric": "requested_amount_paise",
             "gating_criteria": {
                 "disallow_current_delinquency": True,
                 "min_cycle_txn_count": 1,
                 "min_cycle_txn_value_paise": 100000,
                 "max_historic_dpd": 30,
                 "disallow_restrictive_block_code": True,
                 "allowed_block_codes": ["ACCOUNT_VIP"],
             },
             "slabs": [
                 {"min_amount_paise": 100, "max_amount_paise": 50000,
                  "action": "AUTO_RESOLVE", "approval_team": None,
                  "label": "Auto-waive EMI interest up to INR 500"},
                 {"min_amount_paise": 50001, "max_amount_paise": 250000,
                  "action": "REQUIRE_APPROVAL", "approval_team": "LOAN_OPS",
                  "label": "Loan Ops approval (INR 500.01 - 2,500)"},
                 {"min_amount_paise": 250001, "max_amount_paise": None,
                  "action": "REQUIRE_APPROVAL", "approval_team": "COLLECTIONS",
                  "label": "Collections senior approval above INR 2,500"},
             ],
         }),

        # ---- Credit Limit Increase ----
        ("SR_PERMISSIBLE_LIMIT_INCREASE", "Permissible Policy: Credit Limit Increase",
         "Gating criteria and numeric limit-increase slabs per program.", {
             "service_request_code": "LIMIT_INCREASE",
             "attached_fee_policy_code": None,
             "is_numeric": True,
             "numeric_metric": "requested_limit_paise",
             "gating_criteria": {
                 "disallow_current_delinquency": True,
                 "min_cycle_txn_count": 3 if is_premium else 2,
                 "min_cycle_txn_value_paise": 500000 if is_premium else 200000,
                 "max_historic_dpd": 0,
                 "disallow_restrictive_block_code": True,
                 "allowed_block_codes": ["ACCOUNT_VIP"],
             },
             "slabs": [
                 {"min_amount_paise": 100000, "max_amount_paise": 25000000 if is_premium else 10000000,
                  "action": "AUTO_RESOLVE", "approval_team": None,
                  "label": f"Instant STP up to INR {250000 if is_premium else 100000:,}"},
                 {"min_amount_paise": (25000000 if is_premium else 10000000) + 1,
                  "max_amount_paise": 50000000 if is_premium else 20000000,
                  "action": "REQUIRE_APPROVAL", "approval_team": "CARD_OPS",
                  "label": "Card Ops underwriting approval"},
                 {"min_amount_paise": (50000000 if is_premium else 20000000) + 1,
                  "max_amount_paise": None,
                  "action": "DENY", "approval_team": None,
                  "label": "Exceeds program maximum credit limit cap"},
             ],
         }),

        # ---- One Time Settlement (OTS) ----
        ("SR_PERMISSIBLE_ONE_TIME_SETTLEMENT", "Permissible Policy: One Time Settlement",
         "Gating criteria and settlement waiver slabs routed to Collections.", {
             "service_request_code": "ONE_TIME_SETTLEMENT",
             "attached_fee_policy_code": None,
             "is_numeric": True,
             "numeric_metric": "waiver_amount_paise",
             "gating_criteria": {
                 "disallow_current_delinquency": False,
                 "min_cycle_txn_count": 0,
                 "min_cycle_txn_value_paise": 0,
                 "max_historic_dpd": 365,
                 "disallow_restrictive_block_code": False,
                 "allowed_block_codes": ["ACCOUNT_DELINQUENT_B30", "ACCOUNT_DELINQUENT_B90"],
             },
             "slabs": [
                 {"min_amount_paise": 100, "max_amount_paise": 500000,
                  "action": "AUTO_RESOLVE", "approval_team": None,
                  "label": "Auto-approve OTS waiver up to INR 5,000"},
                 {"min_amount_paise": 500001, "max_amount_paise": 5000000,
                  "action": "REQUIRE_APPROVAL", "approval_team": "COLLECTIONS",
                  "label": "Collections team approval (INR 5,000.01 - 50,000)"},
                 {"min_amount_paise": 5000001, "max_amount_paise": None,
                  "action": "REQUIRE_APPROVAL", "approval_team": "SERVICE_QUALITY",
                  "label": "Executive / Credit Committee approval (> INR 50,000)"},
             ],
         }),
    ]

    # Card-specific permissible policies (Supplementary Card & Add-On Card)
    if programme_code in ("SAPP_CC", "PAYTM_CL"):
        policies.extend([
            ("SR_PERMISSIBLE_SUPPLEMENTARY_CARD", "Permissible Policy: Supplementary Card (Extra Card for Self)",
             "Extra card issued to the SAME primary cardholder over and above their existing card; shares existing credit limit.", {
                 "service_request_code": "SUPPLEMENTARY_CARD",
                 "attached_fee_policy_code": None,
                 "is_numeric": False,
                 "card_holder_scope": "SELF_PRIMARY_CUSTOMER",
                 "shares_existing_limit": True,
                 "agent_instructions": (
                     "SUPPLEMENTARY CARD (FOR SELF — NOT A RELATIVE): A supplementary card is an extra card issued to the SAME primary "
                     "cardholder over and above their existing card (e.g., separate card for subscriptions, travel, or spend segregation). "
                     "It shares the customer's existing credit limit and does NOT require relative/family details. "
                     "If the customer wants a card for a family member or relative (spouse, parent, child, sibling), use ADDON_CARD instead. "
                     "Always run check_permissible_policy first; if permitted, log SUPPLEMENTARY_CARD and confirm it shares the existing limit."
                 ),
                 "gating_criteria": {
                     "disallow_current_delinquency": True,
                     "min_cycle_txn_count": 1,
                     "min_cycle_txn_value_paise": 100000,
                     "max_historic_dpd": 0,
                     "disallow_restrictive_block_code": True,
                     "allowed_block_codes": ["ACCOUNT_VIP"],
                 },
                 "default_action": "AUTO_RESOLVE" if is_premium else "REQUIRE_APPROVAL",
                 "default_approval_team": None if is_premium else "CARD_OPS",
             }),
            ("SR_PERMISSIBLE_ADDON_CARD", "Permissible Policy: Add-On Card (For Family / Relative)",
             "Add-on card issued to an eligible immediate relative (Spouse, Parent, Adult Child, Sibling 18+); shares primary credit limit.", {
                 "service_request_code": "ADDON_CARD",
                 "attached_fee_policy_code": None,
                 "is_numeric": False,
                 "card_holder_scope": "IMMEDIATE_RELATIVE_18_PLUS",
                 "shares_existing_limit": True,
                 "max_addon_cards": 3,
                 "agent_instructions": (
                     "ADD-ON CARD (FOR A RELATIVE — NOT SELF): An add-on card is issued to an immediate family member "
                     "(Spouse, Parent, Adult Child, or Sibling aged 18+). Collect holder_name and relationship before logging. "
                     "Inform the customer per RBI Master Direction that the add-on card shares the primary credit limit and the "
                     "primary cardholder holds full legal and CIBIL liability for all add-on spends. "
                     "If the customer wants an extra card for themselves, use SUPPLEMENTARY_CARD instead."
                 ),
                 "gating_criteria": {
                     "disallow_current_delinquency": True,
                     "min_cycle_txn_count": 2,
                     "min_cycle_txn_value_paise": 250000,
                     "max_historic_dpd": 0,
                     "disallow_restrictive_block_code": True,
                     "allowed_block_codes": ["ACCOUNT_VIP"],
                 },
                 "default_action": "REQUIRE_APPROVAL",
                 "default_approval_team": "CARD_OPS",
             }),
            ("SR_PERMISSIBLE_CARD_UPGRADE", "Permissible Policy: Card Upgrade",
             "Who can move up the card variant ladder, and who approves it.", {
                 "service_request_code": "CARD_UPGRADE",
                 "attached_fee_policy_code": None,
                 "is_numeric": False,
                 "gating_criteria": {
                     "disallow_current_delinquency": True,
                     "max_historic_dpd": 0,
                     "min_account_age_days": 60,
                     "max_utilisation_pct": 80,
                     "disallow_restrictive_block_code": True,
                     "allowed_block_codes": ["ACCOUNT_VIP"],
                     "disallow_open_duplicate": True,
                     "cooldown_days": 180,
                 },
                 "default_action": "REQUIRE_APPROVAL",
                 "default_approval_team": "CARD_OPS",
                 "upgrade_path": ([
                     {"variant": "CLASSIC", "name": "Sapphiro Classic", "annual_fee_paise": 50000},
                     {"variant": "GOLD", "name": "Sapphiro Gold", "annual_fee_paise": 150000},
                     {"variant": "PLATINUM", "name": "Sapphiro Platinum", "annual_fee_paise": 500000},
                 ] if is_premium else [
                     {"variant": "CLASSIC", "name": "Credit Line Classic", "annual_fee_paise": 0},
                     {"variant": "SELECT", "name": "Credit Line Select", "annual_fee_paise": 49900},
                 ]),
                 "agent_instructions": (
                     "Explain that a new card with a new number is issued and the current card "
                     "stops working once the new one is activated. Quote the new annual fee."),
             }),
            ("SR_PERMISSIBLE_DOMESTIC_INTL_USAGE", "Permissible Policy: Domestic / International Usage",
             "Switching all domestic or all international channels on or off.", {
                 "service_request_code": "DOMESTIC_INTL_USAGE",
                 "attached_fee_policy_code": None,
                 "is_numeric": False,
                 "gating_criteria": {
                     "disallow_restrictive_block_code": True,
                     "allowed_block_codes": ["ACCOUNT_VIP"],
                 },
                 "default_action": "AUTO_RESOLVE",
                 "default_approval_team": None,
                 "agent_instructions": (
                     "Confirm which scope (domestic or international) and whether to switch it on "
                     "or off. Switching off is always allowed; remind the customer that switching "
                     "international on applies to ATM, POS, online and contactless together."),
             }),
        ])
    policies.extend([
        ("SR_PERMISSIBLE_ADDRESS_CHANGE", "Permissible Policy: Address Update",
         "How often a customer may change their address and who approves it.", {
             "service_request_code": "ADDRESS_CHANGE",
             "attached_fee_policy_code": None,
             "is_numeric": False,
             "gating_criteria": {
                 "disallow_open_duplicate": True,
                 "cooldown_days": 30,
                 "max_requests_count": 2,
                 "request_window_days": 180,
             },
             "default_action": "AUTO_RESOLVE",
             "default_approval_team": None,
             "agent_instructions": (
                 "Collect line 1, optional line 2, city, state and a 6-digit PIN code, and which "
                 "address it is (correspondence or permanent). Read the full address back before "
                 "logging the request."),
         }),
        ("SR_PERMISSIBLE_STATEMENT_RETRIGGER", "Permissible Policy: Statement Re-send",
         "How many times a statement e-mail can be re-sent.", {
             "service_request_code": "STATEMENT_RETRIGGER",
             "attached_fee_policy_code": None,
             "is_numeric": False,
             "gating_criteria": {
                 "max_requests_count": 3,
                 "request_window_days": 30,
             },
             "default_action": "AUTO_RESOLVE",
             "default_approval_team": None,
             "agent_instructions": (
                 "Re-send the latest statement unless the customer names a month. Tell them the "
                 "e-mail goes to their registered address and quote its masked form; if they want "
                 "it elsewhere, update the e-mail first."),
         }),
        # ---- High-Incident Market-Standard Bank Support, Query & Complaint Agent Policies ----
        ("SR_COMPLAINT_DISPUTE_CHARGEBACK", "Agent Complaint Policy: Unrecognized Transaction & Chargeback (RBI Zero-Liability)",
         "Market-standard Indian bank policy for unauthorized transactions, merchant double-billing, and chargebacks.", {
             "service_request_code": "CHARGEBACK",
             "attached_fee_policy_code": None,
             "is_numeric": False,
             "sla_resolution_days": 30,
             "rbi_zero_liability_window_days": 3,
             "shadow_credit_eligible": True,
             "cibil_reporting_paused_during_dispute": True,
             "default_action": "REQUIRE_APPROVAL",
             "default_approval_team": "DISPUTES",
             "agent_instructions": (
                 "RBI & Bank Dispute Policy: (1) If the customer reports an unauthorized/fraudulent transaction, IMMEDIATELY offer "
                 "to permanently block the compromised card first to stop further loss. (2) Inspect RECENT_TRANSACTIONS to identify "
                 "the exact entry_id and log the dispute/chargeback. (3) Reassure the customer: per RBI Zero-Liability guidelines, "
                 "reporting unauthorized transactions within 3 working days protects them from liability, shadow credit / dispute hold "
                 "applies while investigated, and disputed amounts are NOT reported as overdue to CIBIL/credit bureaus. "
                 "(4) Quote the 30-day resolution SLA and SR number."
             ),
         }),
        ("SR_SUPPORT_CARD_BLOCK_REPLACEMENT", "Agent Support Policy: Card Block & Replacement (Lost / Stolen / Damaged)",
         "Standard HDFC/ICICI/SBI Card policy for temporary card freeze vs permanent block and replacement dispatch.", {
             "service_request_code": "CARD_REPLACEMENT",
             "attached_fee_policy_code": "CARD_REPLACEMENT_FEE",
             "is_numeric": False,
             "dispatch_sla_business_days": 5,
             "fee_waived_on_fraud_or_premium": True,
             "default_action": "AUTO_RESOLVE",
             "default_approval_team": None,
             "agent_instructions": (
                 "Card Block & Replacement Policy: (1) Clarify whether the card is temporarily misplaced (use TEMP_CARD_BLOCK_UNBLOCK, "
                 "reversible anytime) or lost/stolen/compromised (use PERM_CARD_BLOCK_UNBLOCK — irreversible, stops all future spends immediately). "
                 "(2) Before logging CARD_REPLACEMENT, disclose the applicable replacement fee + 18% GST upfront (INR 0 for fraud-compromised "
                 "or Sapphiro premium cards) and confirm dispatch to the registered delivery address within 5-7 business days."
             ),
         }),
        ("SR_SUPPORT_EMI_CONVERSION_FORECLOSURE", "Agent Support Policy: EMI Conversion & Loan Foreclosure (RBI Disclosure)",
         "RBI-compliant transparent disclosure policy for converting retail spends to EMI and pre-closing loans.", {
             "service_request_code": "LOAN_CONVERSION",
             "attached_fee_policy_code": "LOAN_PROCESSING_FEE",
             "is_numeric": False,
             "min_eligible_txn_paise": 250000,
             "foreclosure_fee_pct": 3.0,
             "cooling_off_cancellation_days": 15,
             "default_action": "AUTO_RESOLVE",
             "default_approval_team": None,
             "agent_instructions": (
                 "RBI Transparent EMI Policy: Never describe an interest-bearing EMI as 'no-cost'. Before logging LOAN_CONVERSION, "
                 "disclose: (1) reducing-balance APR, (2) exact monthly EMI and tenure, (3) one-time non-refundable processing fee + 18% GST, "
                 "and (4) that equivalent credit limit is blocked and restored gradually as EMIs are paid. For LOAN_FORECLOSURE, "
                 "disclose the 3% foreclosure charge + GST on remaining principal (or zero fee if cancelled within the 15-day cooling-off window)."
             ),
         }),
        ("SR_QUERY_BILLING_INTEREST_APPORTIONMENT", "Agent Query Policy: Billing, Finance Charges & Payment Apportionment",
         "RBI Master Direction policy for explaining statement dues, MAD consequences, interest calculation, and payment order.", {
             "service_request_code": "FEE_EXPLANATION",
             "attached_fee_policy_code": None,
             "is_numeric": False,
             "grace_period_days": 3,
             "no_interest_on_fees": True,
             "default_action": "AUTO_RESOLVE",
             "default_approval_team": None,
             "agent_instructions": (
                 "Billing & Interest Query Policy: Always call answer_customer_query first to read exact billed/unbilled amounts and dates. "
                 "Clearly explain: (1) Paying only Minimum Amount Due (MAD) avoids late fees/delinquency but forfeits the interest-free period "
                 "on revolving balances and new spends; (2) Per RBI mandate, late fees apply only after the 3-day grace window on unpaid dues "
                 "and interest is NEVER charged on unpaid fees/taxes; (3) Repayments apportion strictly in order: Taxes/Fees -> Interest -> EMI -> Cash -> Retail."
             ),
         }),
    ])
    if programme_code != "PAYTM_CL":  # the credit line cannot lend
        policies.extend([
            ("SR_PERMISSIBLE_LOAN_CONVERSION", "Permissible Policy: EMI Conversion",
             "Who may convert purchases to EMI and how often.", {
                 "service_request_code": "LOAN_CONVERSION",
                 "attached_fee_policy_code": None,
                 "is_numeric": False,
                 "gating_criteria": {
                     "disallow_current_delinquency": True,
                     "disallow_restrictive_block_code": True,
                     "allowed_block_codes": ["ACCOUNT_VIP"],
                     "max_requests_count": 5,
                     "request_window_days": 30,
                 },
                 "default_action": "AUTO_RESOLVE",
                 "default_approval_team": None,
                 "agent_instructions": (
                     "Quote the tenure, monthly instalment, interest rate and processing fee "
                     "before converting, and get a clear yes from the customer."),
             }),
            ("SR_PERMISSIBLE_LOAN_FORECLOSURE", "Permissible Policy: Loan Foreclosure",
             "When an EMI or loan can be closed early.", {
                 "service_request_code": "LOAN_FORECLOSURE",
                 "attached_fee_policy_code": None,
                 "is_numeric": False,
                 "gating_criteria": {
                     "disallow_open_duplicate": True,
                     "disallow_restrictive_block_code": True,
                     "allowed_block_codes": ["ACCOUNT_VIP"],
                 },
                 "default_action": "AUTO_RESOLVE",
                 "default_approval_team": None,
                 "agent_instructions": (
                     "Quote the outstanding principal, any foreclosure charge and the total "
                     "payable today before closing the loan."),
             }),
        ])
    for _, _, _, rules in policies:
        if rules.get("service_request_code") == "ONE_TIME_SETTLEMENT":
            rules["gating_criteria"]["disallow_open_duplicate"] = True
            rules["agent_instructions"] = (
                "Offer settlement only when the customer states hardship. Quote the settlement "
                "amount and the payment date (15 days from approval) and explain that the account "
                "is closed and reported as settled once paid.")
    return policies


def _outreach_and_offer_policies(program, cc, cl, pl) -> list[tuple[str, str, str, dict]]:
    """Fraud-alert, card-activation and offer policies. Card programs only; the
    credit line gets the limit increase offer but cannot lend."""
    if program is pl:
        return []
    out: list[tuple[str, str, str, dict]] = [
        ("CAMPAIGN_FRAUD_ALERT", "Outbound Campaign: Unusual Spend Alert",
         "Calls the customer to confirm a purchase that is out of character for them.", {
             "campaign_type": "FRAUD_ALERT",
             "min_amount_paise": 2500000 if program is cc else 1000000,
             "multiple_of_average": 5,
             "lookback_days": 90,
             "min_history_txns": 3,
             "flag_without_history": False,
             "pct_of_limit": 60,
             "high_risk_mccs": ["7995", "6051"],
             "scan_window_hours": 24,
             "calling_window_ist": {"start": "08:00", "end": "22:00"},
             "agent_code": "outbound.fraud",
             "agent_instructions": (
                 "Say you are calling about a recent transaction and read out the merchant, "
                 "amount and date. Never ask for a PIN, CVV, OTP or password. If the customer "
                 "made it, thank them and close. If they did not, block the card for good and "
                 "log the fraud report, and tell them a replacement card can be requested."),
         }),
        ("CAMPAIGN_CARD_ACTIVATION", "Outbound Campaign: Card Activation",
         "Calls customers whose card was issued but has not been activated.", {
             "campaign_type": "CARD_ACTIVATION",
             "min_days_since_issue": 3,
             "max_days_since_issue": 60,
             "max_attempts": 3,
             "calling_window_ist": {"start": "10:00", "end": "19:00"},
             "agent_code": "outbound.activation",
             "agent_instructions": (
                 "Check the customer has received the card ending in the digits on file. "
                 "If they have it and want to use it, activate it. If it has not arrived, "
                 "say so in the summary and do not activate it."),
         }),
        ("CAMPAIGN_OFFER_INTIMATION", "Outbound Campaign: Offer Calls",
         "Tells customers about an offer generated for them.", {
             "campaign_type": "OFFER_INTIMATION",
             "max_attempts": 2,
             "calling_window_ist": {"start": "10:00", "end": "19:00"},
             "agent_code": "outbound.offers",
             "agent_instructions": (
                 "Explain the offer in one or two sentences with its amount and how long it "
                 "is open. Book it only on a clear yes. Do not push if the customer hesitates."),
         }),
        ("OFFER_CREDIT_LIMIT_INCREASE", "Offer Policy: Credit Limit Increase",
         "Who gets a pre-approved limit increase and how large it is.", {
             "offer_type": "CREDIT_LIMIT_INCREASE",
             "gating_criteria": {
                 "disallow_current_delinquency": True,
                 "max_historic_dpd": 0,
                 "min_account_age_days": 90 if program is cc else 60,
                 "disallow_restrictive_block_code": True,
                 "allowed_block_codes": ["ACCOUNT_VIP"],
             },
             "increase_pct": 25,
             "min_increase_paise": 500000,
             "max_increase_paise": 20000000 if program is cc else 5000000,
             "round_to_paise": 100000,
             "validity_days": 30,
             "agent_instructions": "Quote the new limit and that it takes effect immediately.",
         }),
    ]
    if program is cc:
        out += [
            ("OFFER_EMI_CONVERSION", "Offer Policy: EMI Conversion",
             "Large recent purchases offered as monthly instalments.", {
                 "offer_type": "EMI_CONVERSION",
                 "gating_criteria": {
                     "disallow_current_delinquency": True,
                     "disallow_restrictive_block_code": True,
                     "allowed_block_codes": ["ACCOUNT_VIP"],
                 },
                 "min_txn_amount_paise": 500000,
                 "max_txn_age_days": 30,
                 "tenure_months": [3, 6, 9, 12],
                 "default_tenure_months": 6,
                 "validity_days": 14,
                 "agent_instructions": (
                     "Offer the tenures in the offer, quote the rate, and book the one the "
                     "customer picks."),
             }),
            ("OFFER_PERSONAL_LOAN", "Offer Policy: Personal Loan",
             "Pre-approved personal loan for card customers in good standing.", {
                 "offer_type": "PERSONAL_LOAN",
                 "gating_criteria": {
                     "disallow_current_delinquency": True,
                     "max_historic_dpd": 0,
                     "min_account_age_days": 180,
                     "max_utilisation_pct": 70,
                     "disallow_restrictive_block_code": True,
                     "allowed_block_codes": ["ACCOUNT_VIP"],
                 },
                 "target_program_code": "PL_STD",
                 "amount_pct_of_limit": 100,
                 "min_amount_paise": 5000000,
                 "max_amount_paise": 50000000,
                 "round_to_paise": 1000000,
                 "tenure_months": 24,
                 "validity_days": 30,
                 "agent_instructions": (
                     "Quote the amount, tenure, rate and monthly instalment. The money is paid "
                     "out to the customer's loan account the same day."),
             }),
        ]
    return out

BLOCK_CODES = [
    ("CARD_TEMP_BLOCK", "Card temporarily blocked on customer request", "CARD",
     "CARD", "TEMPORARY", 40, _deny(ALL_ALLOWED, A.AUTH_POS, A.AUTH_ECOM)),
    ("CARD_PERMANENT_BLOCK", "Card permanently blocked", "CARD", "CARD",
     "PERMANENT", 12, _deny(ALL_ALLOWED, A.AUTH_POS, A.AUTH_ECOM,
                            A.AUTH_CASH_WITHDRAWAL, A.AUTH_UPI, A.AUTH_CONTACTLESS)),
    ("CARD_FRAUD_BLOCK", "Permanent fraud block on card", "FRAUD", "CARD",
     "PERMANENT", 10, _deny(ALL_ALLOWED, A.AUTH_POS, A.AUTH_ECOM,
                            A.AUTH_CASH_WITHDRAWAL, A.AUTH_UPI, A.AUTH_BANK_TRANSFER)),
    ("CARD_LOST", "Card reported lost", "CARD", "CARD", "TEMPORARY", 45,
     _deny(ALL_ALLOWED, A.AUTH_POS, A.AUTH_ECOM, A.AUTH_CASH_WITHDRAWAL)),
    ("ACCOUNT_TEMP_BLOCK", "Account temporarily blocked on request", "REQUEST",
     "ACCOUNT", "TEMPORARY", 20,
     _deny(ALL_ALLOWED, A.AUTH_POS, A.AUTH_ECOM, A.AUTH_UPI, A.AUTH_CONTACTLESS,
           A.AUTH_CASH_WITHDRAWAL)),
    ("ACCOUNT_DELINQUENT_B30", "Delinquency 30+ DPD restriction", "DELINQUENCY",
     "ACCOUNT", "TEMPORARY", 50,
     _deny(ALL_ALLOWED, A.AUTH_POS, A.AUTH_ECOM, A.AUTH_UPI, A.AUTH_CONTACTLESS,
           A.CREDIT_LIMIT_INCREASE, A.PROGRAMME_UPGRADE)),
    ("ACCOUNT_DELINQUENT_B90", "Delinquency 90+ DPD (NPA) restriction", "DELINQUENCY",
     "ACCOUNT", "TEMPORARY", 30,
     _deny(ALL_ALLOWED, A.AUTH_POS, A.AUTH_ECOM, A.AUTH_UPI, A.AUTH_CONTACTLESS,
           A.AUTH_CASH_WITHDRAWAL, A.AUTH_BANK_TRANSFER, A.CREDIT_LIMIT_INCREASE,
           A.PROGRAMME_UPGRADE, A.CARD_REPLACEMENT, A.CARD_RENEWAL)),
    ("ACCOUNT_WRITE_OFF", "Account written off", "PORTFOLIO", "ACCOUNT", "PERMANENT", 5,
     _deny(ALL_ALLOWED, A.AUTH_POS, A.AUTH_ECOM, A.AUTH_UPI, A.AUTH_CONTACTLESS,
           A.AUTH_CASH_WITHDRAWAL, A.AUTH_BANK_TRANSFER, A.CREDIT_LIMIT_INCREASE,
           A.PROGRAMME_UPGRADE, A.CARD_REPLACEMENT, A.CARD_RENEWAL)),
    ("ACCOUNT_CLOSURE", "Account closed by customer", "CLOSURE", "ACCOUNT",
     "PERMANENT", 5,
     _deny(ALL_ALLOWED, A.AUTH_POS, A.AUTH_ECOM, A.AUTH_UPI, A.AUTH_CONTACTLESS,
           A.AUTH_CASH_WITHDRAWAL, A.AUTH_BANK_TRANSFER, A.CREDIT_LIMIT_INCREASE)),
    ("ACCOUNT_VIP", "VIP service flag", "LIVE", "ACCOUNT", "TEMPORARY", 90,
     dict(ALL_ALLOWED)),
]


def seed_catalog(session) -> dict:
    client = Client(client_id=new("client"), client_code=CLIENT_CODE,
                    client_name="Sunrise Small Finance Bank", state_code="27",
                    gst_mode="INTRA", status="ACTIVE")
    session.add(client)

    products = {
        "CREDIT_CARD": Product(product_id=PRODUCT_CC, product_code="CC",
                               product_type="CREDIT_CARD",
                               product_name="Credit Card", status="ACTIVE"),
        "CREDIT_LINE": Product(product_id=PRODUCT_CL, product_code="CL",
                               product_type="CREDIT_LINE",
                               product_name="Credit Line on UPI", status="ACTIVE"),
        "PREPAID_CARD": Product(product_id=new("product"), product_code="PPC",
                                product_type="PREPAID_CARD",
                                product_name="Prepaid Card", status="ACTIVE"),
        "PERSONAL_LOAN": Product(product_id=PRODUCT_PL, product_code="PL",
                                 product_type="PERSONAL_LOAN",
                                 product_name="Personal Loan", status="ACTIVE"),
        "AUTO_LOAN": Product(product_id=new("product"), product_code="AL",
                             product_type="AUTO_LOAN",
                             product_name="Auto Loan", status="ACTIVE"),
        "HOME_LOAN": Product(product_id=new("product"), product_code="HL",
                             product_type="HOME_LOAN",
                             product_name="Home Loan", status="ACTIVE"),
    }
    session.add_all(products.values())
    session.flush()

    cc = Program(program_id=PROGRAM_CC, client_id=client.client_id,
                 product_id=PRODUCT_CC, programme_code="SAPP_CC",
                 program_name="Sapphiro Credit Card",
                 interest_free_days=20, grace_days=3,
                 default_bill_type="STANDARD_MAD_TAD", gst_bp=1800, status="ACTIVE")
    cl = Program(program_id=PROGRAM_CL, client_id=client.client_id,
                 product_id=PRODUCT_CL, programme_code="PAYTM_CL",
                 program_name="PayTM SSFB Credit Line",
                 interest_free_days=15, grace_days=5,
                 default_bill_type="TAD_ONLY", gst_bp=1800, status="ACTIVE")
    pl = Program(program_id=PROGRAM_PL, client_id=client.client_id,
                 product_id=PRODUCT_PL, programme_code="PL_STD",
                 program_name="Personal Loan",
                 interest_free_days=0, grace_days=5,
                 default_bill_type="TAD_ONLY", gst_bp=1800, status="ACTIVE")
    session.add_all([cc, cl, pl])
    session.flush()

    from cms.domain import catalogue as cat
    from cms.services.jobs import ensure_catalog
    from cms.services.teams import TeamService

    ensure_catalog(session)

    teams = TeamService(session)
    team_rows = {}
    for code, name, description in cat.TEAMS:
        team_rows[code] = teams.create_team(
            client_id=client.client_id, code=code, name=name, description=description)
    for code, full_name, team_code in cat.USERS:
        user = teams.create_user(client_id=client.client_id, code=code,
                                 full_name=full_name,
                                 email=f"{code}@sunrise.example")
        teams.add_member(team_rows[team_code].team_id, user.user_id)
    for entry in cat.ENTRIES:
        session.add(RequestCatalogue(
            catalogue_id=new("catalogue"), client_id=client.client_id,
            catalogue_code=entry.code, catalogue_category=entry.category,
            catalogue_name=entry.name, description=entry.description,
            workflow_type=entry.workflow,
            default_team_id=team_rows[entry.team].team_id,
            required_parameters=list(entry.params), sla_hours=entry.sla_hours))

    for program in (cc, cl, pl):
        for code, name, fee_type, method, values in FEE_POLICIES:
            rules = {"fee_type": fee_type, "fee_method": method, "gst_bp": 1800,
                     **values}
            session.add(Policy(
                policy_id=new("policy"), program_id=program.program_id,
                policy_category="FEE", policy_code=code, policy_name=name,
                policy_version=1, policy_status="ACTIVE", rules=rules,
                effective_from=date(2024, 1, 1), created_by="seed",
                approved_by="seed"))
        session.add(Policy(
            policy_id=new("policy"), program_id=program.program_id,
            policy_category="LIMIT", policy_code="LIMIT_INCLUSION",
            policy_name="Limit inclusion",
            policy_version=1, policy_status="ACTIVE",
            rules={"fees": True, "charges": True, "emi_interest": True, "gst": True},
            effective_from=date(2024, 1, 1), created_by="seed",
            approved_by="seed"))
        session.add(Policy(
            policy_id=new("policy"), program_id=program.program_id,
            policy_category="REPAYMENT", policy_code="REPAYMENT_APPORTIONMENT",
            policy_name="Repayment apportionment",
            policy_version=1, policy_status="ACTIVE",
            rules={"strategy": ("PRIORITY_FIFO" if program is cc else "BILLING_CYCLE_FIFO"),
                   "order": [list(t) for t in DEFAULT_TIERS]},
            effective_from=date(2024, 1, 1), created_by="seed",
            approved_by="seed"))
        session.add(Policy(
            policy_id=new("policy"), program_id=program.program_id,
            policy_category="BILLING_CYCLE", policy_code="BILLING_CYCLE",
            policy_name="Statement calendar",
            policy_version=1, policy_status="ACTIVE",
            rules={"cycle_dates": _cycle_dates(5 if program is cc else 15)},
            effective_from=date(2024, 1, 1), created_by="seed",
            approved_by="seed"))
        for code, name, rules in WAIVER_POLICIES:
            session.add(Policy(
                policy_id=new("policy"), program_id=program.program_id,
                policy_category="WAIVER", policy_code=code, policy_name=name,
                policy_version=1, policy_status="ACTIVE", rules=rules,
                effective_from=date(2024, 1, 1), created_by="seed",
                approved_by="seed"))
        for category, code, name, rules in OTHER_POLICIES:
            if program is cl and category in ("LOAN", "FORECLOSURE", "CANCELLATION"):
                continue  # credit line has no lending policy: it cannot lend
            session.add(Policy(
                policy_id=new("policy"), program_id=program.program_id,
                policy_category=category, policy_code=code, policy_name=name,
                policy_version=1, policy_status="ACTIVE", rules=rules,
                effective_from=date(2024, 1, 1), created_by="seed",
                approved_by="seed"))
        for code, name, desc, rules in _sr_permissible_policies(program.programme_code):
            session.add(Policy(
                policy_id=new("policy"), program_id=program.program_id,
                policy_category="SERVICE_REQUEST", policy_code=code, policy_name=name,
                policy_version=1, policy_status="ACTIVE", rules=rules,
                description=desc, effective_from=date(2024, 1, 1),
                created_by="seed", approved_by="seed"))
        session.add(Policy(
            policy_id=new("policy"), program_id=program.program_id,
            policy_category="REWARDS", policy_code="REWARDS",
            policy_name="Rewards: earn on spend, redeem as statement credit",
            policy_version=1, policy_status="ACTIVE",
            description="Points on settled purchases; redemption posts a statement credit.",
            rules={
                "earn_points_per_100_inr": 2 if program is cc else 1,
                "redemption_paise_per_point": 25,
                "min_redemption_points": 200,
                "excluded_channels": ["ATM"],
            },
            effective_from=date(2024, 1, 1), created_by="seed", approved_by="seed"))
        session.add(Policy(
            policy_id=new("policy"), program_id=program.program_id,
            policy_category="CAMPAIGN", policy_code="CAMPAIGN_PRE_DUE_REMINDER",
            policy_name="Outbound Campaign: Pre-Due Payment Reminder",
            policy_version=1, policy_status="ACTIVE",
            description="Calls customers N days before payment due date to remind TAD/MAD and capture PTP.",
            rules={
                "campaign_type": "PRE_DUE_REMINDER",
                "days_before_due": [5, 2, 0] if program is cc else [3, 1, 0],
                "min_unpaid_amount_paise": 50000,
                "max_attempts_per_bill": 3,
                "calling_window_ist": {"start": "09:00", "end": "19:00"},
                "allow_ptp_capture": True,
                "agent_code": "outbound.predue",
            },
            effective_from=date(2024, 1, 1), created_by="seed", approved_by="seed"))
        session.add(Policy(
            policy_id=new("policy"), program_id=program.program_id,
            policy_category="CAMPAIGN", policy_code="CAMPAIGN_COLLECTIONS_OTS",
            policy_name="Outbound Campaign: Delinquency Collections & OTS",
            policy_version=1, policy_status="ACTIVE",
            description="Bucket-driven outbound collections with policy-gated One-Time Settlement (OTS) negotiation.",
            rules={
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
                "bucket_playbooks": {
                    "BUCKET_1_29": "Soft reminder; collect MAD/TAD or offer EMI conversion; capture PTP.",
                    "BUCKET_30_59": "Firm collections call; explain B30 restriction; capture immediate PTP.",
                    "BUCKET_60_89": "Pre-NPA collections; evaluate SR_PERMISSIBLE_ONE_TIME_SETTLEMENT policy if hardship expressed.",
                    "BUCKET_90_119": "NPA recovery; offer policy-permitted OTS waiver slab and log ONE_TIME_SETTLEMENT request.",
                },
                "agent_code": "outbound.collections",
            },
            effective_from=date(2024, 1, 1), created_by="seed", approved_by="seed"))
        session.add(Policy(
            policy_id=new("policy"), program_id=program.program_id,
            policy_category="CAMPAIGN", policy_code="CAMPAIGN_SURPLUS_REFUND",
            policy_name="Outbound Campaign: Surplus Refund Bank Details",
            policy_version=1, policy_status="ACTIVE",
            description="Calls customers whose surplus has sat unused past the ageing threshold "
                        "to capture the bank account it should be refunded to.",
            rules={
                "campaign_type": "SURPLUS_REFUND",
                "min_surplus_age_days": 7,
                "min_surplus_paise": 10000,
                "max_attempts": 3,
                "calling_window_ist": {"start": "09:00", "end": "19:00"},
                "agent_code": "outbound.surplus",
                "agent_instructions": (
                    "Explain that the customer has a credit balance on the card, quote the amount, "
                    "and offer to refund it to their bank account. Never ask for a PIN, CVV or "
                    "password. If the customer prefers to keep the balance against future spend, "
                    "record that and end the call."),
            },
            effective_from=date(2024, 1, 1), created_by="seed", approved_by="seed"))
        session.add(Policy(
            policy_id=new("policy"), program_id=program.program_id,
            policy_category="CAMPAIGN", policy_code="CAMPAIGN_DISPUTE_FORM",
            policy_name="Outbound Campaign: Dispute Form Submission",
            policy_version=1, policy_status="ACTIVE",
            description="Calls the customer after a dispute is raised to complete the dispute form.",
            rules={
                "campaign_type": "DISPUTE_FORM",
                "call_within_hours": 24,
                "max_attempts": 3,
                "calling_window_ist": {"start": "09:00", "end": "20:00"},
                "form_fields": ["reason", "description", "card in possession",
                                "merchant contacted", "date merchant was contacted"],
                "reason_codes": ["NOT_RECEIVED", "DUPLICATE_CHARGE", "AMOUNT_MISMATCH",
                                 "UNAUTHORISED", "CANCELLED_NOT_REFUNDED",
                                 "DEFECTIVE_GOODS", "OTHER"],
                "agent_code": "outbound.dispute",
                "agent_instructions": (
                    "Confirm the transaction (merchant, date, amount) before asking anything else. "
                    "If the customer says they did not make it, use UNAUTHORISED and offer to block "
                    "the card. Read the completed form back before submitting it."),
            },
            effective_from=date(2024, 1, 1), created_by="seed", approved_by="seed"))
        for code, name, desc, rules in _outreach_and_offer_policies(program, cc, cl, pl):
            session.add(Policy(
                policy_id=new("policy"), program_id=program.program_id,
                policy_category="OFFER" if code.startswith("OFFER_") else "CAMPAIGN",
                policy_code=code, policy_name=name, policy_version=1,
                policy_status="ACTIVE", description=desc, rules=rules,
                effective_from=date(2024, 1, 1), created_by="seed", approved_by="seed"))
        session.add(Policy(
            policy_id=new("policy"), program_id=program.program_id,
            policy_category="SUPPORT", policy_code="SUPPORT_BASE_QUERY",
            policy_name="Support Policy: Base Query Handling",
            policy_version=1, policy_status="ACTIVE",
            description="Configurable base instruction for Query Agent (no policy lookup required by default).",
            rules={
                "policy_setup_type": "SUPPORT",
                "applies_to_category": "QUERY",
                "catalogue_code": "*",
                "tagged_deterministic_policy_code": "BILL_MINIMUM_DUE",
                "require_policy_lookup": False,
                "agent_instructions": (
                    "All query-type requests do NOT require any policy lookup or pre-flight approval. "
                    "Answer immediately from authoritative Core CMS data using answer_customer_query "
                    "and auto-log the query."
                ),
            },
            effective_from=date(2024, 1, 1), created_by="seed", approved_by="seed"))
        session.add(Policy(
            policy_id=new("policy"), program_id=program.program_id,
            policy_category="SUPPORT", policy_code="SUPPORT_BASE_COMPLAINT",
            policy_name="Support Policy: Base Complaint Acceptance",
            policy_version=1, policy_status="ACTIVE",
            description="Configurable base instruction for Complaint Agent (accept all complaints by default).",
            rules={
                "policy_setup_type": "SUPPORT",
                "applies_to_category": "COMPLAINT",
                "catalogue_code": "*",
                "tagged_deterministic_policy_code": "DELINQUENCY_BLOCK_CODE_V1",
                "allow_all_complaints": True,
                "agent_instructions": (
                    "Base policy: Accept and log ANY type of customer complaint into the system. "
                    "Acknowledge the customer's concern empathetically, gather relevant reference IDs "
                    "(transaction, authorisation, or fee charge ID when applicable), log the complaint "
                    "via log_complaint_or_dispute, and quote the logged Service Request ID."
                ),
            },
            effective_from=date(2024, 1, 1), created_by="seed", approved_by="seed"))
        session.add(Policy(
            policy_id=new("policy"), program_id=program.program_id,
            policy_category="SUPPORT", policy_code="SUPPORT_CARD_REPLACEMENT",
            policy_name="Support Policy: Card Replacement Guidance",
            policy_version=1, policy_status="ACTIVE",
            description="Agent instructions when a customer requests card replacement.",
            rules={
                "policy_setup_type": "SUPPORT",
                "applies_to_category": "REQUEST",
                "catalogue_code": "CARD_REPLACEMENT",
                "tagged_deterministic_policy_code": "CARD_REPLACEMENT_FEE",
                "agent_instructions": (
                    "Confirm which card (last 4 digits) needs replacement and verify the customer's "
                    "delivery address before logging CARD_REPLACEMENT. Inform the customer of the "
                    "applicable card replacement fee (INR 500 + GST) and 48-hour SLA."
                ),
            },
            effective_from=date(2024, 1, 1), created_by="seed", approved_by="seed"))
        session.add(Policy(
            policy_id=new("policy"), program_id=program.program_id,
            policy_category="SUPPORT", policy_code="SUPPORT_FRAUD",
            policy_name="Support Policy: Fraud Report Handling",
            policy_version=1, policy_status="ACTIVE",
            description="Agent instructions when a customer reports a fraudulent transaction.",
            rules={
                "policy_setup_type": "SUPPORT",
                "applies_to_category": "COMPLAINT",
                "catalogue_code": "FRAUD",
                "tagged_deterministic_policy_code": "DELINQUENCY_BLOCK_CODE_V1",
                "agent_instructions": (
                    "Treat fraud reports as URGENT. Immediately identify the disputed transaction "
                    "and card, advise the customer that the card will be permanently blocked for "
                    "safety, log the FRAUD complaint via log_complaint_or_dispute, and share the "
                    "4-hour SLA and dispute reference."
                ),
            },
            effective_from=date(2024, 1, 1), created_by="seed", approved_by="seed"))
        session.add(Policy(
            policy_id=new("policy"), program_id=program.program_id,
            policy_category="SUPPORT", policy_code="SUPPORT_BILLING_CYCLE_CHANGE",
            policy_name="Support Policy: Billing Cycle Change",
            policy_version=1, policy_status="ACTIVE",
            description="Agent instructions for STP billing cycle date change requests.",
            rules={
                "policy_setup_type": "SUPPORT",
                "applies_to_category": "REQUEST",
                "catalogue_code": "BILLING_CYCLE_CHANGE",
                "tagged_deterministic_policy_code": "BILLING_CYCLE",
                "agent_instructions": (
                    "Allow the customer to choose any preferred monthly statement date between "
                    "day 1 and day 28. Confirm the chosen day, log BILLING_CYCLE_CHANGE (STP), "
                    "and communicate the updated next statement date immediately."
                ),
            },
            effective_from=date(2024, 1, 1), created_by="seed", approved_by="seed"))
        for alias, description, category, level, btype, priority, matrix in BLOCK_CODES:
            session.add(BlockCode(
                block_code_id=new("block_code"), program_id=program.program_id,
                block_code_alias_name=alias, block_code_description=description,
                block_code_category=category, block_code_level=level,
                block_code_type=btype, block_code_priority=priority,
                block_code_function_matrix=matrix, block_code_status="ACTIVE"))
    session.flush()
    return {"client": client, "cc": cc, "cl": cl, "products": products}


def _card_and_account(session, customer_id: str, program_id: str,
                      limit_paise: int, name: str,
                      opened_days_ago: int = 120) -> str:
    account = AccountService(session).create(
        customer_id=customer_id, program_id=program_id,
        allocated_limit_paise=limit_paise, cash_limit_paise=limit_paise // 4,
        open_date=date.today() - timedelta(days=opened_days_ago))
    card = Card(card_id=new("card"), account_id=account.account_id,
                program_id=program_id, card_network="VISA",
                card_category="PHYSICAL_PERSONALISED", card_status="ACTIVATED",
                card_last_four_digits=f"{random.randint(0, 9999):04d}",
                card_expiry_date=date(date.today().year + 5, 3, 28),
                card_customer_name=name.upper(), upi_enabled=True,
                card_activation_date=datetime.now(timezone.utc))
    session.add(card)
    session.add(UpiHandle(upi_handle_id=new("upi_handle"),
                          account_id=account.account_id, card_id=card.card_id,
                          vpa=f"{name.split(maxsplit=1)[0].lower()}.{card.card_last_four_digits}@sunrise",
                          handle_status="ACTIVE", device_ref="seed-device"))
    session.add(AccountFormFactor(account_form_factor_id=new("form_factor"),
                                  account_id=account.account_id,
                                  account_form_factor_type="CARD",
                                  account_form_factor_entity_id=card.card_id))
    session.flush()
    return account.account_id


def _spend(session, account_id: str, amount: int, merchant: str,
           channel: str = "ECOM") -> LedgerEntry:
    auth = AuthorisationService(session).authorise(
        account_id=account_id, amount_paise=amount, merchant_name=merchant,
        channel=channel, mcc="5732" if channel == "ECOM" else "6011")
    settlement = SettlementService(session).settle(auth.authorisation_id)
    entries = LedgerService(session).entries_of(settlement.voucher_id)
    return entries[0]


def _backdate(session, voucher_id: str, days: int) -> None:
    from cms.models import LedgerVoucher

    when = datetime.now(timezone.utc) - timedelta(days=days)
    voucher = session.get(LedgerVoucher, voucher_id)
    voucher.posted_at = when
    voucher.value_date = when.date()
    for entry in LedgerService(session).entries_of(voucher_id):
        entry.posted_at = when
        entry.value_date = when.date()


def _seed_unhold(session, accounts, customers) -> list[VoiceAgent]:
    """Three agents and a dozen calls, each with the actions it took."""
    agents = [
        VoiceAgent(voice_agent_id=new("voice_agent"), agent_code="ARIA",
                   agent_name="Aria", persona="Billing and statements, calm and concise",
                   model="deepseek-voice", languages=["en-IN", "hi-IN"],
                   handled_intents=["outstanding", "statement", "payment_due",
                                    "limit", "fee_explanation"]),
        VoiceAgent(voice_agent_id=new("voice_agent"), agent_code="KAI",
                   agent_name="Kai", persona="Collections and hardship, firm but fair",
                   model="deepseek-voice", languages=["en-IN"],
                   handled_intents=["delinquency", "payment_plan", "hardship"]),
        VoiceAgent(voice_agent_id=new("voice_agent"), agent_code="NOVA",
                   agent_name="Nova", persona="Disputes and fraud, precise",
                   model="deepseek-voice", languages=["en-IN", "hi-IN"],
                   handled_intents=["chargeback", "fraud", "block_card"]),
    ]
    session.add_all(agents)
    session.flush()

    scenarios = [
        (0, "outstanding", "COMPLETED", "ANSWERED", "positive", 95,
         "Asked for total outstanding; quote read back and confirmed."),
        (0, "payment_due", "COMPLETED", "ANSWERED", "neutral", 70,
         "Confirmed the due date and minimum due for the current statement."),
        (0, "statement", "COMPLETED", "SENT", "positive", 130,
         "Requested the September statement by email; re-issued."),
        (1, "delinquency", "COMPLETED", "PROMISE_TO_PAY", "neutral", 220,
         "69 days past due; agreed a payment date and logged it."),
        (1, "hardship", "ESCALATED", "HUMAN", "negative", 310,
         "Customer asked for a restructuring; escalated to collections."),
        (2, "chargeback", "COMPLETED", "FILED", "neutral", 260,
         "Raised a chargeback for a duplicate merchant charge."),
        (2, "fraud", "COMPLETED", "BLOCKED", "negative", 145,
         "Card reported lost; blocked immediately and replacement ordered."),
        (0, "limit", "COMPLETED", "ANSWERED", "positive", 65,
         "Confirmed open to buy after a large payment."),
        (1, "payment_plan", "COMPLETED", "APPROVED", "positive", 180,
         "Moved the EMI date after a salary change."),
        (2, "dispute_status", "COMPLETED", "ANSWERED", "neutral", 90,
         "Gave the status of a chargeback already in representment."),
        (0, "fee_explanation", "COMPLETED", "WAIVED", "positive", 155,
         "Explained the late payment charge and waived it."),
        (1, "delinquency", "ABANDONED", None, "neutral", 40,
         "Call dropped before authentication completed."),
    ]
    for index, (agent_index, intent, status, outcome, sentiment, duration,
                summary) in enumerate(scenarios):
        account = accounts[index % len(accounts)]
        customer = customers[index % len(customers)]
        started = datetime.now(timezone.utc) - timedelta(hours=3 * index + 1)
        vs = VoiceSession(
            voice_session_id=new("voice_session"),
            agent_id=agents[agent_index].voice_agent_id,
            customer_id=customer.customer_id, account_id=account,
            channel="VOICE", started_at=started,
            ended_at=started + timedelta(seconds=duration),
            duration_seconds=duration, session_status=status, intent=intent,
            outcome=outcome, sentiment=sentiment, summary=summary,
            escalated=(status == "ESCALATED"))
        session.add(vs)
        session.flush()

        from cms.models import VoiceTurn
        script = [("AGENT", f"Hello, this is {agents[agent_index].agent_name} from Sunrise Bank."),
                  ("AGENT", "For security, please confirm your date of birth and the last four digits of your card."),
                  ("CUSTOMER", "Sure, done.")]
        script += TRANSCRIPTS.get(intent, [("CUSTOMER", summary)])
        for seq, (speaker, text) in enumerate(script, 1):
            session.add(VoiceTurn(
                turn_id=new("voice_turn"), session_id=vs.voice_session_id,
                sequence_no=seq, speaker=speaker, text=text,
                spoken_at=started + timedelta(seconds=6 * seq)))
        session.add(VoiceAction(
            voice_action_id=new("voice_action"), session_id=vs.voice_session_id,
            action_type="AUTHORISATION", reference_type="SESSION",
            reference_id=vs.voice_session_id,
            description="Customer authenticated with DOB and last four",
            acted_at=started + timedelta(seconds=12)))
        if intent in ("outstanding", "payment_due", "limit", "fee_explanation",
                      "statement", "delinquency", "dispute_status"):
            session.add(VoiceAction(
                voice_action_id=new("voice_action"), session_id=vs.voice_session_id,
                action_type="QUERY", reference_type="SERVICE_REQUEST",
                description=f"Answered {intent.replace('_', ' ')} from the CMS",
                acted_at=started + timedelta(seconds=25)))
        if outcome in ("FILED", "BLOCKED", "WAIVED", "PROMISE_TO_PAY", "APPROVED"):
            session.add(VoiceAction(
                voice_action_id=new("voice_action"), session_id=vs.voice_session_id,
                action_type="SERVICE_REQUEST", reference_type="SERVICE_REQUEST",
                description=f"{intent.replace('_', ' ').title()} raised by the agent",
                acted_at=started + timedelta(seconds=60)))
        if intent in ("fee_explanation", "payment_plan"):
            session.add(VoiceAction(
                voice_action_id=new("voice_action"), session_id=vs.voice_session_id,
                action_type="SETTLEMENT", reference_type="ACCOUNT",
                reference_id=account,
                description="Waiver or date change applied",
                amount_paise=75000 if intent == "fee_explanation" else 0,
                acted_at=started + timedelta(seconds=90)))
        if status == "ESCALATED":
            session.add(VoiceAction(
                voice_action_id=new("voice_action"), session_id=vs.voice_session_id,
                action_type="ESCALATION", reference_type="TEAM",
                description="Warm transfer to collections",
                acted_at=started + timedelta(seconds=duration - 20)))
    session.flush()
    return agents


def _team_id(session, code: str) -> str | None:
    from cms.models import Team

    team = session.scalar(select(Team).where(Team.team_code == code))
    return team.team_id if team else None


def _seed_collections(session, account_id: str) -> None:
    """A worked collections case: assigned, two contacts, one broken promise."""
    from cms.models import CollectionAction, CollectionAssignment

    now = datetime.now(timezone.utc)
    session.add(CollectionAssignment(
        assignment_id=new("collection_assignment"), account_id=account_id,
        assigned_to="collections.mgr", queue="BUCKET_60_89", assigned_by="seed",
        next_action_date=date.today() + timedelta(days=1)))
    rows = [
        ("ASSIGNMENT", None, None, None, None, "Assigned to collections.mgr", 9),
        ("CONTACT", "CALL", "NO_ANSWER", None, None, "Two attempts, no answer", 8),
        ("PTP", "CALL", "PROMISED", date.today() - timedelta(days=3), 1500000,
         "Promised part payment after salary credit", 6),
        ("CONTACT", "SMS", "CONNECTED", None, None,
         "Reminder sent: promise date missed", 2),
    ]
    for kind, channel, outcome, ptp_date, amount, note, days in rows:
        session.add(CollectionAction(
            action_id=new("collection_action"), account_id=account_id,
            action_type=kind, channel=channel, outcome=outcome, ptp_date=ptp_date,
            ptp_amount_paise=amount, note=note, actor="collections.mgr",
            next_action_date=date.today() + timedelta(days=1) if kind == "CONTACT" else None,
            acted_at=now - timedelta(days=days)))


TRANSCRIPTS = {
    "outstanding": [("CUSTOMER", "What do I owe on my card right now?"),
                    ("AGENT", "Your total outstanding is shown on the latest quote. Shall I read it out?"),
                    ("CUSTOMER", "Yes please."),
                    ("AGENT", "Done. I've read back the figure and your due date. Anything else?")],
    "delinquency": [("AGENT", "Your account is past due. Can we agree a date to clear the overdue amount?"),
                    ("CUSTOMER", "I can pay part of it after my salary comes in."),
                    ("AGENT", "I've logged a promise to pay for that date.")],
    "hardship": [("CUSTOMER", "I lost my job last month and can't keep up with payments."),
                 ("AGENT", "I'm sorry to hear that. I'll connect you to a collections specialist who can discuss options."),
                 ("AGENT", "Transferring you now.")],
    "chargeback": [("CUSTOMER", "I was charged twice by the same merchant."),
                   ("AGENT", "I can see both charges. I've raised a chargeback for the duplicate.")],
    "fraud": [("CUSTOMER", "I've lost my card."),
              ("AGENT", "I've blocked the card permanently and ordered a replacement.")],
    "fee_explanation": [("CUSTOMER", "Why was I charged a late fee?"),
                        ("AGENT", "The payment reached us after the due date. As a goodwill gesture I've waived it.")],
}


def seed_scenarios(session, catalog) -> dict:
    cc = catalog["cc"].program_id
    cl = catalog["cl"].program_id
    client_id = catalog["client"].client_id
    customers = CustomerService(session)

    card_dates = _cycle_dates(5)
    line_dates = _cycle_dates(15)
    a_statement = _last_on_or_before(card_dates, date.today() - timedelta(days=10))
    b_statement = _last_on_or_before(card_dates, date.today() - timedelta(days=80))
    c_statement = a_statement
    line_statement = _last_on_or_before(line_dates, date.today() - timedelta(days=10))

    # ---- Aarav: healthy, statement partially paid, two fees, pending waiver
    aarav = customers.create_relationship(
        client_id=client_id, full_name="Aarav Mehta", mobile="9810012345",
        external_ref="UCIC1001", email="aarav.mehta@example.com")
    aarav_cc = customers.open_customer(
        relationship_id=aarav.relationship_id, program_id=cc, first_name="Aarav",
        last_name="Mehta", mobile="9810012345", title="MR", gender="MALE",
        dob=date(1990, 4, 12), email="aarav.mehta@example.com",
        father_name="Rajesh Mehta", mother_name="Sunita Mehta",
        occupation="Salaried · Principal Engineer", annual_income_paise=320_000_000)
    customers.add_address(aarav_cc.customer_id, address_type="PERMANENT",
                          line1="14 Lodhi Estate", line2="Near Khan Market",
                          city="New Delhi", state="Delhi", pincode="110003")
    customers.add_address(aarav_cc.customer_id, address_type="CURRENT",
                          line1="402 DLF Cyber Greens", city="Gurugram",
                          state="Haryana", pincode="122002")
    customers.add_ovd(aarav_cc.customer_id, doc_type="PAN", masked_number="ABCPM****F")
    customers.add_ovd(aarav_cc.customer_id, doc_type="AADHAAR", masked_number="XXXX-XXXX-4821")
    from cms.models import BeneficiaryBankAccount
    session.add(BeneficiaryBankAccount(
        beneficiary_id=new("beneficiary"),
        relationship_id=aarav.relationship_id,
        customer_id=aarav_cc.customer_id,
        account_holder_name="Aarav Mehta",
        bank_name="HDFC Bank",
        account_number_masked="XXXXXXXX4521",
        account_number_last4="4521",
        ifsc_code="HDFC0000240",
        account_type="SAVINGS",
        status="ACTIVE",
    ))
    customers.record_consent(aarav_cc.customer_id, program_id=cc,
                             consent_type="MITC", remarks="digital onboarding")
    account_a = _card_and_account(
        session, aarav_cc.customer_id, cc, 20000000, "Aarav Mehta",
        opened_days_ago=(date.today() - (a_statement - timedelta(days=40))).days)

    _backdate(session, _spend(session, account_a, 4525000, "Croma Electronics").voucher_id, 40)
    _backdate(session, _spend(session, account_a, 1280000, "Amazon India").voucher_id, 35)
    _backdate(session, _spend(session, account_a, 890000, "Swiggy").voucher_id, 12)

    fees = FeeService(session)
    joining = fees.charge(account_a, fee_code="JOINING_FEE", reference="ONBOARD-1")
    statement = BillingService(session).run_statement(account_a, as_of=a_statement)
    BillingService(session).receive_repayment(account_a, amount_paise=2000000,
                                              channel="BBPS", external_ref="BBPS-88213")
    lpc = fees.charge(account_a, fee_code="LATE_PAYMENT_CHARGE",
                      base_amount_paise=4525000, reference=f"BILL-{statement.bill_number}")
    annual = fees.charge(account_a, fee_code="ANNUAL_MEMBERSHIP_FEE", reference="ANNIV-1")

    sr_a = ServiceRequest(
        service_request_id=new("service_request"), customer_id=aarav_cc.customer_id,
        account_id=account_a, service_request_category="REQUEST",
        service_request_type="FEE_WAIVER", subject="Waiver of late payment charge",
        description="Customer states the payment was made before the due date.",
        service_request_status="PENDING_APPROVAL", priority="HIGH", channel="VOICE",
        created_by="voice.agent", catalogue_code="FEE_WAIVER",
        assigned_team_id=_team_id(session, "CARD_OPS"),
        sla_due_at=datetime.now(timezone.utc) + timedelta(hours=20),
        parameters={"fee_charge_id": lpc.fee_charge_id,
                    "requested_paise": lpc.total_amount_paise})

    # ---- Aarav also holds a credit line: one relationship, two programs
    aarav_cl = customers.open_customer(
        relationship_id=aarav.relationship_id, program_id=cl, first_name="Aarav",
        last_name="Mehta", mobile="9810012345", title="MR", gender="MALE",
        dob=date(1990, 4, 12), email="aarav.mehta@example.com",
        father_name="Rajesh Mehta", mother_name="Sunita Mehta",
        occupation="Salaried · Principal Engineer", annual_income_paise=320_000_000)
    account_a_cl = _card_and_account(
        session, aarav_cl.customer_id, cl, 5000000, "Aarav Mehta",
        opened_days_ago=(date.today() - (line_statement - timedelta(days=40))).days)
    _spend(session, account_a_cl, 350000, "Blinkit")
    # overpay to leave a surplus: money the bank holds for the customer
    BillingService(session).run_statement(account_a_cl, as_of=line_statement)
    BillingService(session).receive_repayment(account_a_cl, amount_paise=500000,
                                              channel="PG")
    # The surplus has sat unused for 10 days, past the 7-day refund-call threshold.
    from cms.models import LedgerEntry as _LE
    for voucher_id in set(session.scalars(select(_LE.voucher_id).where(
            _LE.account_id == account_a_cl, _LE.ledger_code == "SURPLUS"))):
        _backdate(session, voucher_id, 10)

    # ---- Ishita: delinquent, progressive block code by ageing
    ishita = customers.create_relationship(
        client_id=client_id, full_name="Ishita Rao", mobile="9820023456",
        external_ref="UCIC1002", email="ishita.rao@example.com")
    ishita_cc = customers.open_customer(
        relationship_id=ishita.relationship_id, program_id=cc, first_name="Ishita",
        last_name="Rao", mobile="9820023456", title="MS", gender="FEMALE",
        dob=date(1985, 9, 3), email="ishita.rao@example.com",
        father_name="Vikram Rao", mother_name="Meenakshi Rao",
        occupation="Self-Employed · Design Consultant", annual_income_paise=185_000_000)
    customers.add_address(ishita_cc.customer_id, address_type="PERMANENT",
                          line1="22 Indiranagar 100 Feet Road", city="Bengaluru",
                          state="Karnataka", pincode="560038")
    customers.add_ovd(ishita_cc.customer_id, doc_type="PAN", masked_number="BCRPR****K")
    customers.add_ovd(ishita_cc.customer_id, doc_type="AADHAAR", masked_number="XXXX-XXXX-7739")
    account_b = _card_and_account(
        session, ishita_cc.customer_id, cc, 15000000, "Ishita Rao",
        opened_days_ago=(date.today() - (b_statement - timedelta(days=40))).days)
    cash_b = _spend(session, account_b, 500000, "ATM withdrawal", channel="ATM")
    _backdate(session, cash_b.voucher_id, 88)
    entry_b1 = _spend(session, account_b, 6200000, "Tanishq")
    _backdate(session, entry_b1.voucher_id, 90)
    entry_b2 = _spend(session, account_b, 1850000, "Reliance Trends (international)")
    _backdate(session, entry_b2.voucher_id, 85)

    # Give the delinquent account every component: an EMI conversion, a fee, a
    # charge, and the GST on each, so the bucket split is fully populated.
    loan_b = LoanService(session).quote_conversion(
        account_b, entry_ids=[entry_b1.entry_id], tenure_months=9)
    LoanService(session).convert(account_b, quote_id=loan_b.quote_id,
                                 consent_ref="VOICE-CONSENT-2")
    FeeService(session).charge(account_b, fee_code="JOINING_FEE", reference="ONBOARD-B")
    FeeService(session).charge(account_b, fee_code="FOREIGN_CURRENCY_MARKUP",
                               base_amount_paise=1850000, reference="FX-B")

    BillingService(session).run_statement(account_b, as_of=b_statement)
    DelinquencyService(session).recompute(account_b, as_of=date.today())
    sr_b = ServiceRequest(
        service_request_id=new("service_request"), customer_id=ishita_cc.customer_id,
        account_id=account_b, service_request_category="COMPLAINT",
        service_request_type="INCORRECT_CHARGE",
        subject="Disputes late payment charge during hardship",
        description="Customer reports temporary hardship and disputes the charge.",
        service_request_status="OPEN", priority="NORMAL", channel="VOICE",
        created_by="voice.agent", catalogue_code="INCORRECT_CHARGE",
        assigned_team_id=_team_id(session, "COLLECTIONS"), assigned_to="collections.mgr",
        sla_due_at=datetime.now(timezone.utc) - timedelta(hours=3))

    # ---- Rohan: live EMI loan
    rohan = customers.create_relationship(
        client_id=client_id, full_name="Rohan Gupta", mobile="9830034567",
        external_ref="UCIC1003", email="rohan.gupta@example.com")
    rohan_cc = customers.open_customer(
        relationship_id=rohan.relationship_id, program_id=cc, first_name="Rohan",
        last_name="Gupta", mobile="9830034567", title="MR", gender="MALE",
        dob=date(1979, 1, 22), email="rohan.gupta@example.com",
        father_name="Suresh Gupta", mother_name="Kavita Gupta",
        occupation="Salaried · Vice President, Finance", annual_income_paise=480_000_000)
    customers.add_address(rohan_cc.customer_id, address_type="PERMANENT",
                          line1="804 Sea View Apartments, Bandra West", city="Mumbai",
                          state="Maharashtra", pincode="400050")
    customers.add_ovd(rohan_cc.customer_id, doc_type="PAN", masked_number="AEXPG****M")
    customers.add_ovd(rohan_cc.customer_id, doc_type="AADHAAR", masked_number="XXXX-XXXX-9104")
    account_c = _card_and_account(
        session, rohan_cc.customer_id, cc, 30000000, "Rohan Gupta",
        opened_days_ago=(date.today() - (c_statement - timedelta(days=40))).days)
    entry1 = _spend(session, account_c, 12000000, "Apple Store")
    _backdate(session, entry1.voucher_id, 25)
    entry2 = _spend(session, account_c, 3499900, "IKEA")
    _backdate(session, entry2.voucher_id, 20)

    loans = LoanService(session)
    quote = loans.quote_conversion(account_c, entry_ids=[entry1.entry_id],
                                   tenure_months=9)
    loan = loans.convert(account_c, quote_id=quote.quote_id, consent_ref="VOICE-CONSENT-1")
    BillingService(session).run_statement(account_c, as_of=c_statement)
    sr_c = ServiceRequest(
        service_request_id=new("service_request"), customer_id=rohan_cc.customer_id,
        account_id=account_c, service_request_category="QUERY",
        service_request_type="LOAN_CONVERSION",
        subject="Wants the EMI schedule and foreclosure amount",
        service_request_status="RESOLVED", priority="NORMAL", channel="VOICE",
        created_by="voice.agent", resolution="Shared the instalment schedule on call.",
        catalogue_code="LOAN_CONVERSION", assigned_team_id=_team_id(session, "LOAN_OPS"),
        resolved_by="loans.one", resolved_at=datetime.now(timezone.utc) - timedelta(hours=5),
        sla_due_at=datetime.now(timezone.utc) + timedelta(hours=48))

    session.add_all([sr_a, sr_b, sr_c])
    session.flush()
    _seed_collections(session, account_b)

    # An open chargeback on Rohan's IKEA purchase, so the disputes register is live.
    from cms.services.disputes import DisputeService
    from cms.services.ledger import record_operation
    dispute = DisputeService(session).open(
        account_c, amount_paise=entry2.transaction_amount_paise, entry_id=entry2.entry_id,
        reason="Goods not delivered: IKEA order cancelled by merchant")
    session.flush()
    record_operation(session, "DISPUTE_OPEN", actor="ops.approver", account_id=account_c,
                     payload={"dispute_id": dispute.dispute_id, "entry_id": entry2.entry_id,
                              "amount_paise": entry2.transaction_amount_paise},
                     result={"dispute": {"dispute_id": dispute.dispute_id}})
    # A short audit history, so the trail and activity drawer are not empty on day one.
    record_operation(session, "SR_CREATE", actor="voice.agent", account_id=account_a,
                     payload={"catalogue_code": "FEE_WAIVER", "service_request_id": sr_a.service_request_id})
    record_operation(session, "SR_CREATE", actor="voice.agent", account_id=account_b,
                     payload={"catalogue_code": "INCORRECT_CHARGE", "service_request_id": sr_b.service_request_id})
    record_operation(session, "SR_RESOLVED", actor="loans.one", account_id=account_c,
                     payload={"service_request_id": sr_c.service_request_id,
                              "resolution": "Shared the instalment schedule on call."})
    record_operation(session, "COLLECTION_ASSIGN", actor="admin", account_id=account_b,
                     payload={"assigned_to": "collections.mgr", "queue": "BUCKET_60_89"})

    session.flush()
    from cms.services.campaigns import CampaignService
    CampaignService(session).run_surplus_refund_campaign(as_of=date.today())
    # Rohan's replacement card went out five days ago and is still not activated.
    from cms.services.cards import CardService
    from cms.services.outreach import OutreachService
    pending_card = CardService(session).issue(account_c, network="RUPAY")
    pending_card.card_status = "ISSUED"
    pending_card.card_activation_date = None
    pending_card.created_at = datetime.now(timezone.utc) - timedelta(days=5)
    session.flush()
    OutreachService(session).run_card_activation(as_of=date.today())
    _seed_unhold(session, [account_a, account_b, account_c],
                 [aarav_cc, aarav_cl, ishita_cc, rohan_cc])

    return {
        "relationship_a": aarav.relationship_id,
        "customer_a_cc": aarav_cc.customer_id, "account_a": account_a,
        "customer_a_cl": aarav_cl.customer_id, "account_a_cl": account_a_cl,
        "customer_b": ishita_cc.customer_id, "account_b": account_b,
        "customer_c": rohan_cc.customer_id, "account_c": account_c,
        "loan_c": loan.loan_id, "card_unactivated": pending_card.card_id,
        "fee_lpc": lpc.fee_charge_id, "fee_joining": joining.fee_charge_id,
        "fee_annual": annual.fee_charge_id,
    }


def seed_voice_platform(session) -> dict:
    """The inbound voice roster from docs/agents, each with a bootstrap ACTIVE v1,
    plus the published tool contracts. Idempotent."""
    from agents.config import ADK_TEXT_MODEL
    from cms.services.agent_registry import (seed_agents_from_sheets, sync_request_specs,
                                             sync_tool_contracts)

    from cms.models import VoiceAgent

    contracts = sync_tool_contracts(session)
    agents = seed_agents_from_sheets(session, model=ADK_TEXT_MODEL)
    # the single-tree inbound agent these replace stays in the roster, retired, so the
    # calls it handled keep their history
    for code in ("adk.inbound", "adk.query_specialist", "adk.support_specialist",
                 "adk.complaint_specialist"):          # the earlier inbound tree, kept for history
        legacy = session.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == code))
        if legacy is not None and legacy.agent_status != "RETIRED":
            legacy.agent_status = "RETIRED"
    from agents import runtime       # the outbound campaign agents sit in the same roster

    for mode in runtime._AGENT_META:
        outbound = runtime._ensure_voice_agent(session, mode)
        if outbound.agent_code.startswith("outbound.") and outbound.direction != "outbound":
            outbound.direction = "outbound"
    session.flush()
    return {"tool_contracts": contracts, "agents": [a.agent_code for a in agents],
            "request_specs": sync_request_specs(session)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed the CMS with synthetic demo data")
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()

    if args.reset:
        reset_db()
    else:
        init_db()

    with session_scope() as session:
        if session.scalar(select(Client).where(Client.client_code == CLIENT_CODE)):
            print("seed already present; use --reset to rebuild")
            return
        catalog = seed_catalog(session)
        ids = seed_scenarios(session, catalog)
        voice = seed_voice_platform(session)
        print("Seeded", catalog["client"].client_name)
        print(f"  voice agents: {', '.join(voice['agents'])}")
        for key, value in ids.items():
            print(f"  {key}: {value}")


if __name__ == "__main__":
    main()
