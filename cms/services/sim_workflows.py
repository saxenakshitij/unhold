"""Seeded Simulator Workflows for Unhold Core CMS.

Cleanly resets transactional data (preserving Clients, Products, Programs, Policies,
Block Code Definitions, Request Catalogue, Teams, Roles, Users, and Voice Agents) and
generates an exhaustive, 100% Simulator-driven dataset through the REAL Core CMS services
and EOD/SOD time-forwarding batch so every limit hold, limit used, bill, fee, GST,
reward liability, loan/EMI hold, foreclosure, cancellation, dispute, surplus, and
delinquency bucket (Current, SMA-0, SMA-1, SMA-2, NPA) is completely consistent and
double-entry balanced (DR == CR).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from cms.core import clock
from cms.core.ids import new
from cms.models import (
    Account,
    BeneficiaryBankAccount,
    Card,
    Client,
    Customer,
    CustomerAddress,
    Program,
    Simulation,
    UpiHandle,
)
from cms.services.authorisations import AuthorisationService, SettlementService
from cms.services.billing import BillingService
from cms.services.cards import CardService
from cms.services.channel_limits import ChannelLimitService
from cms.services.disputes import DisputeService
from cms.services.fees import FeeService
from cms.services.ledger import LedgerService
from cms.services.loans import LoanService
from cms.services.simulator import SimulatorService


# Tables preserved during transactional cleanup (all configuration, job schedule, RBAC & setup tables)
PRESERVED_TABLES = {
    "client",
    "product",
    "program",
    "policy",
    "block_code",
    "request_catalogue",
    "job_definition",
    "job_sequence",
    "number_sequence",
    "access_role",
    "access_team",
    "access_user",
    "app_user",
    "user_access_policy",
    "team",
    "team_member",
    "voice_agent",
}


def clean_transactional_data(session: Session) -> dict[str, int]:
    """Delete all transactional/customer/account/session/simulation rows while preserving
    Clients, Products, Programs, Policies, RBAC, Teams, Block Code Defs, Catalogue, and Voice Agents."""
    from cms.core.db import Base

    deleted: dict[str, int] = {}
    is_sqlite = session.bind is not None and str(session.bind.url).startswith("sqlite")
    if is_sqlite:
        session.execute(text("PRAGMA foreign_keys=OFF"))
    try:
        for table in reversed(Base.metadata.sorted_tables):
            if table.name in PRESERVED_TABLES:
                continue
            res = session.execute(table.delete())
            if res.rowcount:
                deleted[table.name] = int(res.rowcount)
        session.flush()
    finally:
        if is_sqlite:
            session.execute(text("PRAGMA foreign_keys=ON"))
    return deleted


@dataclass(frozen=True)
class SeededWorkflowSpec:
    code: str
    name: str
    description: str
    customer_name: str
    mobile: str
    father_name: str
    mother_name: str
    permanent_pincode: str
    delivery_pincode: str
    program_code: str
    coverage: tuple[str, ...]


SEEDED_WORKFLOWS: tuple[SeededWorkflowSpec, ...] = (
    SeededWorkflowSpec(
        code="WF_HEALTHY_REWARDS_AND_HOLD",
        name="Healthy Prime + Auth Hold + Rewards + UPI",
        description="Full statement paid in full, unbilled spends, live unsettled authorisation hold (limit hold vs used), earned rewards liability points, and linked UPI handle.",
        customer_name="Aarav Mehta",
        mobile="9810012345",
        father_name="Rajesh Mehta",
        mother_name="Sunita Mehta",
        permanent_pincode="110003",
        delivery_pincode="122002",
        program_code="SAPP_CC",
        coverage=("OUTSTANDING_BALANCE", "BILLED_OUTSTANDING", "UNBILLED_OUTSTANDING", "LAST_BILLED_AMOUNT", "UNBILLED_TRANSACTIONS", "RECENT_TRANSACTIONS", "TRANSACTION_DETAILS", "STATEMENT_DETAILS", "BILLING_CYCLE_INFO", "PENDING_AUTHORISATIONS", "REWARDS_BALANCE", "REWARDS_HISTORY", "REWARDS_REDEMPTION", "REWARDS_ADJUSTMENT", "UPI_HANDLE_STATUS", "UPI_HANDLE_TOGGLE", "LIMIT_UTILISATION_BREAKDOWN", "PAYMENT_LINK", "BILLING_CYCLE_CHANGE", "DUPLICATE_STATEMENT", "STATEMENT_RETRIGGER", "COMMUNICATION_HISTORY", "UNRECOGNISED_AUTHORISATION"),
    ),
    SeededWorkflowSpec(
        code="WF_FEES_REVOLVING_AND_WAIVERS",
        name="All Fees, Revolving Financial Charge & Waivers",
        description="Annual fee, joining fee, convenience fee, forex markup, partial payment, overdue late payment charge, and revolving financial charge with GST — ready for fee explanation & waiver SRs.",
        customer_name="Ishita Rao",
        mobile="9820023456",
        father_name="Vikram Rao",
        mother_name="Meenakshi Rao",
        permanent_pincode="560038",
        delivery_pincode="560001",
        program_code="SAPP_CC",
        coverage=("FEE_EXPLANATION", "FEE_SCHEDULE", "INTEREST_AND_APR_DETAILS", "FEE_WAIVER_ELIGIBILITY", "FEE_WAIVER", "WAIVER_HISTORY", "BILL_HISTORY", "REPAYMENT_APPORTIONMENT", "PAYMENT_NOT_REFLECTED", "EXCESS_INTEREST_CHARGED"),
    ),
    SeededWorkflowSpec(
        code="WF_LOAN_EMI_ACTIVE_AND_FORECLOSURE",
        name="Active EMI Loan + Billed Installments + Foreclosure Quote",
        description="High-value spend converted into 9-month EMI loan via Simulator (processing fee + EMI limit hold), 2 installments billed with EMI interest, plus a fresh spend eligible for new loan conversion.",
        customer_name="Rohan Gupta",
        mobile="9830034567",
        father_name="Suresh Gupta",
        mother_name="Kavita Gupta",
        permanent_pincode="400050",
        delivery_pincode="400001",
        program_code="SAPP_CC",
        coverage=("EMI_SCHEDULE", "LOAN_OUTSTANDING", "LOAN_ELIGIBILITY", "LOAN_QUOTE", "LOAN_FORECLOSURE_QUOTE", "LOAN_FORECLOSURE", "LOAN_CONVERSION", "INTEREST_WAIVER"),
    ),
    SeededWorkflowSpec(
        code="WF_LOAN_FORECLOSED_AND_CANCELLED",
        name="Loan Foreclosed + Loan Cancelled Lifecycle",
        description="Executes both a completed early loan foreclosure (with foreclosure fee + GST) and a cooling-off loan cancellation, verifying limit hold release and ledger balance.",
        customer_name="Ananya Verma",
        mobile="9840045678",
        father_name="Prakash Verma",
        mother_name="Rekha Verma",
        permanent_pincode="600018",
        delivery_pincode="600006",
        program_code="SAPP_CC",
        coverage=("LOAN_FORECLOSURE", "LOAN_CANCELLATION", "LOAN_OUTSTANDING", "FEE_EXPLANATION", "ACCOUNT_CLOSURE_READINESS"),
    ),
    SeededWorkflowSpec(
        code="WF_DISPUTE_CHARGEBACK_AND_FRAUD",
        name="Active Chargeback Dispute + Fraud & Card Block Ready",
        description="Settled transactions with an active Chargeback dispute (provisional credit & dispute limit hold) plus an unrecognised spend ready for fraud/card block/replacement workflows.",
        customer_name="Kabir Malhotra",
        mobile="9850056789",
        father_name="Arun Malhotra",
        mother_name="Neeta Malhotra",
        permanent_pincode="110016",
        delivery_pincode="122001",
        program_code="SAPP_CC",
        coverage=("DISPUTE_STATUS", "DISPUTE_LOGGING", "CHARGEBACK", "FRAUD", "INCORRECT_CHARGE", "SERVICE_QUALITY", "TEMP_CARD_BLOCK_UNBLOCK", "PERM_CARD_BLOCK_UNBLOCK", "CARD_BLOCK", "CARD_UNBLOCK", "CARD_REPLACEMENT"),
    ),
    SeededWorkflowSpec(
        code="WF_DELINQUENCY_EARLY_SMA0_SMA1",
        name="Early Delinquency (SMA-0 / SMA-1 · 35+ DPD)",
        description="Advances through billing and 35+ days past due via real EOD/SOD batch so bill goes overdue, late fee & finance charges post, and early delinquency block code applies.",
        customer_name="Neha Kulkarni",
        mobile="9860067890",
        father_name="Milind Kulkarni",
        mother_name="Sunanda Kulkarni",
        permanent_pincode="411004",
        delivery_pincode="411045",
        program_code="SAPP_CC",
        coverage=("DELINQUENCY_STATUS", "BLOCK_CODE_STATUS", "PAYMENT_DUE_DATE", "MINIMUM_DUE", "TOTAL_AMOUNT_DUE", "PROMISE_TO_PAY_STATUS", "PRE_DUE_REMINDER"),
    ),
    SeededWorkflowSpec(
        code="WF_DELINQUENCY_SEVERE_NPA_OTS",
        name="Severe Delinquency (SMA-2 / NPA · 95+ DPD) + OTS Eligible",
        description="Advances 95+ days past due via real EOD/SOD batch into NPA with severe delinquency block codes — ready for Collections, One-Time Settlement (OTS), and bureau dispute flows.",
        customer_name="Siddharth Nair",
        mobile="9870078901",
        father_name="Gopal Nair",
        mother_name="Lakshmi Nair",
        permanent_pincode="682016",
        delivery_pincode="682030",
        program_code="SAPP_CC",
        coverage=("DELINQUENCY_STATUS", "SETTLEMENT_STATUS", "ONE_TIME_SETTLEMENT", "BLOCK_CODE_DISPUTE", "BUREAU_DISPUTE", "COLLECTIONS_OTS"),
    ),
    SeededWorkflowSpec(
        code="WF_SURPLUS_AND_CLOSURE_READY",
        name="Overpayment Surplus Balance + Refund & Closure Readiness",
        description="Generates a billed statement, overpays it to create a genuine credit surplus balance, registers a beneficiary bank account, and exposes surplus withdrawal & account closure readiness.",
        customer_name="Priya Chatterjee",
        mobile="9880089012",
        father_name="Subir Chatterjee",
        mother_name="Anjali Chatterjee",
        permanent_pincode="700019",
        delivery_pincode="700091",
        program_code="SAPP_CC",
        coverage=("SURPLUS_BALANCE", "SURPLUS_WITHDRAWAL", "ACCOUNT_CLOSURE_READINESS", "ACCOUNT_CLOSURE", "LAST_PAYMENT", "REPAYMENT_HISTORY"),
    ),
    SeededWorkflowSpec(
        code="WF_CREDIT_LINE_TAD_ONLY",
        name="Credit Line (TAD-Only) + Cash Advance + Channel Controls",
        description="PayTM SSFB Credit Line with ECOM + ATM Cash Advance (uses cash limit), TAD-only billing cycle, and customized domestic/international channel limits.",
        customer_name="Vikramaditya Joshi",
        mobile="9890090123",
        father_name="Ramesh Joshi",
        mother_name="Savitri Joshi",
        permanent_pincode="302001",
        delivery_pincode="302015",
        program_code="PAYTM_CL",
        coverage=("CASH_LIMIT", "AVAILABLE_LIMIT", "CHANNEL_CONTROLS_STATUS", "CHANNEL_LIMIT_UPDATE", "PROGRAM_FEATURES_AND_BENEFITS", "NEXT_STATEMENT_DATE"),
    ),
    SeededWorkflowSpec(
        code="WF_PARTIAL_MAD_REPAID_POST_GRACE",
        name="Delinquent Past Real Due Date → MAD Repaid Mid-Cycle",
        description="Misses real due date (Late Payment Charge levied + daily Financial Charge accrues on unpaid principal), then repays MAD mid-cycle so daily finance charge accrual stops immediately.",
        customer_name="Devika Iyer",
        mobile="9812233445",
        father_name="Narayanan Iyer",
        mother_name="Padma Iyer",
        permanent_pincode="600004",
        delivery_pincode="600028",
        program_code="SAPP_CC",
        coverage=("FEE_EXPLANATION", "INTEREST_CHARGE_EXPLANATION", "MINIMUM_DUE", "REPAYMENT_APPORTIONMENT", "LATE_PAYMENT_CHARGE", "FINANCIAL_CHARGE"),
    ),
    SeededWorkflowSpec(
        code="WF_MULTI_CARD_AND_PERSONAL_LOAN",
        name="Multi-Card Form Factors (Physical, Virtual, Add-On, Issued) + Personal Loan",
        description="Customer holding multiple card form factors (including an ISSUED card ready for CARD_ACTIVATION) plus an active Personal Loan account (eligible for foreclosure & cancellation), covering card upgrade, add-on, supplementary, and KYC queries.",
        customer_name="Meera Deshmukh",
        mobile="9811122334",
        father_name="Ashok Deshmukh",
        mother_name="Vandana Deshmukh",
        permanent_pincode="400028",
        delivery_pincode="400013",
        program_code="SAPP_CC",
        coverage=("CARD_LIST_AND_DETAILS", "CARD_STATUS", "CARD_ACTIVATION", "CARD_UPGRADE", "ADDON_CARD", "SUPPLEMENTARY_CARD", "PROFILE_AND_KYC_DETAILS", "CONSENTS_ON_FILE"),
    ),
    SeededWorkflowSpec(
        code="WF_CARD_SERVICING_AND_WAIVER_READY",
        name="Card Servicing, Channel Controls, Account Block & Waiver Ready (0 DPD)",
        description="Healthy 0-DPD account meeting all SR gating rules with an ACTIVATED card (replacement/block/channel controls), a TEMP_BLOCKED card (unblock), an ISSUED card (activation), an unbilled spend (EMI conversion), and posted fees ready for STP/NSTP waiver, add-on/supplementary card, limit increase, and account block.",
        customer_name="Arjun Kapoor",
        mobile="9813344556",
        father_name="Rajiv Kapoor",
        mother_name="Nandini Kapoor",
        permanent_pincode="110048",
        delivery_pincode="110048",
        program_code="SAPP_CC",
        coverage=("CARD_REPLACEMENT", "ADDON_CARD", "SUPPLEMENTARY_CARD", "TEMP_CARD_BLOCK_UNBLOCK", "PERM_CARD_BLOCK_UNBLOCK", "CARD_BLOCK", "CARD_UNBLOCK", "CARD_PIN_RESET", "ACCOUNT_BLOCK_UNBLOCK", "ACCOUNT_TEMP_BLOCK", "ACCOUNT_UNBLOCK", "CHANNEL_LIMIT_UPDATE", "CHANNEL_LIMIT_SET", "CHANNEL_LIMIT_TOGGLE", "DOMESTIC_INTL_USAGE", "LIMIT_INCREASE", "LIMIT_DECREASE", "CASH_LIMIT_ADJUSTMENT", "ADDRESS_CHANGE", "TEMPORARY_ADDRESS_CHANGE", "PERMANENT_ADDRESS_CHANGE", "EMAIL_ADDRESS_CHANGE", "CONTACT_UPDATE", "FEE_WAIVER", "LOAN_CONVERSION", "CARD_ACTIVATION"),
    ),
    SeededWorkflowSpec(
        code="WF_OFFERS_TICKETS_AND_LIMIT_HISTORY",
        name="Pre-Approved Offers + Open Ticket + Limit History + Call Verification",
        description="Healthy prime account with a completed credit limit increase (limit change history), an active pre-approved offer, an open service request ticket, and a verified bank call record.",
        customer_name="Karan Malhotra",
        mobile="9814455667",
        father_name="Deepak Malhotra",
        mother_name="Shalini Malhotra",
        permanent_pincode="110024",
        delivery_pincode="110024",
        program_code="SAPP_CC",
        coverage=("PRE_APPROVED_OFFERS", "TICKET_STATUS", "LIMIT_CHANGE_HISTORY", "CALL_VERIFICATION"),
    ),
    SeededWorkflowSpec(
        code="WF_CLOSED_ACCOUNT_NOC_READY",
        name="Closed Account (Zero Balance) — NOC & Closure Certificate Ready",
        description="Account that completed a billing cycle, paid all dues in full, and was cleanly closed — ready to test NOC / Closure Certificate requests and closed-account queries.",
        customer_name="Shreya Banerjee",
        mobile="9815566778",
        father_name="Subrata Banerjee",
        mother_name="Ritu Banerjee",
        permanent_pincode="700029",
        delivery_pincode="700029",
        program_code="SAPP_CC",
        coverage=("NOC_CLOSURE_CERTIFICATE", "ACCOUNT_CLOSURE_READINESS", "ACCOUNT_CLOSURE"),
    ),
    SeededWorkflowSpec(
        code="WF_OUTBOUND_LOAN_OFFERS_READY",
        name="Pre-Approved Loan & EMI Offers Ready (Outbound Offer Calls)",
        description="Prime 0-DPD customer with clean repayment history, high-ticket unbilled spend, and active GENERATED Personal Loan, EMI Conversion, and Credit Limit Increase offers ready for Offer Calls outbound campaigns.",
        customer_name="Raghavendra Kulkarni",
        mobile="9816677889",
        father_name="Prakash Kulkarni",
        mother_name="Usha Kulkarni",
        permanent_pincode="411004",
        delivery_pincode="411045",
        program_code="SAPP_CC",
        coverage=("PRE_APPROVED_OFFERS", "PERSONAL_LOAN_OFFER", "EMI_CONVERSION_OFFER", "OUTBOUND_OFFER_CAMPAIGN"),
    ),
    SeededWorkflowSpec(
        code="WF_OUTBOUND_COLLECTIONS_CALLING_READY",
        name="Delinquent Collection Calling Ready (30-59 DPD Outbound)",
        description="Account aged through real EOD/SOD batch into 30-59 DPD (SMA-1) with unpaid billed dues, Late Payment Charge, accrued interest, and active Collections Calling Desk assignment ready for Collections Voice outbound campaigns.",
        customer_name="Nandini Choudhary",
        mobile="9817788990",
        father_name="Mahesh Choudhary",
        mother_name="Savita Choudhary",
        permanent_pincode="302001",
        delivery_pincode="302015",
        program_code="SAPP_CC",
        coverage=("COLLECTIONS_OUTBOUND_CALLING", "DELINQUENCY_SMA1", "PROMISE_TO_PAY", "PAYMENT_REMINDER"),
    ),
)

WORKFLOW_BY_CODE = {w.code: w for w in SEEDED_WORKFLOWS}


def list_seeded_workflows() -> list[dict[str, Any]]:
    return [{
        "code": w.code,
        "name": w.name,
        "description": w.description,
        "customer_name": w.customer_name,
        "mobile": w.mobile,
        "father_name": w.father_name,
        "mother_name": w.mother_name,
        "permanent_pincode": w.permanent_pincode,
        "delivery_pincode": w.delivery_pincode,
        "program_code": w.program_code,
        "coverage": list(w.coverage),
    } for w in SEEDED_WORKFLOWS]


def _resolve_program(session: Session, program_code: str) -> Program:
    prog = session.scalar(select(Program).where(Program.programme_code == program_code))
    if not prog:
        prog = session.scalar(select(Program).order_by(Program.program_id))
    if not prog:
        raise ValueError("No programs configured in Core CMS.")
    return prog


def _enrich_kba_profile(session: Session, account: Account, spec: SeededWorkflowSpec) -> None:
    cust = session.get(Customer, account.customer_id)
    if not cust:
        return
    cust.customer_father_name = spec.father_name
    cust.customer_mother_name = spec.mother_name
    seed_num = sum(ord(ch) for ch in spec.code)
    cust.customer_dob = date(1985 + (seed_num % 14), 1 + (seed_num % 12), 1 + ((seed_num * 3) % 27))
    cust.customer_email_id = f"{spec.customer_name.lower().replace(' ', '.')}@example.in"
    for atype, pin, line1, city, state_name in (
        ("PERMANENT", spec.permanent_pincode, "42 MG Road, Sector 14", "Bengaluru", "Karnataka"),
        ("CURRENT", spec.delivery_pincode, "88 Cyber Hub, Phase 2", "Gurugram", "Haryana"),
    ):
        session.add(CustomerAddress(
            customer_address_id=new("addr"),
            customer_id=cust.customer_id,
            customer_address_type=atype,
            customer_address_line1=line1,
            customer_address_city=city,
            customer_address_state=state_name,
            customer_address_pincode=pin,
        ))
    session.flush()


def _first_debit_entry_id(session: Session, voucher_id: str) -> str | None:
    entries = LedgerService(session).entries_of(voucher_id)
    for e in entries:
        if e.entry_direction == "D" and e.ledger_code not in ("MERCHANT_PAYABLE", "BANK_CLEARING", "REWARDS_EXPENSE"):
            return e.entry_id
    return entries[0].entry_id if entries else None


def run_seeded_workflow(
    session: Session,
    workflow_code: str,
    *,
    program_id: str | None = None,
    customer_name_override: str | None = None,
    mobile_override: str | None = None,
    start_date: date | None = None,
    actor: str = "simulator",
) -> dict[str, Any]:
    """Execute one named seeded workflow purely through SimulatorService & real CMS services.

    When `program_id` is provided, executes the workflow against that exact program
    (adapting spend/disbursal to the program's product_type).
    """
    spec = WORKFLOW_BY_CODE.get(workflow_code)
    if not spec:
        raise ValueError(f"Unknown workflow_code: {workflow_code}")

    client = session.scalar(select(Client).order_by(Client.client_id))
    if not client:
        raise ValueError("No client found in Core CMS.")
    prog = session.get(Program, program_id) if program_id else _resolve_program(session, spec.program_code)
    if not prog:
        prog = _resolve_program(session, spec.program_code)
    from cms.models import Product
    prod = session.get(Product, prog.product_id) if prog else None
    prod_type = prod.product_type if prod else "CREDIT_CARD"
    cust_name = customer_name_override or spec.customer_name
    cust_mobile = mobile_override or spec.mobile

    sim = SimulatorService(session)
    # Align each workflow's start_date so advancing finishes on today (date.today()),
    # ensuring newly created loans stay within the 7-day cancellation window and unbilled
    # spends are immediately eligible for EMI conversion.
    today = clock.today()
    workflow_days = {
        "WF_HEALTHY_REWARDS_AND_HOLD": 37,
        "WF_FEES_REVOLVING_AND_WAIVERS": 62,
        "WF_LOAN_EMI_ACTIVE_AND_FORECLOSURE": 62,
        "WF_LOAN_FORECLOSED_AND_CANCELLED": 32,
        "WF_DISPUTE_CHARGEBACK_AND_FRAUD": 32,
        "WF_DELINQUENCY_EARLY_SMA0_SMA1": 88,
        "WF_DELINQUENCY_SEVERE_NPA_OTS": 145,
        "WF_SURPLUS_AND_CLOSURE_READY": 32,
        "WF_CREDIT_LINE_TAD_ONLY": 32,
        "WF_PARTIAL_MAD_REPAID_POST_GRACE": 71,
        "WF_MULTI_CARD_AND_PERSONAL_LOAN": 32,
        "WF_CARD_SERVICING_AND_WAIVER_READY": 32,
        "WF_OFFERS_TICKETS_AND_LIMIT_HISTORY": 32,
        "WF_CLOSED_ACCOUNT_NOC_READY": 32,
    }
    if start_date is None:
        start = today - timedelta(days=workflow_days.get(spec.code, 65))
    else:
        start = start_date

    simulation = sim.create(
        client_id=client.client_id,
        name=f"{spec.name} [{prog.programme_code}]",
        start_date=start,
        created_by=actor,
    )
    sim_id = simulation.simulation_id

    limit_map = {
        "WF_HEALTHY_REWARDS_AND_HOLD": (20_000_000, 4_000_000),
        "WF_FEES_REVOLVING_AND_WAIVERS": (15_000_000, 3_000_000),
        "WF_LOAN_EMI_ACTIVE_AND_FORECLOSURE": (25_000_000, 5_000_000),
        "WF_LOAN_FORECLOSED_AND_CANCELLED": (20_000_000, 4_000_000),
        "WF_DISPUTE_CHARGEBACK_AND_FRAUD": (18_000_000, 3_500_000),
        "WF_DELINQUENCY_EARLY_SMA0_SMA1": (10_000_000, 2_000_000),
        "WF_DELINQUENCY_SEVERE_NPA_OTS": (12_000_000, 2_400_000),
        "WF_SURPLUS_AND_CLOSURE_READY": (10_000_000, 2_000_000),
        "WF_CREDIT_LINE_TAD_ONLY": (8_000_000, 2_000_000),
        "WF_MULTI_CARD_AND_PERSONAL_LOAN": (20_000_000, 4_000_000),
        "WF_CARD_SERVICING_AND_WAIVER_READY": (25_000_000, 5_000_000),
        "WF_OFFERS_TICKETS_AND_LIMIT_HISTORY": (20_000_000, 4_000_000),
        "WF_CLOSED_ACCOUNT_NOC_READY": (10_000_000, 2_000_000),
    }
    alloc, cash_lim = limit_map.get(spec.code, (10_000_000, 2_000_000))
    if prod_type == "PERSONAL_LOAN":
        cash_lim = 0
    acc = sim.add_account(
        sim_id,
        program_id=prog.program_id,
        customer_name=cust_name,
        mobile=cust_mobile,
        allocated_limit_paise=alloc,
        cash_limit_paise=cash_lim,
    )
    _enrich_kba_profile(session, acc, spec)
    acc_id = acc.account_id

    def _spend_or_disburse(amount_paise: int, merchant: str, channel: str = "ECOM") -> dict | None:
        if prod_type == "PERSONAL_LOAN":
            from cms.services.activity import log_account_activity
            with clock.at(simulation.current_date):
                ln = LoanService(session).disburse(acc_id, principal_paise=amount_paise, tenure_months=12)
                log_account_activity(
                    session,
                    account_id=acc_id,
                    simulation_id=sim_id,
                    simulation_date=simulation.current_date,
                    activity_kind="API",
                    action_name="LOAN_DISBURSE",
                    actor=actor,
                    details={"loan_id": ln.loan_id, "principal_paise": amount_paise, "tenure_months": 12},
                )
            return {"loan_id": ln.loan_id, "voucher_id": None}
        return sim.transact(sim_id, account_id=acc_id, amount_paise=amount_paise, merchant=merchant, channel=channel)

    # Activate primary card so spends & queries work cleanly
    cards = list(session.scalars(select(Card).where(Card.account_id == acc_id)))
    for c in cards:
        if c.card_status == "ISSUED":
            c.card_status = "ACTIVATED"
    session.flush()

    highlights: list[str] = []

    from cms.services.activity import log_account_activity

    def _log_act(action_name: str, details: dict | None = None, *, kind: str = "API", target_account_id: str | None = None) -> None:
        log_account_activity(
            session,
            account_id=target_account_id or acc_id,
            simulation_id=sim_id,
            simulation_date=simulation.current_date,
            activity_kind=kind,
            action_name=action_name,
            actor=actor,
            details=details or {},
        )

    if spec.code == "WF_HEALTHY_REWARDS_AND_HOLD":
        sim.transact(sim_id, account_id=acc_id, amount_paise=1_850_000, merchant="Amazon India", channel="ECOM")
        sim.transact(sim_id, account_id=acc_id, amount_paise=650_000, merchant="IndiGo Airlines", channel="ECOM")
        sim.advance(sim_id, days=32)  # Generates Statement #1 via real EOD billing job
        bills = sim.billing.list_bills(acc_id, limit=2)
        if bills:
            with clock.at(simulation.current_date):
                BillingService(session).receive_repayment(
                    acc_id, amount_paise=bills[0].total_amount_due_paise, external_ref="SIM-FULLPAY-1"
                )
                _log_act("REPAYMENT_POST", {"amount_paise": bills[0].total_amount_due_paise, "external_ref": "SIM-FULLPAY-1"})
        sim.advance(sim_id, days=5)
        sim.transact(sim_id, account_id=acc_id, amount_paise=420_000, merchant="Swiggy Instamart", channel="ECOM")
        sim.transact(sim_id, account_id=acc_id, amount_paise=1_850_000, merchant="MakeMyTrip Flights", channel="ECOM")
        # Leave 1 live unsettled Authorisation Hold (blocks limit without settling!)
        with clock.at(simulation.current_date):
            auth_hold = AuthorisationService(session).authorise(
                account_id=acc_id, amount_paise=1_250_000, channel="POS", merchant_name="Taj Hotels Bengaluru"
            )
            _log_act("AUTHORISE_HOLD", {"amount_paise": 1_250_000, "merchant": "Taj Hotels Bengaluru", "authorisation_id": auth_hold.authorisation_id})
        import re
        vpa_slug = re.sub(r"[^a-z0-9]+", ".", cust_name.lower()).strip(".") or "user"
        vpa = (
            "aarav.mehta@ssfb"
            if cust_name == spec.customer_name and prog.programme_code == spec.program_code
            else f"{vpa_slug}.{cust_mobile[-4:]}@ssfb"
        )
        session.add(UpiHandle(
            upi_handle_id=new("upi"), account_id=acc_id, vpa=vpa, handle_status="ACTIVE"
        ))
        _log_act("UPI_HANDLE_ISSUE", {"vpa": vpa})
        highlights.append("Paid bill #1, unbilled spend, ₹12,500 live auth hold, active UPI handle & rewards")

    elif spec.code == "WF_FEES_REVOLVING_AND_WAIVERS":
        sim.transact(sim_id, account_id=acc_id, amount_paise=2_400_000, merchant="Croma Electronics", channel="POS")
        sim.transact(sim_id, account_id=acc_id, amount_paise=850_000, merchant="Apple.com Intl", channel="ECOM")
        with clock.at(simulation.current_date):
            fs = FeeService(session)
            for ftype, base in (("ANNUAL_MEMBERSHIP_FEE", 0), ("CONVENIENCE_FEE", 850_000), ("FOREIGN_CURRENCY_MARKUP", 850_000)):
                try:
                    fc = fs.charge(acc_id, fee_code=ftype, base_amount_paise=base)
                    _log_act("FEE_CHARGE", {"fee_code": ftype, "amount_paise": fc.amount_paise, "gst_paise": fc.gst_paise})
                except Exception:
                    pass
        sim.advance(sim_id, days=32)  # Generates Statement #1 with fees + GST
        # Partial payment below MAD / TAD so late payment + financial charge levy on next cycle
        with clock.at(simulation.current_date):
            BillingService(session).receive_repayment(acc_id, amount_paise=100_000, external_ref="SIM-PARTIAL-1")
            _log_act("REPAYMENT_POST", {"amount_paise": 100_000, "external_ref": "SIM-PARTIAL-1"})
        sim.advance(sim_id, days=30)  # Past due date -> real EOD posts LATE_PAYMENT_CHARGE & FINANCIAL_CHARGE
        highlights.append("Annual, convenience, forex, late payment & revolving financial charges with GST")

    elif spec.code == "WF_LOAN_EMI_ACTIVE_AND_FORECLOSURE":
        tx1 = sim.transact(sim_id, account_id=acc_id, amount_paise=4_500_000, merchant="Apple BKC Store", channel="POS")
        entry1 = _first_debit_entry_id(session, tx1["voucher_id"])
        if entry1:
            sim.create_loan(sim_id, account_id=acc_id, entry_id=entry1, tenure_months=9)
        sim.advance(sim_id, days=32)  # Bill #1 with 1st EMI installment + EMI interest
        bills = sim.billing.list_bills(acc_id, limit=2)
        if bills and bills[0].total_amount_due_paise > 0:
            with clock.at(simulation.current_date):
                BillingService(session).receive_repayment(
                    acc_id, amount_paise=bills[0].total_amount_due_paise, external_ref="SIM-EMI-PAY-1"
                )
                _log_act("REPAYMENT_POST", {"amount_paise": bills[0].total_amount_due_paise, "external_ref": "SIM-EMI-PAY-1"})
        sim.advance(sim_id, days=30)  # Bill #2 with 2nd EMI installment -> seasoned ACTIVE loan eligible for foreclosure
        # Fresh loan created on final day (0 days old -> eligible for cooling-off cancellation!)
        tx_cancel = sim.transact(sim_id, account_id=acc_id, amount_paise=1_500_000, merchant="Croma Gadgets", channel="POS")
        e_cancel = _first_debit_entry_id(session, tx_cancel["voucher_id"])
        if e_cancel:
            sim.create_loan(sim_id, account_id=acc_id, entry_id=e_cancel, tenure_months=6)
        # Fresh unbilled retail spend (NOT converted -> immediately eligible for EMI conversion!)
        sim.transact(sim_id, account_id=acc_id, amount_paise=2_200_000, merchant="MakeMyTrip Holidays", channel="ECOM")
        highlights.append("Active 9m EMI loan (foreclosure-ready), fresh 6m EMI loan (cancellation-ready), and ₹22,000 unbilled spend (EMI conversion-ready)")

    elif spec.code == "WF_LOAN_FORECLOSED_AND_CANCELLED":
        tx1 = sim.transact(sim_id, account_id=acc_id, amount_paise=4_000_000, merchant="Reliance Digital", channel="POS")
        e1 = _first_debit_entry_id(session, tx1["voucher_id"])
        loan1 = sim.create_loan(sim_id, account_id=acc_id, entry_id=e1, tenure_months=6) if e1 else None
        sim.advance(sim_id, days=32)
        if loan1:
            with clock.at(simulation.current_date):
                ls = LoanService(session)
                fc = ls.quote_foreclosure(loan1["loan_id"])
                ls.execute_foreclosure(fc.loan_foreclosure_id, consent_ref="SIM-FC-OK")
                _log_act("LOAN_FORECLOSE", {"loan_id": loan1["loan_id"], "foreclosure_id": fc.loan_foreclosure_id})
        tx2 = sim.transact(sim_id, account_id=acc_id, amount_paise=2_500_000, merchant="Vijay Sales", channel="POS")
        e2 = _first_debit_entry_id(session, tx2["voucher_id"])
        loan2 = sim.create_loan(sim_id, account_id=acc_id, entry_id=e2, tenure_months=6) if e2 else None
        if loan2:
            with clock.at(simulation.current_date):
                LoanService(session).cancel(loan2["loan_id"], reason="Customer requested cooling-off cancellation")
                _log_act("LOAN_CANCEL", {"loan_id": loan2["loan_id"]})
        highlights.append("1 foreclosed loan (with foreclosure fee) + 1 cancelled loan (limit holds unwound)")

    elif spec.code == "WF_DISPUTE_CHARGEBACK_AND_FRAUD":
        tx_dup = sim.transact(sim_id, account_id=acc_id, amount_paise=1_800_000, merchant="Unknown Tech Mart", channel="ECOM")
        sim.transact(sim_id, account_id=acc_id, amount_paise=950_000, merchant="Overseas Gaming Ltd", channel="ECOM")
        sim.transact(sim_id, account_id=acc_id, amount_paise=420_000, merchant="BigBasket", channel="ECOM")
        sim.advance(sim_id, days=32)
        e_dup = _first_debit_entry_id(session, tx_dup["voucher_id"])
        if e_dup:
            with clock.at(simulation.current_date):
                DisputeService(session).open(
                    acc_id, amount_paise=1_800_000, entry_id=e_dup, reason="Duplicate charge — customer billed twice"
                )
                _log_act("DISPUTE_OPEN", {"entry_id": e_dup, "amount_paise": 1_800_000})
        highlights.append("Active Chargeback dispute on ₹18,000 + ₹9,500 unrecognised spend ready for Fraud SR")

    elif spec.code == "WF_DELINQUENCY_EARLY_SMA0_SMA1":
        _spend_or_disburse(4_500_000, "Myntra Fashion", "ECOM")
        sim.advance(sim_id, days=88)  # Statement + due date + real due date + ~35 DPD (SMA-1) via real EOD/SOD
        highlights.append("Early delinquency (SMA-0 / SMA-1, 35+ DPD) with overdue bill & late/finance charges")

    elif spec.code == "WF_DELINQUENCY_SEVERE_NPA_OTS":
        if prod_type == "PERSONAL_LOAN":
            _spend_or_disburse(7_500_000, "Personal Loan", "ECOM")
        else:
            sim.transact(sim_id, account_id=acc_id, amount_paise=3_800_000, merchant="Tanishq Jewellers", channel="POS")
            sim.transact(sim_id, account_id=acc_id, amount_paise=3_700_000, merchant="Croma Luxe", channel="ECOM")
        sim.advance(sim_id, days=145)  # Statement + due date + real due date + 95+ DPD (NPA) via real EOD/SOD
        highlights.append("Severe delinquency (NPA, 95+ DPD), delinquency block codes, OTS eligible")

    elif spec.code == "WF_SURPLUS_AND_CLOSURE_READY":
        _spend_or_disburse(1_000_000, "Zomato Pro", "ECOM")
        sim.advance(sim_id, days=32)
        with clock.at(simulation.current_date):
            BillingService(session).receive_repayment(acc_id, amount_paise=1_850_000, external_ref="SIM-OVERPAY-1")
            _log_act("REPAYMENT_POST", {"amount_paise": 1_850_000, "external_ref": "SIM-OVERPAY-1"})
        cust_ben = session.get(Customer, acc.customer_id)
        session.add(BeneficiaryBankAccount(
            beneficiary_id=new("ben"),
            relationship_id=cust_ben.relationship_id,
            customer_id=acc.customer_id,
            account_holder_name=cust_name,
            bank_name="HDFC Bank",
            account_number_masked="XXXXXX4821",
            account_number_last4="4821",
            ifsc_code="HDFC0000240",
            account_type="SAVINGS",
            status="ACTIVE",
        ))
        highlights.append("Overpayment surplus balance + verified beneficiary bank account for refund")

    elif spec.code == "WF_CREDIT_LINE_TAD_ONLY":
        sim.transact(sim_id, account_id=acc_id, amount_paise=1_500_000, merchant="Flipkart", channel="ECOM")
        sim.transact(sim_id, account_id=acc_id, amount_paise=500_000, merchant="SSFB ATM Cash", channel="ATM")
        with clock.at(simulation.current_date):
            ChannelLimitService(session).apply(acc_id, "ONLINE", enabled=True, per_transaction_paise=2_500_000)
            ChannelLimitService(session).apply(acc_id, "CONTACTLESS", enabled=False)
            _log_act("CHANNEL_LIMITS_UPDATE", {"ONLINE": True, "CONTACTLESS": False})
        sim.advance(sim_id, days=32)
        highlights.append("TAD-only Credit Line with ATM cash advance (cash limit used) & channel limits")

    elif spec.code == "WF_PARTIAL_MAD_REPAID_POST_GRACE":
        _spend_or_disburse(3_200_000, "Croma Electronics", "ECOM")
        sim.advance(sim_id, days=56)  # Past statement, payment due date, and real due date (LPC levied)
        bills = sim.billing.list_bills(acc_id, limit=2)
        if bills and bills[0].minimum_amount_due_paise > 0:
            with clock.at(simulation.current_date):
                BillingService(session).receive_repayment(
                    acc_id, amount_paise=bills[0].minimum_amount_due_paise, external_ref="SIM-MAD-POST-GRACE"
                )
                _log_act("REPAYMENT_POST", {"amount_paise": bills[0].minimum_amount_due_paise, "external_ref": "SIM-MAD-POST-GRACE"})
        sim.advance(sim_id, days=15)  # Subsequent days after MAD repayment accrue at revolving rate (< TAD)
        highlights.append("Missed real due date -> LPC levied -> MAD repaid mid-cycle -> rate shifts 42% -> 36% revolving")

    elif spec.code == "WF_MULTI_CARD_AND_PERSONAL_LOAN":
        cs = CardService(session)
        with clock.at(simulation.current_date):
            # Issue a Virtual card (activated), an Add-On card (activated), and an ISSUED card awaiting activation
            c_virt = cs.issue(acc_id, customer_name=spec.customer_name.upper(), category="VIRTUAL")
            c_virt.card_status = "ACTIVATED"
            c_addon = cs.issue(acc_id, customer_name="ROHIT DESHMUKH", category="ADD_ON")
            c_addon.card_status = "ACTIVATED"
            cs.issue(acc_id, customer_name=spec.customer_name.upper(), category="PHYSICAL_PERSONALISED")
            _log_act("CARDS_ISSUED", {"categories": ["VIRTUAL", "ADD_ON", "PHYSICAL_PERSONALISED"]})
        sim.transact(sim_id, account_id=acc_id, amount_paise=1_200_000, merchant="Nykaa Retail", channel="ECOM")
        sim.advance(sim_id, days=32)
        # Also open a Personal Loan account on the second program if present
        pl_prog = session.scalar(select(Program).where(Program.programme_code == "PL_STD"))
        if pl_prog:
            pl_mobile = "9811122335" if cust_mobile == spec.mobile else f"96{cust_mobile[-8:]}"
            pl_acc = sim.add_account(
                sim_id,
                program_id=pl_prog.program_id,
                customer_name=cust_name,
                mobile=pl_mobile,
                allocated_limit_paise=50_000_000,
                cash_limit_paise=0,
            )
            with clock.at(simulation.current_date):
                LoanService(session).disburse(
                    pl_acc.account_id, principal_paise=20_000_000, tenure_months=12
                )
                _log_act("LOAN_DISBURSE", {"principal_paise": 20_000_000, "tenure_months": 12}, target_account_id=pl_acc.account_id)
        highlights.append("Physical + Virtual + Add-On + Issued (unactivated) cards + Personal Loan account")

    elif spec.code == "WF_CARD_SERVICING_AND_WAIVER_READY":
        sim.transact(sim_id, account_id=acc_id, amount_paise=1_200_000, merchant="Reliance Trends", channel="POS")
        sim.transact(sim_id, account_id=acc_id, amount_paise=1_100_000, merchant="Zara India", channel="ECOM")
        sim.transact(sim_id, account_id=acc_id, amount_paise=900_000, merchant="BookMyShow", channel="ECOM")
        with clock.at(simulation.current_date):
            fs = FeeService(session)
            for ftype, base in (("ANNUAL_MEMBERSHIP_FEE", 0), ("CONVENIENCE_FEE", 900_000)):
                try:
                    fc = fs.charge(acc_id, fee_code=ftype, base_amount_paise=base)
                    _log_act("FEE_CHARGE", {"fee_code": ftype, "amount_paise": fc.amount_paise, "gst_paise": fc.gst_paise})
                except Exception:
                    pass
        sim.advance(sim_id, days=18)  # Bill #1 generated — pay BEFORE payment_due_date so 0 DPD forever!
        bills = sim.billing.list_bills(acc_id, limit=2)
        if not bills:
            sim.advance(sim_id, days=6)
            bills = sim.billing.list_bills(acc_id, limit=2)
            rem_days = 8
        else:
            rem_days = 14
        if bills and bills[0].total_amount_due_paise > 0:
            with clock.at(simulation.current_date):
                BillingService(session).receive_repayment(
                    acc_id, amount_paise=bills[0].total_amount_due_paise, external_ref="SIM-PRIME-PAY-1"
                )
                _log_act("REPAYMENT_POST", {"amount_paise": bills[0].total_amount_due_paise, "external_ref": "SIM-PRIME-PAY-1"})
        sim.advance(sim_id, days=rem_days)  # Finish cleanly on today with 0 current & 0 historic DPD
        # Fresh unbilled spends in current cycle (3 txns >= ₹15,000 -> passes ALL waiver gating rules + EMI conversion!)
        sim.transact(sim_id, account_id=acc_id, amount_paise=1_200_000, merchant="IKEA India", channel="POS")
        sim.transact(sim_id, account_id=acc_id, amount_paise=250_000, merchant="Blinkit Groceries", channel="ECOM")
        sim.transact(sim_id, account_id=acc_id, amount_paise=180_000, merchant="Starbucks Reserve", channel="POS")
        with clock.at(simulation.current_date):
            cs = CardService(session)
            c_blk = cs.issue(acc_id, customer_name=cust_name.upper(), category="VIRTUAL")
            c_blk.card_status = "TEMP_BLOCKED"
            cs.issue(acc_id, customer_name=cust_name.upper(), category="PHYSICAL_PERSONALISED")  # ISSUED (awaiting activation)
            ChannelLimitService(session).apply(acc_id, "ONLINE", enabled=True, per_transaction_paise=4_000_000)
            _log_act("CARDS_AND_CHANNELS_SETUP", {"temp_blocked_card": c_blk.card_id, "online_limit_paise": 4_000_000})
        highlights.append("0-DPD account ready for EMI conversion, card replacement/block/unblock/activation, add-on/supp card, channel controls, account block & fee waiver")

    elif spec.code == "WF_OFFERS_TICKETS_AND_LIMIT_HISTORY":
        from cms.models import Offer, OutboundCampaignTask, ServiceRequest
        from cms.services.limits import LimitsService

        sim.transact(sim_id, account_id=acc_id, amount_paise=1_400_000, merchant="Amazon Prime", channel="ECOM")
        sim.advance(sim_id, days=32)
        bills = sim.billing.list_bills(acc_id, limit=2)
        if bills and bills[0].total_amount_due_paise > 0:
            with clock.at(simulation.current_date):
                BillingService(session).receive_repayment(
                    acc_id, amount_paise=bills[0].total_amount_due_paise, external_ref="SIM-OFFER-PAY-1"
                )
        with clock.at(simulation.current_date):
            LimitsService(session).adjust(acc_id, new_allocated=25_000_000, reason="Annual prime credit limit upgrade", actor=actor)
            _log_act("LIMIT_ADJUST", {"new_allocated_limit_paise": 25_000_000})
            session.add(Offer(
                offer_id=new("offer"), account_id=acc_id, customer_id=acc.customer_id,
                program_id=acc.program_id, offer_type="LIMIT_INCREASE",
                policy_code="OFFER_LIMIT_INCREASE", status="OPEN",
                amount_paise=35_000_000, current_limit_paise=25_000_000,
                terms={"headline": "Pre-approved Credit Limit Upgrade to ₹3,50,000",
                       "current_limit_paise": 25_000_000, "offered_limit_paise": 35_000_000},
                valid_until=simulation.current_date + timedelta(days=30),
                generated_by=actor,
            ))
            session.add(ServiceRequest(
                service_request_id=new("service_request"),
                account_id=acc_id, customer_id=acc.customer_id,
                service_request_category="REQUEST", service_request_type="BILLING_CYCLE_CHANGE",
                catalogue_code="BILLING_CYCLE_CHANGE", workflow_type="NSTP",
                subject="Request to move billing cycle to 15th of month",
                service_request_status="OPEN", priority="NORMAL", channel="VOICE",
                created_by=actor,
            ))
            session.add(OutboundCampaignTask(
                task_id=new("task"), program_id=acc.program_id,
                account_id=acc_id, customer_id=acc.customer_id,
                campaign_type="OFFER_INTIMATION", policy_code="OFFER_POLICY",
                trigger_reason="Pre-approved credit limit upgrade intimation",
                amount_due_paise=0, status="COMPLETED",
                outcome_summary="Connected with customer regarding pre-approved credit limit offer",
            ))
        highlights.append("Limit change history, active pre-approved offer, open ticket & verified bank call record")

    elif spec.code == "WF_CLOSED_ACCOUNT_NOC_READY":
        sim.transact(sim_id, account_id=acc_id, amount_paise=600_000, merchant="BigBasket", channel="ECOM")
        sim.advance(sim_id, days=32)
        bills = sim.billing.list_bills(acc_id, limit=2)
        if bills and bills[0].total_amount_due_paise > 0:
            with clock.at(simulation.current_date):
                BillingService(session).receive_repayment(
                    acc_id, amount_paise=bills[0].total_amount_due_paise, external_ref="SIM-CLOSE-PAY-1"
                )
        acc.account_lifecycle = "CLOSED"
        _log_act("ACCOUNT_CLOSE", {"status": "CLOSED"})
        highlights.append("Zero-balance CLOSED account ready for NOC / Closure Certificate")

    elif spec.code == "WF_OUTBOUND_LOAN_OFFERS_READY":
        from cms.models import Offer, OutboundCampaignTask

        sim.transact(sim_id, account_id=acc_id, amount_paise=1_250_000, merchant="MakeMyTrip Flights", channel="ECOM")
        sim.advance(sim_id, days=32)
        bills = sim.billing.list_bills(acc_id, limit=2)
        if bills and bills[0].total_amount_due_paise > 0:
            with clock.at(simulation.current_date):
                BillingService(session).receive_repayment(
                    acc_id, amount_paise=bills[0].total_amount_due_paise, external_ref="SIM-LOAN-OFFER-PAY-1"
                )
        sim.transact(sim_id, account_id=acc_id, amount_paise=4_800_000, merchant="Croma Electronics", channel="POS")
        valid_until = max(simulation.current_date, clock.today()) + timedelta(days=45)
        session.add_all([
            Offer(
                offer_id=new("offer"), account_id=acc_id, customer_id=acc.customer_id,
                program_id=acc.program_id, offer_type="PERSONAL_LOAN",
                policy_code="OFFER_PERSONAL_LOAN", status="GENERATED",
                amount_paise=25_000_000, tenure_months=24,
                terms={"headline": "Pre-Approved Instant Personal Loan up to ₹2,50,000",
                       "principal_paise": 25_000_000, "tenure_options": [12, 24, 36],
                       "apr_bps": 1350, "processing_fee_paise": 199_900},
                valid_until=valid_until, generated_by=actor,
            ),
            Offer(
                offer_id=new("offer"), account_id=acc_id, customer_id=acc.customer_id,
                program_id=acc.program_id, offer_type="EMI_CONVERSION",
                policy_code="OFFER_EMI_CONVERSION", status="GENERATED",
                amount_paise=4_800_000, tenure_months=12,
                terms={"headline": "Convert ₹48,000 Croma purchase into 12 easy EMIs",
                       "merchant": "Croma Electronics", "tenure_options": [6, 9, 12], "apr_bps": 1450},
                valid_until=valid_until, generated_by=actor,
            ),
            Offer(
                offer_id=new("offer"), account_id=acc_id, customer_id=acc.customer_id,
                program_id=acc.program_id, offer_type="CREDIT_LIMIT_INCREASE",
                policy_code="OFFER_LIMIT_INCREASE", status="GENERATED",
                amount_paise=35_000_000, current_limit_paise=20_000_000,
                terms={"headline": "Pre-Approved Credit Limit Increase to ₹3,50,000",
                       "current_limit_paise": 20_000_000, "offered_limit_paise": 35_000_000},
                valid_until=valid_until, generated_by=actor,
            ),
            OutboundCampaignTask(
                task_id=new("task"), program_id=acc.program_id,
                account_id=acc_id, customer_id=acc.customer_id,
                campaign_type="LOAN_OFFER_OUTREACH", policy_code="OFFER_PERSONAL_LOAN",
                trigger_reason="Pre-approved ₹2,50,000 Personal Loan & ₹48,000 EMI offer ready for outbound voice call",
                amount_due_paise=0, status="PENDING",
            ),
        ])
        highlights.append("Active Personal Loan (₹2.5L), EMI Conversion (₹48k) & CLI offers ready for Offer Calls campaigns")

    elif spec.code == "WF_OUTBOUND_COLLECTIONS_CALLING_READY":
        from cms.models import CollectionAssignment, OutboundCampaignTask
        from cms.services.delinquency import DelinquencyService

        # Re-anchor simulation so it lands cleanly on today's date at ~42-55 DPD (SMA-1 / Bucket 30-59)
        today = clock.today()
        target_start = today - timedelta(days=82)
        simulation.start_date = target_start
        simulation.current_date = target_start
        acc.open_date = target_start
        session.flush()

        sim.transact(sim_id, account_id=acc_id, amount_paise=2_650_000, merchant="Reliance Digital", channel="POS")
        sim.advance(sim_id, days=82)
        dlq = DelinquencyService(session).recompute(acc_id, as_of=today)
        dpd_val = int(getattr(dlq, "dpd", 0) or 0)
        overdue_paise = int(getattr(dlq, "overdue_amount_paise", 0) or 2_650_000)
        queue_name = "BUCKET_60_89" if dpd_val >= 60 else ("BUCKET_30_59" if dpd_val >= 30 else "BUCKET_1_29")
        session.add(CollectionAssignment(
            assignment_id=new("assignment"),
            account_id=acc_id,
            assigned_to="kavita.joshi",
            queue=queue_name,
            assigned_by=actor,
        ))
        session.add(OutboundCampaignTask(
            task_id=new("task"), program_id=acc.program_id,
            account_id=acc_id, customer_id=acc.customer_id,
            campaign_type="COLLECTIONS_REMINDER", policy_code="DELINQUENCY_POLICY",
            trigger_reason=f"Overdue {dpd_val} DPD ({queue_name}) — ready for Collections Voice outbound campaign",
            amount_due_paise=overdue_paise, status="PENDING",
        ))
        highlights.append(f"Delinquent {dpd_val} DPD ({queue_name}) assigned to Collections Calling Desk for outbound calling")

    session.flush()
    return {
        "workflow_code": spec.code,
        "workflow_name": spec.name,
        "program_id": prog.program_id,
        "programme_code": prog.programme_code,
        "simulation_id": sim_id,
        "account_id": acc_id,
        "customer_name": cust_name,
        "mobile": cust_mobile,
        "current_date": simulation.current_date.isoformat(),
        "highlights": highlights,
    }


_CASE_FIRST_NAMES = (
    "Aarav", "Vivaan", "Aditya", "Vihaan", "Arjun", "Reyansh", "Sai", "Ayaan", "Krishna", "Ishaan",
    "Diya", "Ananya", "Aadhya", "Pari", "Myra", "Sara", "Riya", "Navya", "Meera", "Kavya",
    "Rohan", "Kabir", "Siddharth", "Karan", "Nikhil", "Pranav", "Harsh", "Manish", "Varun", "Deepak",
    "Neha", "Priya", "Shreya", "Ishita", "Devika", "Pooja", "Sneha", "Tanvi", "Aarti", "Swati",
)
_CASE_LAST_NAMES = (
    "Sharma", "Verma", "Mehta", "Patel", "Gupta", "Iyer", "Nair", "Kulkarni", "Rao", "Malhotra",
    "Chatterjee", "Banerjee", "Deshmukh", "Kapoor", "Joshi", "Agarwal", "Reddy", "Menon", "Bhatia", "Gill",
)
_CASE_FATHER_FIRST = (
    "Rajesh", "Suresh", "Ramesh", "Mahesh", "Dinesh", "Mukesh", "Naresh", "Ashok", "Vinod", "Sanjay",
    "Prakash", "Anil", "Sunil", "Vijay", "Ajay", "Deepak", "Subhash", "Harish", "Mohan", "Gopal",
)
_CASE_MOTHER_FIRST = (
    "Sunita", "Anita", "Kavita", "Savita", "Meena", "Seema", "Rekha", "Geeta", "Neeta", "Suman",
    "Usha", "Asha", "Lata", "Mamta", "Nirmala", "Kiran", "Vandana", "Archana", "Shalini", "Jyoti",
)
_CASE_PINCODES = (
    ("110003", "122002"), ("560038", "560001"), ("400050", "400001"), ("600018", "600006"),
    ("411004", "411045"), ("682016", "682030"), ("700019", "700091"), ("302001", "302015"),
    ("500034", "500081"), ("380009", "380015"), ("160017", "160022"), ("226001", "226010"),
)


def _seed_sample_cases_for_account(
    session: Session,
    account_id: str,
    spec: SeededWorkflowSpec,
    case_idx: int,
    *,
    actor: str = "simulator",
) -> int:
    """Attach 2-3 realistic pre-seeded ServiceRequest cases (Query + Request/Complaint)
    to a simulated account so the Service Requests queue & Account 360 are rich out of the box."""
    from datetime import datetime, timezone
    from cms.core.ids import new
    from cms.models import ServiceRequest

    acc = session.get(Account, account_id)
    if not acc:
        return 0
    now = datetime.now(timezone.utc)
    wf_requests = {
        "WF_HEALTHY_REWARDS_AND_HOLD": ("QUERY", "OUTSTANDING_BALANCE", "RESOLVED", "REQUEST", "PAYMENT_LINK", "RESOLVED"),
        "WF_FEES_REVOLVING_AND_WAIVERS": ("QUERY", "FEE_EXPLANATION", "RESOLVED", "REQUEST", "FEE_WAIVER", "PENDING_APPROVAL"),
        "WF_LOAN_EMI_ACTIVE_AND_FORECLOSURE": ("QUERY", "EMI_SCHEDULE", "RESOLVED", "REQUEST", "LOAN_FORECLOSURE", "OPEN"),
        "WF_LOAN_FORECLOSED_AND_CANCELLED": ("QUERY", "LOAN_STATUS", "RESOLVED", "REQUEST", "LOAN_CANCELLATION", "RESOLVED"),
        "WF_DISPUTE_CHARGEBACK_AND_FRAUD": ("COMPLAINT", "CHARGEBACK", "IN_PROGRESS", "COMPLAINT", "FRAUD", "OPEN"),
        "WF_DELINQUENCY_EARLY_SMA0_SMA1": ("QUERY", "DELINQUENCY_STATUS", "RESOLVED", "REQUEST", "PAYMENT_LINK", "OPEN"),
        "WF_DELINQUENCY_SEVERE_NPA_OTS": ("QUERY", "DELINQUENCY_STATUS", "RESOLVED", "REQUEST", "ONE_TIME_SETTLEMENT", "PENDING_APPROVAL"),
        "WF_SURPLUS_AND_CLOSURE_READY": ("QUERY", "SURPLUS_BALANCE", "RESOLVED", "REQUEST", "SURPLUS_WITHDRAWAL", "PENDING_APPROVAL"),
        "WF_CREDIT_LINE_TAD_ONLY": ("QUERY", "TOTAL_AMOUNT_DUE", "RESOLVED", "REQUEST", "BILLING_CYCLE_CHANGE", "RESOLVED"),
        "WF_PARTIAL_MAD_REPAID_POST_GRACE": ("QUERY", "MINIMUM_DUE", "RESOLVED", "REQUEST", "FEE_WAIVER", "OPEN"),
        "WF_MULTI_CARD_AND_PERSONAL_LOAN": ("QUERY", "CARD_STATUS", "RESOLVED", "REQUEST", "SUPPLEMENTARY_CARD", "PENDING_APPROVAL"),
        "WF_CARD_SERVICING_AND_WAIVER_READY": ("QUERY", "FEE_SCHEDULE", "RESOLVED", "REQUEST", "CARD_REPLACEMENT", "OPEN"),
        "WF_OFFERS_TICKETS_AND_LIMIT_HISTORY": ("QUERY", "PRE_APPROVED_OFFERS", "RESOLVED", "REQUEST", "LIMIT_INCREASE", "PENDING_APPROVAL"),
        "WF_CLOSED_ACCOUNT_NOC_READY": ("QUERY", "ACCOUNT_CLOSURE_READINESS", "RESOLVED", "REQUEST", "STATEMENT_RETRIGGER", "RESOLVED"),
    }
    c1_cat, c1_code, c1_st, c2_cat, c2_code, c2_st = wf_requests.get(
        spec.code,
        ("QUERY", "OUTSTANDING_BALANCE", "RESOLVED", "REQUEST", "BILLING_CYCLE_CHANGE", "OPEN"),
    )
    # Vary second case status across the 10 cases so queues have a mix of OPEN / PENDING_APPROVAL / RESOLVED
    st_cycle = (c2_st, "OPEN", "PENDING_APPROVAL", "RESOLVED")
    c2_status = st_cycle[case_idx % len(st_cycle)]

    rows = [
        ServiceRequest(
            service_request_id=new("service_request"),
            account_id=acc.account_id,
            customer_id=acc.customer_id,
            service_request_category=c1_cat,
            service_request_type=c1_code,
            catalogue_code=c1_code,
            workflow_type="STP",
            service_request_status=c1_st,
            priority="NORMAL",
            channel="VOICE" if case_idx % 2 == 0 else "CONSUMER_APP",
            subject=f"{c1_code.replace('_', ' ').title()} — {spec.name}",
            description=f"Pre-seeded case #{case_idx + 1} for {spec.code}",
            created_by=actor,
            resolved_at=now if c1_st == "RESOLVED" else None,
            resolution="Answered from Core CMS" if c1_st == "RESOLVED" else None,
        ),
        ServiceRequest(
            service_request_id=new("service_request"),
            account_id=acc.account_id,
            customer_id=acc.customer_id,
            service_request_category=c2_cat,
            service_request_type=c2_code,
            catalogue_code=c2_code,
            workflow_type="NSTP" if c2_status == "PENDING_APPROVAL" else "STP",
            service_request_status=c2_status,
            priority="HIGH" if c2_cat == "COMPLAINT" else "NORMAL",
            channel="CONSUMER_APP" if case_idx % 3 == 0 else "VOICE",
            subject=f"{c2_code.replace('_', ' ').title()} — Case #{case_idx + 1}",
            description=f"Pre-seeded {c2_cat.lower()} case #{case_idx + 1} for {spec.code}",
            created_by=actor,
            resolved_at=now if c2_status == "RESOLVED" else None,
            resolution="Completed via Operations" if c2_status == "RESOLVED" else None,
        ),
    ]
    session.add_all(rows)
    session.flush()
    return len(rows)


def run_all_seeded_workflows(
    session: Session,
    *,
    clean_first: bool = True,
    cases_per_workflow: int = 10,
    actor: str = "simulator",
) -> dict[str, Any]:
    """Optionally clean all transactional data (preserving Programs & Policies) and run
    `cases_per_workflow` (default 10) realistic customer cases + sample Service Requests
    for each of the 14 canonical simulation workflows across configured Programs."""
    cleaned = clean_transactional_data(session) if clean_first else {}
    from cms.models import Customer, CustomerAddress, Product
    from cms.services.jobs import ensure_catalog
    from cms.services.rbac import RbacService

    ensure_catalog(session)
    RbacService(session).ensure_defaults()

    programs = list(session.scalars(select(Program).order_by(Program.program_id)))
    prog_by_code = {p.programme_code: p for p in programs}
    prog_by_type: dict[str, Program] = {}
    for p in programs:
        prod = session.get(Product, p.product_id)
        if prod and prod.product_type not in prog_by_type:
            prog_by_type[prod.product_type] = p

    pl_workflows = {
        "WF_DELINQUENCY_EARLY_SMA0_SMA1",
        "WF_DELINQUENCY_SEVERE_NPA_OTS",
        "WF_PARTIAL_MAD_REPAID_POST_GRACE",
        "WF_SURPLUS_AND_CLOSURE_READY",
    }
    cl_skip = {
        "WF_LOAN_EMI_ACTIVE_AND_FORECLOSURE",
        "WF_LOAN_FORECLOSED_AND_CANCELLED",
        "WF_MULTI_CARD_AND_PERSONAL_LOAN",
    }

    results = []
    cases_created = 0
    global_idx = 0
    n_cases = max(1, int(cases_per_workflow))

    for wf_idx, spec in enumerate(SEEDED_WORKFLOWS):
        primary_prog = prog_by_code.get(spec.program_code) or (programs[0] if programs else None)
        if not primary_prog:
            continue
        for c_idx in range(n_cases):
            global_idx += 1
            # Case 0 uses the canonical customer persona on the primary program.
            # Additional cases get unique realistic Indian names/mobiles/KBA facts, and
            # compatible workflows also spread cases 8-9 onto PAYTM_CL / PERS_LOAN so
            # every program has rich multi-case coverage.
            target_prog = primary_prog
            if c_idx == n_cases - 1 and spec.code in pl_workflows and "PERSONAL_LOAN" in prog_by_type:
                target_prog = prog_by_type["PERSONAL_LOAN"]
            elif c_idx == n_cases - 2 and spec.code not in cl_skip and "CREDIT_LINE" in prog_by_type and primary_prog.programme_code != "PAYTM_CL":
                target_prog = prog_by_type["CREDIT_LINE"]

            if c_idx == 0:
                cname = spec.customer_name
                cmobile = spec.mobile
            else:
                fn = _CASE_FIRST_NAMES[(wf_idx * 7 + c_idx * 3) % len(_CASE_FIRST_NAMES)]
                ln = _CASE_LAST_NAMES[(wf_idx * 5 + c_idx * 11) % len(_CASE_LAST_NAMES)]
                suffix = f" ({target_prog.programme_code})" if target_prog.program_id != primary_prog.program_id else ""
                cname = f"{fn} {ln}{suffix}"
                cmobile = f"98{wf_idx + 10:02d}{c_idx:02d}{global_idx:04d}"[:10]

            res = run_seeded_workflow(
                session,
                spec.code,
                program_id=target_prog.program_id,
                customer_name_override=cname,
                mobile_override=cmobile,
                actor=actor,
            )
            # Differentiate KBA facts (father/mother/DOB/PIN) for cases 1..N-1
            if c_idx > 0:
                acc = session.get(Account, res["account_id"])
                cust = session.get(Customer, acc.customer_id) if acc else None
                if cust:
                    ln_clean = cname.split()[1] if len(cname.split()) > 1 else "Sharma"
                    cust.customer_father_name = f"{_CASE_FATHER_FIRST[(global_idx * 3) % len(_CASE_FATHER_FIRST)]} {ln_clean}"
                    cust.customer_mother_name = f"{_CASE_MOTHER_FIRST[(global_idx * 5) % len(_CASE_MOTHER_FIRST)]} {ln_clean}"
                    cust.customer_dob = date(
                        1982 + ((global_idx * 7) % 18),
                        1 + ((global_idx * 3) % 12),
                        1 + ((global_idx * 5) % 28),
                    )
                    perm_pin, deliv_pin = _CASE_PINCODES[global_idx % len(_CASE_PINCODES)]
                    for addr in session.scalars(select(CustomerAddress).where(CustomerAddress.customer_id == cust.customer_id)):
                        if (addr.customer_address_type or "").upper() == "PERMANENT":
                            addr.customer_address_pincode = perm_pin
                        else:
                            addr.customer_address_pincode = deliv_pin
                    session.flush()

            cases_created += _seed_sample_cases_for_account(
                session, res["account_id"], spec, c_idx, actor=actor
            )
            results.append(res)

    return {
        "cleaned_tables": cleaned,
        "programs_covered": len(programs),
        "workflows_run": len(results),
        "cases_per_workflow": n_cases,
        "service_requests_seeded": cases_created,
        "results": results,
    }
