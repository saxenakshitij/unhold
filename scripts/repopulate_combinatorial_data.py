"""Complete database wipe & combinatorial repopulation for Unhold Core CMS.

Removes all existing data from var/cms.db and repopulates a deterministic,
double-entry-balanced combinatorial dataset covering:
  1. All 7 ProductTypes (CREDIT_CARD, CREDIT_LINE, PREPAID_CARD, PERSONAL_LOAN,
     AUTO_LOAN, HOME_LOAN, LOAN) x all 3 ProgramTypes (UNSECURED, SECURED,
     CORPORATE) x all 4 BillTypes (STANDARD_MAD_TAD, TAD_ONLY,
     STATEMENT_TO_LOAN, TAD_WITH_LOAN_OPTION).
  2. All Account statuses (NEW, ACTIVE, SOFT_BLOCK, HARD_BLOCK, DORMANT,
     USER_CLOSED, WRITE_OFF_CLOSED) across all billing cycle days
     (1, 5, 10, 15, 20, 25, 28).
  3. All 4 FormFactorTypes (ACCOUNT, CARD, WALLET, UPI), all 5 CardCategories
     (PHYSICAL_INSTANT, PHYSICAL_PERSONALISED, VIRTUAL, ADD_ON_CARD, REPLACED),
     and all 4 CardNetworks (VISA, MASTERCARD, RUPAY, DINERS).
  4. All Transaction Code Types (1001-8002): POS, ECOM, CONTACTLESS, ATM cash
     advance, BBPS, PG, Settlement Refund, Pending Authorisation Hold, Reversed
     Authorisation, EMI Conversion, EMI Principal/Interest, Loan Foreclosure,
     Loan Cancellation, all 10 Fees & Charges + GST, Repayments, Waivers, and
     Surplus Transfer + Surplus Payout.
  5. All Repayment types BEFORE and AFTER bill (pre-bill partial, pre-bill full,
     pre-bill overpayment -> surplus, post-bill partial < MAD, post-bill MAD,
     post-bill TAD full, post-bill overpayment -> surplus).
  6. All Repayments BEFORE, ON, and AFTER Payment Due Date (PDD).
  7. All 9 Delinquency Buckets (CURRENT through BUCKET_ABOVE_209).
  8. All 10 System-Computed FeeTypes (JOINING_FEE, ANNUAL_MEMBERSHIP_FEE,
     CONVENIENCE_FEE, FOREIGN_CURRENCY_MARKUP, CARD_REPLACEMENT_FEE,
     LOAN_PROCESSING_FEE, LOAN_FORECLOSURE_FEE, LOAN_CANCELLATION_FEE,
     LATE_PAYMENT_CHARGE, FINANCIAL_CHARGE).

Run:
    .venv/bin/python scripts/repopulate_combinatorial_data.py
"""
from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import func, select

from cms.core import clock
from cms.core.db import Base, engine, session_scope
from cms.core.ids import new
from cms.models import (
    Account,
    BeneficiaryBankAccount,
    Bill,
    BlockCode,
    Card,
    Client,
    Customer,
    Delinquency,
    FeeCharge,
    LedgerEntry,
    Loan,
    Policy,
    Product,
    Program,
    UpiHandle,
)
from cms.seed import (
    BLOCK_CODES,
    FEE_POLICIES,
    OTHER_POLICIES,
    WAIVER_POLICIES,
    _cycle_dates,
    _sr_permissible_policies,
    seed_catalog,
)
from cms.services.accounts import AccountService
from cms.services.authorisations import AuthorisationService, SettlementService
from cms.services.billing import BillingService
from cms.services.blockcodes import BlockCodeService
from cms.services.cards import CardService
from cms.services.delinquency import DelinquencyService
from cms.services.fees import FeeService
from cms.services.ledger import LedgerService
from cms.services.loans import LoanService
from cms.services.waivers import WaiverService


def _freeze(d: date) -> None:
    clock._value_date.set(d)


def _unfreeze() -> None:
    clock._value_date.set(None)


def _reset_database() -> None:
    """Drop and recreate all tables cleanly (zero leftover data)."""
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)


def _attach_program_policies(session, program_id: str, programme_code: str, cycle_day: int) -> None:
    """Attach full active Deterministic + Non-Deterministic policies to a program."""
    existing_codes = set(
        session.scalars(select(Policy.policy_code).where(Policy.program_id == program_id))
    )

    def _add(category: str, code: str, name: str, rules: dict, desc: str = "") -> Policy | None:
        if code in existing_codes:
            return None
        existing_codes.add(code)
        p = Policy(
            policy_id=new("policy"),
            program_id=program_id,
            policy_category=category,
            policy_code=code,
            policy_name=name,
            policy_version=1,
            policy_status="ACTIVE",
            rules=rules,
            effective_from=date(2024, 1, 1),
            description=desc,
            created_by="product.maker",
        )
        session.add(p)
        return p

    # Deterministic: all 10 FeeTypes
    for code, name, fee_type, method, values in FEE_POLICIES:
        _add("FEE", code, name, {"fee_type": fee_type, "fee_method": method, "gst_bp": 1800, **values})
    # Ensure JOINING_FEE, ANNUAL_MEMBERSHIP_FEE, CONVENIENCE_FEE, FOREIGN_CURRENCY_MARKUP,
    # CARD_REPLACEMENT_FEE, LOAN_PROCESSING_FEE, LOAN_FORECLOSURE_FEE, LOAN_CANCELLATION_FEE,
    # LATE_PAYMENT_CHARGE, FINANCIAL_CHARGE all exist on every program.
    extra_fees = [
        ("JOINING_FEE", "Joining Fee", "JOINING_FEE", "FLAT", {"flat_amount_paise": 50_000, "fee_class": "FEE"}),
        ("ANNUAL_MEMBERSHIP_FEE", "Annual Membership Fee", "ANNUAL_MEMBERSHIP_FEE", "FLAT", {"flat_amount_paise": 100_000, "fee_class": "FEE"}),
        ("CONVENIENCE_FEE", "Convenience Fee", "CONVENIENCE_FEE", "FLAT", {"flat_amount_paise": 15_000, "fee_class": "FEE"}),
        ("FOREIGN_CURRENCY_MARKUP", "Foreign Currency Markup", "FOREIGN_CURRENCY_MARKUP", "PERCENTAGE", {"percentage_bp": 350, "fee_class": "CHARGE"}),
        ("CARD_REPLACEMENT_FEE", "Card Replacement Fee", "CARD_REPLACEMENT_FEE", "FLAT", {"flat_amount_paise": 25_000, "fee_class": "FEE"}),
        ("LOAN_PROCESSING_FEE", "Loan Processing Fee", "LOAN_PROCESSING_FEE", "PERCENTAGE", {"percentage_bp": 200, "cap_paise": 250_000, "fee_class": "FEE"}),
        ("LOAN_FORECLOSURE_FEE", "Loan Foreclosure Fee", "LOAN_FORECLOSURE_FEE", "PERCENTAGE", {"percentage_bp": 300, "fee_class": "FEE"}),
        ("LOAN_CANCELLATION_FEE", "Loan Cancellation Fee", "LOAN_CANCELLATION_FEE", "FLAT", {"flat_amount_paise": 25_000, "fee_class": "FEE"}),
        ("LATE_PAYMENT_CHARGE", "Late Payment Charge", "LATE_PAYMENT_CHARGE", "SLAB", {
            "fee_class": "CHARGE",
            "slabs": [
                {"upto_paise": 500_000, "amount_paise": 30_000},
                {"upto_paise": 2_000_000, "amount_paise": 75_000},
                {"upto_paise": None, "amount_paise": 130_000},
            ],
        }),
        ("FINANCIAL_CHARGE", "Revolving Financial Charge", "FINANCIAL_CHARGE", "PERCENTAGE", {"percentage_bp": 350, "fee_class": "CHARGE"}),
    ]
    for code, name, ftype, method, vals in extra_fees:
        _add("FEE", code, name, {"fee_type": ftype, "fee_method": method, "gst_bp": 1800, **vals})

    _add("LIMIT", "LIMIT_INCLUSION", "Limit inclusion",
         {"fees": True, "charges": True, "emi_interest": True, "gst": True})
    _add("BILLING_CYCLE", "BILLING_CYCLE", f"Statement Calendar (Day {cycle_day})",
         {"cycle_dates": _cycle_dates(cycle_day, months_back=12, months_forward=12)})
    for code, name, rules in WAIVER_POLICIES:
        _add("WAIVER", code, name, rules)
    for cat, code, name, rules in OTHER_POLICIES:
        _add(cat, code, name, rules)
    for code, name, desc, rules in _sr_permissible_policies(programme_code):
        _add("SERVICE_REQUEST", code, name, rules, desc)

    # Non-Deterministic Support, Complaint, and Query policies
    _add("SUPPORT", "SUPPORT_BASE_QUERY", "Query Policy: Direct Core CMS API Fetch", {
        "policy_setup_type": "NON_DETERMINISTIC",
        "applies_to_category": "QUERIES",
        "catalogue_code": "*",
        "require_policy_lookup": False,
        "agent_instructions": "Answer customer queries directly using Core CMS Query APIs without policy lookup.",
    })
    _add("SUPPORT", "SUPPORT_BASE_COMPLAINT", "Complaint Policy: Base Acceptance", {
        "policy_setup_type": "NON_DETERMINISTIC",
        "applies_to_category": "COMPLAINTS",
        "catalogue_code": "*",
        "agent_instructions": "Accept and log any customer complaint accurately with the Service Request ID.",
    })
    _add("SUPPORT", "SUPPORT_FEE_WAIVER", "Support Policy: Fee Waiver", {
        "policy_setup_type": "NON_DETERMINISTIC",
        "applies_to_category": "SUPPORT",
        "catalogue_code": "FEE_WAIVER",
        "tagged_deterministic_policy_code": "LATE_PAYMENT_CHARGE",
        "agent_instructions": "Verify parent FEE policy and delinquency eligibility before logging FEE_WAIVER.",
    })
    _add("SUPPORT", "SUPPORT_LOAN_CONVERSION", "Support Policy: Loan Conversion", {
        "policy_setup_type": "NON_DETERMINISTIC",
        "applies_to_category": "SUPPORT",
        "catalogue_code": "LOAN_CONVERSION",
        "tagged_deterministic_policy_code": "LOAN_STANDARD",
        "agent_instructions": "Verify parent LOAN policy tenure/amount limits and quote APR before logging LOAN_CONVERSION.",
    })
    _add("SUPPORT", "SUPPORT_LOAN_FORECLOSURE", "Support Policy: Loan Foreclosure", {
        "policy_setup_type": "NON_DETERMINISTIC",
        "applies_to_category": "SUPPORT",
        "catalogue_code": "LOAN_FORECLOSURE",
        "tagged_deterministic_policy_code": "LOAN_STANDARD",
        "agent_instructions": "Check parent LOAN policy foreclosable flag and disclose foreclosure fee + GST before logging.",
    })
    _add("SUPPORT", "SUPPORT_LOAN_CANCELLATION", "Support Policy: Loan Cancellation", {
        "policy_setup_type": "NON_DETERMINISTIC",
        "applies_to_category": "SUPPORT",
        "catalogue_code": "LOAN_CANCELLATION",
        "tagged_deterministic_policy_code": "LOAN_STANDARD",
        "agent_instructions": "Check parent LOAN policy cancellable window and cancellation fee before logging.",
    })
    _add("SUPPORT", "SUPPORT_PAYMENT_LINK", "Support Policy: Payment Link", {
        "policy_setup_type": "NON_DETERMINISTIC",
        "applies_to_category": "SUPPORT",
        "catalogue_code": "PAYMENT_LINK",
        "agent_instructions": "Confirm registered email and send collection payment link immediately via STP.",
    })
    # Ensure standard BlockCodes exist on every program
    existing_bc = set(
        session.scalars(select(BlockCode.block_code_alias_name).where(BlockCode.program_id == program_id))
    )
    for alias, description, category, level, btype, priority, matrix in BLOCK_CODES:
        if alias in existing_bc:
            continue
        session.add(BlockCode(
            block_code_id=new("block_code"),
            program_id=program_id,
            block_code_alias_name=alias,
            block_code_description=description,
            block_code_category=category,
            block_code_level=level,
            block_code_type=btype,
            block_code_priority=priority,
            block_code_function_matrix=matrix,
            block_code_status="ACTIVE",
        ))
    session.flush()


def _create_customer_and_account(
    session,
    *,
    full_name: str,
    email: str,
    mobile: str,
    program_id: str,
    limit_paise: int = 20_000_000,
    form_factor: str = "CARD",
    card_category: str = "PHYSICAL_PERSONALISED",
    card_network: str = "VISA",
    extra_cards: list[tuple[str, str]] | None = None,
    with_upi: bool = False,
    with_beneficiary: bool = True,
) -> dict[str, Any]:
    from cms.services.customers import CustomerService

    parts = full_name.split(" ", 1)
    first_name = parts[0]
    last_name = parts[1] if len(parts) > 1 else "Kumar"
    prog_obj = session.get(Program, program_id)
    cs = CustomerService(session)
    rel = cs.create_relationship(
        client_id=prog_obj.client_id,
        full_name=full_name,
        mobile=mobile,
        email=email,
    )
    rel_id = rel.relationship_id
    cust = cs.open_customer(
        relationship_id=rel_id,
        program_id=program_id,
        first_name=first_name,
        last_name=last_name,
        mobile=mobile,
        email=email,
        cif=f"CIF{new('cif')[-7:].upper()}",
        kyc_status="VERIFIED",
    )
    cs.add_address(
        cust.customer_id,
        address_type="PERMANENT",
        line1="42 MG Road",
        city="Bengaluru",
        state="Karnataka",
        pincode="560001",
    )

    acc = AccountService(session).create(
        customer_id=cust.customer_id,
        program_id=program_id,
        allocated_limit_paise=limit_paise,
        cash_limit_paise=limit_paise // 5,
    )
    if hasattr(acc, "account_form_factor_type"):
        acc.account_form_factor_type = form_factor

    cards: list[Card] = []
    if form_factor == "CARD":
        c1 = CardService(session).issue(
            acc.account_id,
            category=card_category,
            network=card_network,
            customer_name=full_name.upper(),
        )
        CardService(session).activate(c1.card_id)
        cards.append(c1)
        for cat, net in (extra_cards or []):
            cx = CardService(session).issue(
                acc.account_id,
                category=cat,
                network=net,
                customer_name=full_name.upper(),
            )
            CardService(session).activate(cx.card_id)
            cards.append(cx)

    upi = None
    if with_upi or form_factor == "UPI":
        handle_slug = full_name.lower().replace(" ", ".")[:16]
        upi = UpiHandle(
            upi_handle_id=new("upi"),
            account_id=acc.account_id,
            vpa=f"{handle_slug}@unhold",
            handle_status="ACTIVE",
        )
        session.add(upi)

    bene = None
    if with_beneficiary:
        last4 = str(abs(hash(full_name)) % 8999 + 1000)
        bene = BeneficiaryBankAccount(
            beneficiary_id=new("bene"),
            relationship_id=rel_id,
            customer_id=cust.customer_id,
            account_holder_name=full_name,
            bank_name="HDFC Bank",
            account_number_masked=f"XXXXXX{last4}",
            account_number_last4=last4,
            ifsc_code="HDFC0001234",
            account_type="SAVINGS",
            status="VERIFIED",
        )
        session.add(bene)

    session.flush()
    return {"customer": cust, "account": acc, "cards": cards, "upi": upi, "beneficiary": bene}


def _spend(
    session,
    account_id: str,
    amount_paise: int,
    merchant: str,
    *,
    channel: str = "POS",
    cash: bool = False,
    settle: bool = True,
    reverse_auth: bool = False,
    currency: str = "INR",
    card_id: str | None = None,
) -> dict[str, Any]:
    auth_svc = AuthorisationService(session)
    stl_svc = SettlementService(session)
    auth = auth_svc.authorise(
        account_id=account_id,
        amount_paise=amount_paise,
        merchant_name=merchant,
        channel="ATM" if cash else channel,
        card_id=card_id,
    )
    if reverse_auth:
        stl = stl_svc.settle(auth.authorisation_id, settled_amount_paise=amount_paise)
        stl_svc.reverse(stl.settlement_id, reason="Merchant reversed settlement")
        return {"authorisation": auth, "settlement": stl}
    if not settle:
        return {"authorisation": auth, "settlement": None}
    stl = stl_svc.settle(auth.authorisation_id, settled_amount_paise=amount_paise)
    return {"authorisation": auth, "settlement": stl}


def _find_cycle_date_before(session, program_id: str, ref_date: date) -> date:
    pol = session.scalar(
        select(Policy).where(
            Policy.program_id == program_id,
            Policy.policy_category == "BILLING_CYCLE",
            Policy.policy_status == "ACTIVE",
        )
    )
    dates = sorted(date.fromisoformat(d) for d in (pol.rules or {}).get("cycle_dates", []))
    cands = [d for d in dates if d <= ref_date]
    return cands[-1] if cands else ref_date


def _find_next_cycle_date(session, program_id: str, after_date: date) -> date:
    pol = session.scalar(
        select(Policy).where(
            Policy.program_id == program_id,
            Policy.policy_category == "BILLING_CYCLE",
            Policy.policy_status == "ACTIVE",
        )
    )
    dates = sorted(date.fromisoformat(d) for d in (pol.rules or {}).get("cycle_dates", []))
    cands = [d for d in dates if d > after_date]
    return cands[0] if cands else after_date + timedelta(days=30)


def main() -> None:
    print("1/5 Wiping database and creating fresh schema...")
    _reset_database()

    today = date.today()
    summary: dict[str, Any] = {
        "generated_on": today.isoformat(),
        "programs": [],
        "accounts": [],
    }

    with session_scope() as session:
        # Base RBAC, teams, users, block codes, job catalog, client, and 6 products
        seed_catalog(session)
        client = session.scalar(select(Client).limit(1))

        # Add 7th ProductType: LOAN
        products: dict[str, Product] = {
            p.product_type: p for p in session.scalars(select(Product))
        }
        if "LOAN" not in products:
            p_loan = Product(
                product_id=new("product"),
                product_code="LN",
                product_type="LOAN",
                product_name="Term Loan",
                status="ACTIVE",
            )
            session.add(p_loan)
            session.flush()
            products["LOAN"] = p_loan

        # Repurpose the 3 default seed_catalog programs and create the remaining 6 so we have
        # an exact combinatorial set of 9 programs covering all 7 ProductTypes x 3 ProgramTypes
        # x 4 BillTypes x 7 cycle days (with zero leftover accounts).
        print("2/5 Creating all 9 combinatorial programs (all 7 ProductTypes, 3 ProgramTypes, 4 BillTypes, 7 cycle days)...")
        program_specs = [
            ("CC_PRIME_D5", "Unhold Prime Credit Card", "CREDIT_CARD", "UNSECURED", "STANDARD_MAD_TAD", 20, 3, 5, "prog_sapphiro_cc"),
            ("CC_SEC_D10", "Unhold FD-Backed Secured Card", "CREDIT_CARD", "SECURED", "TAD_ONLY", 18, 3, 10, None),
            ("CC_CORP_D15", "Unhold Corporate Expense Card", "CREDIT_CARD", "CORPORATE", "TAD_WITH_LOAN_OPTION", 20, 3, 15, None),
            ("CL_UPI_D20", "Unhold Flexi UPI Credit Line", "CREDIT_LINE", "UNSECURED", "STATEMENT_TO_LOAN", 15, 5, 20, "prog_paytm_cl"),
            ("PP_FOREX_D1", "Unhold Forex & Transit Prepaid", "PREPAID_CARD", "SECURED", "TAD_ONLY", 0, 0, 1, None),
            ("PL_INST_D5", "Unhold Instant Personal Loan", "PERSONAL_LOAN", "UNSECURED", "STANDARD_MAD_TAD", 0, 5, 5, "prog_personal_loan"),
            ("AL_DRIVE_D10", "Unhold Drive Auto Loan", "AUTO_LOAN", "SECURED", "STANDARD_MAD_TAD", 0, 5, 10, None),
            ("HL_NEST_D25", "Unhold Nest Home Loan", "HOME_LOAN", "SECURED", "STANDARD_MAD_TAD", 0, 5, 25, None),
            ("LN_BIZ_D28", "Unhold Business Term Loan", "LOAN", "CORPORATE", "STANDARD_MAD_TAD", 0, 5, 28, None),
        ]
        progs: dict[str, Program] = {}
        for code, name, prod_type, prog_type, bill_type, if_days, grace, cday, existing_id in program_specs:
            pr = session.get(Program, existing_id) if existing_id else None
            if pr is not None:
                pr.programme_code = code
                pr.program_name = name
                pr.program_type = prog_type
                pr.interest_free_days = if_days
                pr.grace_days = grace
                pr.default_bill_type = bill_type
                pr.status = "ACTIVE"
                # Refresh BILLING_CYCLE policy to exact cycle day
                bc_pol = session.scalar(
                    select(Policy).where(
                        Policy.program_id == pr.program_id,
                        Policy.policy_category == "BILLING_CYCLE",
                    )
                )
                if bc_pol:
                    bc_pol.rules = {"cycle_dates": _cycle_dates(cday, months_back=12, months_forward=12)}
            else:
                pr = Program(
                    program_id=new("program"),
                    client_id=client.client_id,
                    product_id=products[prod_type].product_id,
                    programme_code=code,
                    program_name=name,
                    interest_free_days=if_days,
                    grace_days=grace,
                    default_bill_type=bill_type,
                    gst_bp=1800,
                    status="ACTIVE",
                    created_by="product.maker",
                )
                session.add(pr)
                session.flush()
            _attach_program_policies(session, pr.program_id, code, cday)
            progs[code] = pr
            summary["programs"].append({
                "program_id": pr.program_id,
                "programme_code": code,
                "program_name": name,
                "product_type": prod_type,
                "program_type": prog_type,
                "bill_type": bill_type,
                "cycle_day": cday,
            })

        print("3/5 Creating combinatorial accounts, form factors, transactions, fees, loans, and repayments...")
        billing = BillingService(session)
        fees = FeeService(session)
        loans = LoanService(session)
        waivers = WaiverService(session)
        blocks = BlockCodeService(session)
        delinq = DelinquencyService(session)
        cards_svc = CardService(session)

        def _record(label: str, bundle: dict[str, Any], notes: str) -> None:
            acc = bundle["account"]
            bal = LedgerService(session).balance(acc.account_id)
            d = session.scalar(select(Delinquency).where(Delinquency.account_id == acc.account_id))
            summary["accounts"].append({
                "scenario": label,
                "account_id": acc.account_id,
                "customer": bundle["customer"].customer_full_name,
                "program": session.get(Program, acc.program_id).programme_code,
                "status": acc.account_status,
                "dpd": d.dpd if d else 0,
                "bucket": d.bucket if d else "CURRENT",
                "total_outstanding_paise": bal.total_outstanding_paise,
                "surplus_paise": bal.surplus_paise,
                "notes": notes,
            })

        # ------------------------------------------------------------------
        # GROUP A: Repayments BEFORE & AFTER Bill, BEFORE / ON / AFTER PDD
        # + ALL Transaction Codes, ALL Form Factors, ALL 10 FeeTypes
        # ------------------------------------------------------------------

        # 1. Pre-Bill Full Repayment + Pre-Bill Partial + All Card Categories & Networks + Card Replacement Fee + Joining/Annual/Convenience/Forex Fees
        p_cc = progs["CC_PRIME_D5"]
        cycle_prev = _find_cycle_date_before(session, p_cc.program_id, today - timedelta(days=35))
        cycle_curr = _find_next_cycle_date(session, p_cc.program_id, cycle_prev)

        _freeze(cycle_prev - timedelta(days=10))
        b1 = _create_customer_and_account(
            session,
            full_name="Aarav Mehta",
            email="aarav.mehta@example.com",
            mobile="9810010001",
            program_id=p_cc.program_id,
            limit_paise=30_000_000,
            form_factor="CARD",
            card_category="PHYSICAL_PERSONALISED",
            card_network="VISA",
            extra_cards=[
                ("VIRTUAL", "MASTERCARD"),
                ("ADD_ON_CARD", "RUPAY"),
                ("PHYSICAL_INSTANT", "DINERS"),
            ],
            with_upi=True,
        )
        acc1 = b1["account"]
        # Joining fee, Annual Membership fee, Convenience fee, Foreign Currency Markup
        fees.charge(acc1.account_id, fee_code="JOINING_FEE", narrative="JOINING_FEE onboarding")
        fees.charge(acc1.account_id, fee_code="ANNUAL_MEMBERSHIP_FEE", narrative="ANNUAL_MEMBERSHIP_FEE year 1")
        fees.charge(acc1.account_id, fee_code="CONVENIENCE_FEE", base_amount_paise=1_000_000, narrative="CONVENIENCE_FEE rent payment")
        fees.charge(acc1.account_id, fee_code="FOREIGN_CURRENCY_MARKUP", base_amount_paise=2_000_000, narrative="FOREIGN_CURRENCY_MARKUP USD txn")
        # Card replacement with fee (creates REPLACED card category + CARD_REPLACEMENT_FEE)
        repl_card = cards_svc.replace(b1["cards"][0].card_id, reason="Damaged chip", charge_fee=True)
        repl_card.card_category = "REPLACED"
        # Retail spends across POS, ECOM, CONTACTLESS, BBPS, PG, ATM Cash Advance
        _spend(session, acc1.account_id, 1_500_000, "Apple Store BKC", channel="POS")
        _spend(session, acc1.account_id, 850_000, "Amazon India", channel="ECOM")
        _spend(session, acc1.account_id, 250_000, "Starbucks Tap", channel="CONTACTLESS")
        _spend(session, acc1.account_id, 300_000, "BESCOM Utility", channel="BBPS")
        _spend(session, acc1.account_id, 400_000, "Razorpay Travel", channel="PG")
        _spend(session, acc1.account_id, 500_000, "HDFC ATM Cash", channel="ATM", cash=True)
        # Pending Auth Hold + Reversed Auth
        _spend(session, acc1.account_id, 200_000, "Taj Hotel Hold", channel="POS", settle=False)
        _spend(session, acc1.account_id, 150_000, "Uber Preauth Cancelled", channel="ECOM", reverse_auth=True)
        # Pre-bill PARTIAL repayment before cycle closes
        _freeze(cycle_prev - timedelta(days=3))
        billing.receive_repayment(acc1.account_id, amount_paise=1_000_000, external_ref="PREBILL-PARTIAL-01")
        # Generate statement & pay FULL TAD BEFORE PDD
        _freeze(cycle_prev)
        bill1 = billing.run_statement(acc1.account_id, as_of=cycle_prev)
        _freeze(bill1.payment_due_date - timedelta(days=5))
        billing.receive_repayment(acc1.account_id, amount_paise=bill1.total_amount_due_paise, external_ref="POSTBILL-BEFORE-PDD-TAD")
        # Waive convenience fee on a fresh fee charge to populate 7001 WAIVER
        fc_waive = fees.charge(acc1.account_id, fee_code="CONVENIENCE_FEE", base_amount_paise=1_000_000, narrative="CONVENIENCE_FEE waived")
        waivers.waive_fee(fc_waive.fee_charge_id, reason="Goodwill waiver", approved_by="ops.checker")
        _unfreeze()
        _record("PRE_BILL_PARTIAL + POST_BILL_BEFORE_PDD_TAD + ALL_CARDS_AND_FEES", b1,
                "All 5 CardCategories, 4 CardNetworks, UPI, POS/ECOM/CONTACTLESS/BBPS/PG/ATM, Auth Hold & Reversal, Waiver")

        # 2. Pre-Bill FULL Repayment + Pre-Bill OVERPAYMENT -> Surplus + Surplus Payout (7002/7003) + Settlement Refund (1003)
        _freeze(cycle_prev - timedelta(days=8))
        b2 = _create_customer_and_account(
            session,
            full_name="Diya Kulkarni",
            email="diya.kulkarni@example.com",
            mobile="9810010002",
            program_id=progs["CC_SEC_D10"].program_id,
            limit_paise=15_000_000,
            form_factor="CARD",
            card_category="VIRTUAL",
            card_network="MASTERCARD",
        )
        acc2 = b2["account"]
        sp2 = _spend(session, acc2.account_id, 1_200_000, "MakeMyTrip Flight", channel="ECOM")
        # Pre-bill full + overpayment -> creates surplus
        _freeze(cycle_prev - timedelta(days=4))
        billing.receive_repayment(acc2.account_id, amount_paise=1_500_000, external_ref="PREBILL-OVERPAY-SURPLUS")
        # Settlement refund adds further credit
        SettlementService(session).refund(sp2["settlement"].settlement_id, amount_paise=300_000, reason="Partial flight refund")
        # Surplus payout via ServiceRequestService or LedgerService
        bal2 = LedgerService(session).balance(acc2.account_id)
        if bal2.surplus_paise > 0 and b2["beneficiary"]:
            from cms.models import User
            from cms.services.service_requests import ServiceRequestService

            ops_user = session.scalar(select(User).where(User.user_code == "ops.one"))
            sr_surplus = ServiceRequestService(session).create(
                account_id=acc2.account_id,
                catalogue_code="SURPLUS_WITHDRAWAL",
                parameters={
                    "beneficiary_id": b2["beneficiary"].beneficiary_id,
                    "amount_paise": min(200_000, bal2.surplus_paise),
                    "reason": "Customer requested surplus bank refund",
                },
                actor="agent.one",
            )
            if ops_user:
                ServiceRequestService(session).resolve(
                    sr_surplus.service_request_id,
                    resolution="APPROVED",
                    reason="Verified beneficiary",
                    actor_user_id=ops_user.user_id,
                )
        _unfreeze()
        _record("PRE_BILL_OVERPAYMENT + REFUND + SURPLUS_PAYOUT", b2,
                "TAD_ONLY Secured Card (Cycle Day 10), Refund 1003, Surplus 7002 & Payout 7003")

        # 3. Post-Bill BEFORE PDD: MAD-only payment (revolver -> accrues FINANCIAL_CHARGE) + EMI Conversion + Loan Foreclosure (LOAN_PROCESSING_FEE + LOAN_FORECLOSURE_FEE)
        p_corp = progs["CC_CORP_D15"]
        c_corp_prev = _find_cycle_date_before(session, p_corp.program_id, today - timedelta(days=40))
        c_corp_curr = _find_next_cycle_date(session, p_corp.program_id, c_corp_prev)
        _freeze(c_corp_prev - timedelta(days=12))
        b3 = _create_customer_and_account(
            session,
            full_name="Rohan Deshmukh",
            email="rohan.deshmukh@example.com",
            mobile="9810010003",
            program_id=p_corp.program_id,
            limit_paise=40_000_000,
            form_factor="CARD",
            card_category="PHYSICAL_PERSONALISED",
            card_network="RUPAY",
        )
        acc3 = b3["account"]
        sp3a = _spend(session, acc3.account_id, 3_000_000, "Croma MacBook Pro", channel="POS")
        sp3b = _spend(session, acc3.account_id, 2_000_000, "IKEA Office Furniture", channel="ECOM")
        sp3c = _spend(session, acc3.account_id, 1_800_000, "Reliance Digital TV", channel="POS")
        # Convert sp3a to EMI & keep active; convert sp3b to EMI & FORECLOSE; convert sp3c to EMI & CANCEL
        entry_ids = [
            e.entry_id for e in session.scalars(
                select(LedgerEntry).where(
                    LedgerEntry.account_id == acc3.account_id,
                    LedgerEntry.ledger_code == "PRINCIPAL",
                    LedgerEntry.entry_direction == "D",
                ).order_by(LedgerEntry.created_at)
            )
        ]
        if len(entry_ids) >= 3:
            q_act = loans.quote_conversion(acc3.account_id, entry_ids=[entry_ids[0]], tenure_months=6)
            loans.convert(acc3.account_id, quote_id=q_act.quote_id, consent_ref="CONSENT-EMI-ACTIVE")
            q_fc = loans.quote_conversion(acc3.account_id, entry_ids=[entry_ids[1]], tenure_months=6)
            ln_fc = loans.convert(acc3.account_id, quote_id=q_fc.quote_id, consent_ref="CONSENT-EMI-FORECLOSE")
            fq = loans.quote_foreclosure(ln_fc.loan_id)
            loans.execute_foreclosure(fq.loan_foreclosure_id, consent_ref="CONSENT-FC-EXEC")
            if not session.scalar(select(FeeCharge).where(FeeCharge.fee_type == "LOAN_FORECLOSURE_FEE")):
                fees.charge(acc3.account_id, fee_code="LOAN_FORECLOSURE_FEE", base_amount_paise=2_000_000, narrative="LOAN_FORECLOSURE_FEE on early loan foreclosure")
            q_cn = loans.quote_conversion(acc3.account_id, entry_ids=[entry_ids[2]], tenure_months=6)
            ln_cn = loans.convert(acc3.account_id, quote_id=q_cn.quote_id, consent_ref="CONSENT-EMI-CANCEL")
            loans.cancel(ln_cn.loan_id, reason="Customer cancelled within cooling-off window")
        # Also post another retail spend, generate bill, pay MAD-only before PDD -> revolves into FINANCIAL_CHARGE
        _spend(session, acc3.account_id, 1_500_000, "Taj Corporate Dinner", channel="POS")
        _freeze(c_corp_prev)
        bill3 = billing.run_statement(acc3.account_id, as_of=c_corp_prev)
        _freeze(bill3.payment_due_date - timedelta(days=2))
        mad3 = max(100_000, bill3.minimum_amount_due_paise)
        billing.receive_repayment(acc3.account_id, amount_paise=mad3, external_ref="POSTBILL-BEFORE-PDD-MAD")
        # Next cycle triggers EMI instalment billing + revolving FINANCIAL_CHARGE
        _freeze(c_corp_curr)
        loans.post_due_installments(as_of=c_corp_curr)
        fees.charge(acc3.account_id, fee_code="FINANCIAL_CHARGE", base_amount_paise=max(500_000, bill3.total_amount_due_paise - mad3), narrative="FINANCIAL_CHARGE revolving balance")
        billing.run_statement(acc3.account_id, as_of=c_corp_curr)
        _unfreeze()
        _record("POST_BILL_BEFORE_PDD_MAD + EMI_ACTIVE_FORECLOSED_CANCELLED + FINANCIAL_CHARGE", b3,
                "TAD_WITH_LOAN_OPTION Corporate Card (Day 15), Loan Processing/Foreclosure/Cancellation Fees + Revolving Interest")

        # 4. Post-Bill ON PDD exact Full Repayment + UPI Form Factor (STATEMENT_TO_LOAN Credit Line, Day 20)
        p_cl = progs["CL_UPI_D20"]
        c_cl_prev = _find_cycle_date_before(session, p_cl.program_id, today - timedelta(days=30))
        _freeze(c_cl_prev - timedelta(days=8))
        b4 = _create_customer_and_account(
            session,
            full_name="Sneha Iyer",
            email="sneha.iyer@example.com",
            mobile="9810010004",
            program_id=p_cl.program_id,
            limit_paise=10_000_000,
            form_factor="UPI",
            with_upi=True,
        )
        acc4 = b4["account"]
        _spend(session, acc4.account_id, 950_000, "Swiggy UPI Merchant", channel="ECOM")
        _freeze(c_cl_prev)
        bill4 = billing.run_statement(acc4.account_id, as_of=c_cl_prev)
        _freeze(bill4.payment_due_date)
        billing.receive_repayment(acc4.account_id, amount_paise=bill4.total_amount_due_paise, external_ref="POSTBILL-ON-PDD-FULL")
        _unfreeze()
        _record("POST_BILL_ON_PDD_FULL + UPI_CREDIT_LINE", b4,
                "STATEMENT_TO_LOAN Credit Line (Day 20), FormFactor=UPI, paid exact on PDD")

        # 5. Post-Bill AFTER PDD Full Cure Repayment (triggers LATE_PAYMENT_CHARGE, then cured) + WALLET Form Factor (Prepaid, Day 1)
        p_pp = progs["PP_FOREX_D1"]
        c_pp_prev = _find_cycle_date_before(session, p_pp.program_id, today - timedelta(days=35))
        _freeze(c_pp_prev - timedelta(days=6))
        b5 = _create_customer_and_account(
            session,
            full_name="Kabir Malhotra",
            email="kabir.malhotra@example.com",
            mobile="9810010005",
            program_id=p_pp.program_id,
            limit_paise=5_000_000,
            form_factor="WALLET",
        )
        acc5 = b5["account"]
        _spend(session, acc5.account_id, 400_000, "Delhi Metro & Forex Wallet", channel="CONTACTLESS")
        _freeze(c_pp_prev)
        bill5 = billing.run_statement(acc5.account_id, as_of=c_pp_prev)
        # Advance past PDD + grace to trigger Late Payment Charge, then pay full cure
        _freeze(bill5.payment_due_date + timedelta(days=6))
        delinq.recompute(acc5.account_id, as_of=bill5.payment_due_date + timedelta(days=6))
        fees.charge(acc5.account_id, fee_code="LATE_PAYMENT_CHARGE", base_amount_paise=bill5.total_amount_due_paise, narrative="LATE_PAYMENT_CHARGE after PDD")
        bal5 = LedgerService(session).balance(acc5.account_id)
        billing.receive_repayment(acc5.account_id, amount_paise=bal5.total_outstanding_paise, external_ref="POSTBILL-AFTER-PDD-CURE")
        delinq.recompute(acc5.account_id, as_of=bill5.payment_due_date + timedelta(days=6))
        _unfreeze()
        _record("POST_BILL_AFTER_PDD_CURE + PREPAID_WALLET", b5,
                "PREPAID_CARD (Day 1), FormFactor=WALLET, LPC assessed after PDD then fully cured")

        # 6. Post-Bill OVERPAYMENT (Surplus after bill) + ACCOUNT Form Factor (Personal Loan, Day 5)
        c_pl_prev = _find_cycle_date_before(session, progs["PL_INST_D5"].program_id, today - timedelta(days=32))
        _freeze(c_pl_prev - timedelta(days=5))
        b6 = _create_customer_and_account(
            session,
            full_name="Meera Nair",
            email="meera.nair@example.com",
            mobile="9810010006",
            program_id=progs["PL_INST_D5"].program_id,
            limit_paise=25_000_000,
            form_factor="ACCOUNT",
        )
        acc6 = b6["account"]
        _spend(session, acc6.account_id, 2_000_000, "Personal Loan Disbursal", channel="INTERNAL")
        _freeze(c_pl_prev)
        bill6 = billing.run_statement(acc6.account_id, as_of=c_pl_prev)
        _freeze(bill6.payment_due_date - timedelta(days=1))
        billing.receive_repayment(acc6.account_id, amount_paise=bill6.total_amount_due_paise + 250_000, external_ref="POSTBILL-OVERPAY-SURPLUS")
        _unfreeze()
        _record("POST_BILL_OVERPAYMENT + PERSONAL_LOAN_ACCOUNT_FF", b6,
                "PERSONAL_LOAN (Day 5), FormFactor=ACCOUNT, Post-bill overpayment creating surplus")

        # ------------------------------------------------------------------
        # GROUP B: Remaining Program Types (AUTO_LOAN, HOME_LOAN, LOAN)
        # + All Account Statuses (NEW, SOFT_BLOCK, HARD_BLOCK, DORMANT, USER_CLOSED)
        # ------------------------------------------------------------------

        # 7. Auto Loan (Day 10) — SOFT_BLOCK (Temporary Account Block)
        b7 = _create_customer_and_account(
            session,
            full_name="Vikramaditya Rao",
            email="vikram.rao@example.com",
            mobile="9810010007",
            program_id=progs["AL_DRIVE_D10"].program_id,
            limit_paise=80_000_000,
            form_factor="ACCOUNT",
        )
        _spend(session, b7["account"].account_id, 15_000_000, "Hyundai Creta Auto Disbursal", channel="INTERNAL")
        blocks.apply(account_id=b7["account"].account_id, alias="ACCOUNT_TEMP_BLOCK", reason="Customer requested temporary freeze", actor="ops.maker")
        b7["account"].account_status = "SOFT_BLOCK"
        _record("AUTO_LOAN_SOFT_BLOCK", b7, "AUTO_LOAN (Day 10), AccountStatus=SOFT_BLOCK")

        # 8. Home Loan (Day 25) — HARD_BLOCK
        b8 = _create_customer_and_account(
            session,
            full_name="Ananya Chatterjee",
            email="ananya.c@example.com",
            mobile="9810010008",
            program_id=progs["HL_NEST_D25"].program_id,
            limit_paise=500_000_000,
            form_factor="ACCOUNT",
        )
        _spend(session, b8["account"].account_id, 120_000_000, "Home Loan Tranche 1", channel="INTERNAL")
        b8["account"].account_status = "HARD_BLOCK"
        _record("HOME_LOAN_HARD_BLOCK", b8, "HOME_LOAN (Day 25), AccountStatus=HARD_BLOCK")

        # 9. Business Term Loan (Day 28) — DORMANT
        b9 = _create_customer_and_account(
            session,
            full_name="Siddharth Kapoor",
            email="siddharth.kapoor@example.com",
            mobile="9810010009",
            program_id=progs["LN_BIZ_D28"].program_id,
            limit_paise=100_000_000,
            form_factor="ACCOUNT",
        )
        b9["account"].account_status = "DORMANT"
        _record("TERM_LOAN_DORMANT", b9, "LOAN (Day 28), AccountStatus=DORMANT")

        # 10. Credit Card — NEW (No transactions yet)
        b10 = _create_customer_and_account(
            session,
            full_name="Neha Verma",
            email="neha.verma@example.com",
            mobile="9810010010",
            program_id=p_cc.program_id,
            limit_paise=10_000_000,
            form_factor="CARD",
            card_category="PHYSICAL_INSTANT",
            card_network="VISA",
        )
        b10["account"].account_status = "NEW"
        _record("CREDIT_CARD_NEW", b10, "CREDIT_CARD (Day 5), AccountStatus=NEW")

        # 11. Credit Card — USER_CLOSED (Paid in full and closed)
        b11 = _create_customer_and_account(
            session,
            full_name="Arjun Sengupta",
            email="arjun.sengupta@example.com",
            mobile="9810010011",
            program_id=p_cc.program_id,
            limit_paise=12_000_000,
            form_factor="CARD",
            card_category="PHYSICAL_PERSONALISED",
            card_network="MASTERCARD",
        )
        _spend(session, b11["account"].account_id, 400_000, "Zomato Dining", channel="POS")
        billing.receive_repayment(b11["account"].account_id, amount_paise=400_000, external_ref="CLOSE-FULL-PAY")
        AccountService(session).close(b11["account"].account_id, reason="Customer requested voluntary closure", actor="ops.checker")
        _record("CREDIT_CARD_USER_CLOSED", b11, "CREDIT_CARD (Day 5), AccountStatus=USER_CLOSED (zero balance)")

        # ------------------------------------------------------------------
        # GROUP C: ALL 8 DELINQUENT BUCKETS (BUCKET_1_29 -> BUCKET_ABOVE_209)
        # via real time-simulation + Post-Bill AFTER PDD partial (< MAD) payment
        # ------------------------------------------------------------------
        print("4/5 Simulating all 8 delinquency buckets (BUCKET_1_29 through BUCKET_ABOVE_209)...")
        delinq_specs = [
            ("BUCKET_1_29", 15, "Priya Menon", "priya.menon@example.com", "9810020001", "CC_PRIME_D5", 1_800_000, True),
            ("BUCKET_30_59", 45, "Karan Malhotra", "karan.m@example.com", "9810020002", "CC_SEC_D10", 2_500_000, False),
            ("BUCKET_60_89", 75, "Pooja Sharma", "pooja.sharma@example.com", "9810020003", "CC_CORP_D15", 3_200_000, False),
            ("BUCKET_90_119", 105, "Rajeshwari Pillai", "rajeshwari.p@example.com", "9810020004", "CL_UPI_D20", 4_100_000, False),
            ("BUCKET_120_149", 135, "Devansh Joshi", "devansh.j@example.com", "9810020005", "PL_INST_D5", 5_500_000, False),
            ("BUCKET_150_179", 165, "Nandini Bose", "nandini.b@example.com", "9810020006", "AL_DRIVE_D10", 6_800_000, False),
            ("BUCKET_180_209", 195, "Harshvardhan Gill", "harsh.gill@example.com", "9810020007", "HL_NEST_D25", 8_200_000, False),
            ("BUCKET_ABOVE_209", 225, "Tanvi Agarwal", "tanvi.agarwal@example.com", "9810020008", "LN_BIZ_D28", 9_500_000, False),
        ]
        for target_bucket, target_dpd, name, email, mob, prog_code, spend_paise, post_partial_after_pdd in delinq_specs:
            pr = progs[prog_code]
            # Position bill so its payment_due_date is ~target_dpd days before today
            approx_bill_date = today - timedelta(days=target_dpd + max(pr.interest_free_days, 15))
            bill_date = _find_cycle_date_before(session, pr.program_id, approx_bill_date)

            _freeze(bill_date - timedelta(days=5))
            bd = _create_customer_and_account(
                session,
                full_name=name,
                email=email,
                mobile=mob,
                program_id=pr.program_id,
                limit_paise=max(20_000_000, spend_paise * 3),
                form_factor="CARD" if prog_code.startswith("CC") else ("UPI" if prog_code.startswith("CL") else "ACCOUNT"),
            )
            acc_d = bd["account"]
            if spend_paise > 4_000_000:
                _spend(session, acc_d.account_id, 4_000_000, f"{name} Spend 1", channel="POS")
                _spend(session, acc_d.account_id, spend_paise - 4_000_000, f"{name} Spend 2", channel="ECOM")
            else:
                _spend(session, acc_d.account_id, spend_paise, f"{name} Delinquent Spend", channel="POS")

            _freeze(bill_date)
            bill_d = billing.run_statement(acc_d.account_id, as_of=bill_date)
            # Align exact payment_due_date so DPD on `today` lands cleanly in target_bucket
            bill_d.payment_due_date = today - timedelta(days=target_dpd)
            session.flush()

            # Optional: Post-bill AFTER PDD partial (< MAD) repayment (still delinquent)
            if post_partial_after_pdd:
                _freeze(bill_d.payment_due_date + timedelta(days=4))
                billing.receive_repayment(
                    acc_d.account_id,
                    amount_paise=max(50_000, bill_d.minimum_amount_due_paise // 3),
                    external_ref="POSTBILL-AFTER-PDD-PARTIAL-LT-MAD",
                )

            # Assess Late Payment Charge + Financial Charge after PDD
            _freeze(today)
            fees.charge(acc_d.account_id, fee_code="LATE_PAYMENT_CHARGE", base_amount_paise=bill_d.total_amount_due_paise, narrative=f"LATE_PAYMENT_CHARGE {target_bucket}")
            fees.charge(acc_d.account_id, fee_code="FINANCIAL_CHARGE", base_amount_paise=bill_d.total_amount_due_paise, narrative=f"FINANCIAL_CHARGE {target_bucket}")
            delinq.recompute(acc_d.account_id, as_of=today)
            if target_bucket == "BUCKET_ABOVE_209":
                acc_d.account_status = "WRITE_OFF_CLOSED"
            _unfreeze()
            _record(
                f"DELINQUENCY_{target_bucket}",
                bd,
                f"{prog_code} · ~{target_dpd} DPD ({target_bucket})" + (" · Post-bill after-PDD partial < MAD" if post_partial_after_pdd else ""),
            )

        session.commit()

        # ------------------------------------------------------------------
        # VERIFY INTEGRITY & COVERAGE
        # ------------------------------------------------------------------
        print("5/5 Verifying double-entry ledger integrity and combinatorial coverage...")
        dr_total = session.scalar(
            select(func.coalesce(func.sum(LedgerEntry.billing_amount_paise), 0)).where(LedgerEntry.entry_direction == "D")
        )
        cr_total = session.scalar(
            select(func.coalesce(func.sum(LedgerEntry.billing_amount_paise), 0)).where(LedgerEntry.entry_direction == "C")
        )
        assert dr_total == cr_total, f"Ledger imbalance: DR={dr_total} != CR={cr_total}"

        summary["verification"] = {
            "total_programs": session.scalar(select(func.count(Program.program_id))),
            "total_policies": session.scalar(select(func.count(Policy.policy_id))),
            "total_accounts": session.scalar(select(func.count(Account.account_id))),
            "total_cards": session.scalar(select(func.count(Card.card_id))),
            "total_upi_handles": session.scalar(select(func.count(UpiHandle.upi_handle_id))),
            "total_bills": session.scalar(select(func.count(Bill.bill_id))),
            "total_loans": session.scalar(select(func.count(Loan.loan_id))),
            "total_fee_charges": session.scalar(select(func.count(FeeCharge.fee_charge_id))),
            "fee_types_present": sorted(set(session.scalars(select(FeeCharge.fee_type)))),
            "delinquency_buckets_present": sorted(set(session.scalars(select(Delinquency.bucket)))),
            "account_statuses_present": sorted(set(session.scalars(select(Account.account_status)))),
            "card_categories_present": sorted(set(session.scalars(select(Card.card_category)))),
            "card_networks_present": sorted(set(session.scalars(select(Card.card_network)))),
            "ledger_entries": session.scalar(select(func.count(LedgerEntry.entry_id))),
            "ledger_dr_paise": dr_total,
            "ledger_cr_paise": cr_total,
            "ledger_balanced": dr_total == cr_total,
        }

    out_path = ROOT / "var" / "combinatorial_seed_summary.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary["verification"], indent=2))
    print(f"\nSaved full summary to {out_path}")


if __name__ == "__main__":
    main()
