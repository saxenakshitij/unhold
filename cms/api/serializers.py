"""Response serialisation.

Explicit mapping rather than ORM dumping: it keeps internal columns out of the
contract and makes it obvious that no PAN, CVV, PIN or raw document number can
leak through a new endpoint by accident.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from cms.domain.chart import BY_CODE, MAIN_LEDGER_CODES
from cms.domain.txn_codes import resolve_numeric_code
from cms.models import (Account, AccountLimits, AppliedBlockCode, Authorisation,
                        BalanceSnapshot, Bill, BlockCode, BucketBalance, Card,
                        Client, Customer, Dispute,
                        CustomerRelationship, CustomerAddress, DayRun, Delinquency,
                        FeeCharge, JobRun, LedgerEntry, LedgerVoucher, Loan,
                        LoanForeclosure, LoanInstallment, Policy, Product, Program,
                        Quote, RepaymentApportionment, ServiceRequest,
                        Settlement, Waiver)


def _dt(value: datetime | date | None) -> str | None:
    return value.isoformat() if value else None


def client(c: Client) -> dict[str, Any]:
    return {"client_id": c.client_id, "number": c.client_number,
            "client_code": c.client_code,
            "client_name": c.client_name, "state_code": c.state_code,
            "gst_mode": c.gst_mode, "currency": c.currency, "status": c.status}


def relationship(r: CustomerRelationship) -> dict[str, Any]:
    return {"relationship_id": r.relationship_id, "number": r.relationship_number,
            "client_id": r.client_id,
            "external_ref": r.external_ref, "full_name": r.full_name,
            "primary_mobile": r.primary_mobile, "email": r.email,
            "status": r.status, "created_at": _dt(r.created_at)}


def product(p: Product) -> dict[str, Any]:
    return {"product_id": p.product_id, "product_code": p.product_code,
            "product_type": p.product_type, "product_name": p.product_name,
            "description": p.description, "status": p.status}


def program(p: Program) -> dict[str, Any]:
    return {"program_id": p.program_id, "number": p.program_number,
            "client_id": p.client_id,
            "product_id": p.product_id, "programme_code": p.programme_code,
            "program_name": p.program_name, "currency": p.currency,
            "interest_free_days": p.interest_free_days,
            "grace_days": p.grace_days, "default_bill_type": p.default_bill_type,
            "gst_bp": p.gst_bp, "status": p.status,
            "created_by": p.created_by, "approved_by": p.approved_by}


def policy(p: Policy) -> dict[str, Any]:
    return {"policy_id": p.policy_id, "number": p.policy_number,
            "program_id": p.program_id,
            "policy_category": p.policy_category, "policy_code": p.policy_code,
            "policy_name": p.policy_name, "version": p.policy_version,
            "status": p.policy_status, "rules": p.rules,
            "effective_from": _dt(p.effective_from),
            "effective_to": _dt(p.effective_to), "description": p.description,
            "created_by": p.created_by, "approved_by": p.approved_by}


def customer(c: Customer) -> dict[str, Any]:
    return {"customer_id": c.customer_id, "number": c.customer_number, "relationship_id": c.relationship_id,
            "client_id": c.client_id, "program_id": c.program_id,
            "customer_cif": c.customer_cif, "full_name": c.customer_full_name,
            "title": c.customer_title, "first_name": c.customer_first_name,
            "last_name": c.customer_last_name, "mobile_number": c.customer_mobile_number,
            "email": c.customer_email_id, "dob": _dt(c.customer_dob),
            "gender": c.customer_gender, "nationality": c.customer_nationality,
            "father_name": c.customer_father_name,
            "mother_name": c.customer_mother_name,
            "occupation": c.customer_occupation,
            "annual_income_paise": c.customer_annual_income_paise,
            "kyc_status": c.customer_kyc_status, "status": c.customer_status,
            "created_at": _dt(c.created_at)}


def address(a: CustomerAddress) -> dict[str, Any]:
    return {"customer_address_id": a.customer_address_id,
            "type": a.customer_address_type, "line1": a.customer_address_line1,
            "line2": a.customer_address_line2, "city": a.customer_address_city,
            "state": a.customer_address_state, "country": a.customer_address_country,
            "pincode": a.customer_address_pincode}


def account(a: Account) -> dict[str, Any]:
    return {"account_id": a.account_id, "number": a.account_number,
            "customer_id": a.customer_id,
            "client_id": a.client_id, "program_id": a.program_id,
            "account_status": a.account_status,
            "account_lifecycle": a.account_lifecycle,
            "account_sub_status": a.account_sub_status, "currency": a.currency,
            "open_date": _dt(a.account_open_date),
            "interest_free_days": a.interest_free_days, "bill_type": a.bill_type,
            "last_statement_date": _dt(a.last_statement_date),
            "next_statement_date": _dt(a.next_statement_date),
            "last_payment_date": _dt(a.last_payment_date),
            "last_payment_paise": a.last_payment_paise,
            "closed_at": _dt(a.closed_at), "closure_reason": a.closure_reason}


def limits(l: AccountLimits) -> dict[str, Any]:
    return {
        "account_limit_id": l.account_limit_id,
        "total_paise": l.account_allocated_limit,
        "used_paise": l.account_used_limit,
        "cash_used_paise": l.account_used_cash_limit,
        "cash_total_paise": l.account_allocated_cash_limit,
        "open_to_buy_paise": l.open_to_buy,
        "cash_open_to_buy_paise": l.cash_open_to_buy,
        "authorisation_hold_paise": l.account_hold_authorisation,
        "cash_authorisation_hold_paise": l.account_hold_cash,
        "dispute_hold_paise": l.account_hold_dispute,
        "surplus_hold_paise": l.account_hold_surplus,
        "emi_hold_paise": l.account_hold_emi,
        "surplus_paise": l.account_surplus,
        "total_holds_paise": l.total_holds,
        # aliases kept for older clients of this API
        "account_allocated_limit_paise": l.account_allocated_limit,
        "account_used_limit_paise": l.account_used_limit,
        "account_hold_limit_paise": l.account_hold_authorisation,
        "account_available_limit_paise": l.open_to_buy,
        "account_allocated_cash_limit_paise": l.account_allocated_cash_limit,
        "account_used_cash_limit_paise": l.account_used_cash_limit,
        "account_available_cash_limit_paise": l.cash_open_to_buy,
        "account_used_emi_retail_limit_paise": l.account_hold_emi,
        "account_used_charge_limit_paise": 0,
        "account_used_overlimit_paise": max(
            0, l.account_used_limit - l.account_allocated_limit),
        "account_surplus_paise": l.account_surplus,
    }


def card(c: Card) -> dict[str, Any]:
    return {"card_id": c.card_id, "account_id": c.account_id,
            "network": c.card_network, "category": c.card_category,
            "status": c.card_status, "last_four": c.card_last_four_digits,
            "expiry": _dt(c.card_expiry_date),
            "customer_name": c.card_customer_name,
            "activated_at": _dt(c.card_activation_date), "upi_enabled": c.upi_enabled,
            "variant": c.card_variant,
            "replaced_card_id": c.replaced_card_id,
            "controls": {"domestic_atm": c.domestic_atm, "domestic_pos": c.domestic_pos,
                         "domestic_ecom": c.domestic_ecom,
                         "domestic_contactless": c.domestic_contactless,
                         "international_atm": c.international_atm,
                         "international_pos": c.international_pos,
                         "international_ecom": c.international_ecom,
                         "international_contactless": c.international_contactless},
            "domestic_enabled": any((c.domestic_atm, c.domestic_pos, c.domestic_ecom,
                                     c.domestic_contactless)),
            "international_enabled": any((c.international_atm, c.international_pos,
                                          c.international_ecom, c.international_contactless))}


def authorisation(a: Authorisation) -> dict[str, Any]:
    return {"authorisation_id": a.authorisation_id, "account_id": a.account_id,
            "card_id": a.card_id, "amount_paise": a.authorisation_amount_paise,
            "transaction_currency": a.transaction_currency,
            "billing_currency": a.billing_currency,
            "billing_amount_paise": a.billing_amount_paise,
            "due_amount_paise": a.due_amount_paise,
            "number": a.authorisation_number,
            "numeric_code": "1002" if a.transaction_channel == "ATM" else "1004",
            "numeric_code_label": "Cash Advance" if a.transaction_channel == "ATM" else "Authorisation Hold",
            "status": a.authorisation_status, "channel": a.transaction_channel,
            "merchant_name": a.merchant_name, "mcc": a.merchant_category_code,
            "external_ref": a.external_ref, "authorised_at": _dt(a.authorised_at),
            "expires_at": _dt(a.expires_at), "hold_id": a.hold_id,
            "response_code": a.response_code}


def settlement(s: Settlement) -> dict[str, Any]:
    num_code, num_label = (
        ("1003", "Settlement Refund") if s.settlement_type == "REFUND"
        else ("1001", "Retail Purchase")
    )
    return {"settlement_id": s.settlement_id, "number": s.settlement_number,
            "numeric_code": num_code, "numeric_code_label": num_label,
            "authorisation_id": s.authorisation_id, "account_id": s.account_id,
            "amount_paise": s.settled_amount_paise,
            "transaction_currency": s.transaction_currency,
            "billing_currency": s.billing_currency,
            "billing_amount_paise": s.billing_amount_paise,
            "due_amount_paise": s.due_amount_paise,
            "settlement_type": s.settlement_type,
            "refund_of_settlement_id": s.refund_of_settlement_id,
            "status": s.settlement_status,
            "variance_paise": s.variance_paise, "voucher_id": s.voucher_id,
            "batch_ref": s.batch_ref, "settled_at": _dt(s.settled_at)}


def voucher(v: LedgerVoucher) -> dict[str, Any]:
    return {"voucher_id": v.voucher_id, "account_id": v.account_id,
            "event_type": v.event_type, "source_type": v.source_type,
            "source_id": v.source_id, "value_date": _dt(v.value_date),
            "posted_at": _dt(v.posted_at), "narrative": v.narrative,
            "total_debit_paise": v.total_debit_paise,
            "total_credit_paise": v.total_credit_paise, "bill_id": v.bill_id,
            "operation_id": v.operation_id}


def entry(e: LedgerEntry) -> dict[str, Any]:
    definition = BY_CODE.get(e.ledger_code)
    num_code, num_label = resolve_numeric_code(
        e.transaction_code, e.ledger_code, e.transaction_type, e.narrative)
    return {"entry_id": e.entry_id, "number": e.transaction_number,
            "numeric_code": num_code, "numeric_code_label": num_label,
            "voucher_id": e.voucher_id,
            "ledger_code": e.ledger_code,
            "ledger_name": definition.name if definition else None,
            "account_class": definition.account_class.value if definition else None,
            # Main-ledger books carry the customer's own position (owed or held
            # as surplus); the rest are the bank's side of the voucher.
            "customer_side": e.ledger_code in MAIN_LEDGER_CODES,
            "transaction_type": e.transaction_type,
            "transaction_code": e.transaction_code,
            "direction": e.entry_direction,
            "transaction_currency": e.transaction_currency,
            "transaction_amount_paise": e.transaction_amount_paise,
            "billing_currency": e.billing_currency,
            "billing_amount_paise": e.billing_amount_paise,
            "due_amount_paise": e.due_amount_paise,
            "component": e.component, "merchant_name": e.merchant_name,
            "is_billed": e.is_billed,
            "transaction_date": _dt(e.transaction_date),
            "value_date": _dt(e.value_date),
            "posted_at": _dt(e.posted_at),
            "billing_cycle_id": e.billing_cycle_id,
            "billing_cycle_number": e.billing_cycle_number,
            "bill_number": e.bill_number,
            "bill_id": e.bill_id,
            "narrative": e.narrative, "reversal_of": e.reversal_of}


def ledger_line(e: LedgerEntry) -> dict[str, Any]:
    """A line in an individual ledger: debits, credits and amounts only.

    The due amount is a property of the *main* ledger, where the customer's
    balance is derived. An individual book (fee income, GST, principal) records
    what moved through it, not what the customer owes.
    """
    definition = BY_CODE.get(e.ledger_code)
    num_code, num_label = resolve_numeric_code(
        e.transaction_code, e.ledger_code, e.transaction_type, e.narrative)
    return {"entry_id": e.entry_id, "number": e.transaction_number,
            "numeric_code": num_code, "numeric_code_label": num_label,
            "voucher_id": e.voucher_id,
            "ledger_code": e.ledger_code,
            "ledger_name": definition.name if definition else None,
            "transaction_type": e.transaction_type,
            "transaction_code": e.transaction_code,
            "direction": e.entry_direction,
            "transaction_currency": e.transaction_currency,
            "transaction_amount_paise": e.transaction_amount_paise,
            "billing_currency": e.billing_currency,
            "billing_amount_paise": e.billing_amount_paise,
            "component": e.component,
            "transaction_date": _dt(e.transaction_date),
            "value_date": _dt(e.value_date),
            "posted_at": _dt(e.posted_at),
            "narrative": e.narrative}


_BILL_STATUS_MAP = {
    "UNPAID": "UNPAID",
    "TOTAL_PAID": "TOTAL_PAID",
    "MINIMUM_PAID": "MINIMUM_PAID",
    "OVERDUE": "OVERDUE",
    "OVERDUE_TOTAL_PAID": "OVERDUE_TOTAL_PAID",
    "OVERDUE_MINIMUM_PAID": "OVERDUE_MINIMUM_PAID",
    "CARRY_FORWARD": "CARRY_FORWARD",
    "GENERATED": "UNPAID",
    "PAID": "TOTAL_PAID",
    "PARTIALLY_PAID": "MINIMUM_PAID",
}


def bill(b: Bill) -> dict[str, Any]:
    status = _BILL_STATUS_MAP.get(b.bill_status, "UNPAID")
    return {"bill_id": b.bill_id, "number": b.bill_reference,
            "account_id": b.account_id,
            "bill_number": b.bill_number, "bill_type": b.bill_type,
            "bill_status": status, "is_current": b.is_current,
            "billing_cycle_id": b.billing_cycle_id,
            "cycle_due_paise": b.cycle_due_paise,
            "statement_pdf_url": f"/api/cms/v1/bills/{b.bill_id}/statement.pdf"
            if b.statement_pdf_path else None,
            "billing_period_start": _dt(b.billing_period_start),
            "billing_period_end": _dt(b.billing_period_end),
            "statement_date": _dt(b.statement_date),
            "payment_due_date": _dt(b.payment_due_date),
            "previous_balance_paise": b.previous_balance_paise,
            "purchases_paise": b.purchases_paise,
            "principal_paise": b.principal_paise,
            "emi_principal_paise": b.emi_principal_paise, "fees_paise": b.fees_paise,
            "interest_paise": b.interest_paise, "taxes_paise": b.taxes_paise,
            "payments_credits_paise": b.payments_credits_paise,
            "total_amount_due_paise": b.total_amount_due_paise,
            "minimum_amount_due_paise": b.minimum_amount_due_paise,
            "amount_paid_paise": b.amount_paid_paise,
            "outstanding_paise": max(0, b.total_amount_due_paise - b.amount_paid_paise)}


def fee(charge: FeeCharge) -> dict[str, Any]:
    from cms.domain import fees as fee_registry
    try:
        fee_type_name = fee_registry.definition(charge.fee_type).label
    except Exception:
        fee_type_name = charge.fee_type.replace("_", " ").title()
    return {"fee_charge_id": charge.fee_charge_id, "number": charge.charge_number,
            "account_id": charge.account_id,
            "policy_code": charge.policy_code, "fee_type": charge.fee_type,
            "fee_type_name": fee_type_name,
            "fee_class": charge.fee_class, "base_amount_paise": charge.base_amount_paise,
            "fee_amount_paise": charge.fee_amount_paise,
            "gst_paise": charge.gst_paise, "cgst_paise": charge.cgst_paise,
            "sgst_paise": charge.sgst_paise, "igst_paise": charge.igst_paise,
            "total_amount_paise": charge.total_amount_paise,
            "waived_amount_paise": charge.waived_amount_paise,
            "status": charge.status, "voucher_id": charge.voucher_id,
            "reference": charge.reference, "created_at": _dt(charge.created_at)}


def waiver(w: Waiver) -> dict[str, Any]:
    return {"waiver_id": w.waiver_id, "account_id": w.account_id,
            "waiver_type": w.waiver_type, "target_type": w.target_type,
            "target_id": w.target_id, "policy_code": w.policy_code,
            "waived_amount_paise": w.waived_amount_paise, "gst_paise": w.gst_paise,
            "reason": w.waiver_reason, "approved_by": w.approved_by,
            "approval_ref": w.approval_ref, "voucher_id": w.voucher_id,
            "created_at": _dt(w.created_at)}


def loan(l: Loan) -> dict[str, Any]:
    norm_status = "OPEN" if l.loan_status in ("OPEN", "ACTIVE") else "CLOSED"
    return {"loan_id": l.loan_id, "number": l.loan_number,
            "account_id": l.account_id,
            "loan_type": l.loan_type, "loan_status": norm_status,
            "closure_type": getattr(l, "closure_type", None),
            "principal_paise": l.principal_paise, "tenure_months": l.tenure_months,
            "roi_bp": l.roi_bp, "emi_amount_paise": l.emi_amount_paise,
            "total_interest_paise": l.total_interest_paise,
            "total_payable_paise": l.total_payable_paise,
            "outstanding_principal_paise": l.outstanding_principal_paise,
            "start_date": _dt(l.start_date), "first_emi_date": _dt(l.first_emi_date),
            "closed_at": _dt(l.closed_at)}


def installment(i: LoanInstallment) -> dict[str, Any]:
    raw = (i.installment_status or "SCHEDULED").upper()
    if raw in ("POSTED", "PAID"):
        posting_status = "POSTED"
    elif raw == "FORECLOSED":
        posting_status = "FORECLOSED"
    elif raw == "CANCELLED":
        posting_status = "CANCELLED"
    else:
        posting_status = "NOT_POSTED"
    payment_status = "PAID" if (raw == "PAID" or (i.paid_amount_paise or 0) >= (i.total_paise or 1)) else "UNPAID"
    return {"installment_id": i.installment_id, "number": i.emi_number,
            "installment_no": i.installment_no,
            "due_date": _dt(i.due_date), "principal_paise": i.principal_paise,
            "interest_paise": i.interest_paise, "gst_paise": i.gst_paise,
            "total_paise": i.total_paise,
            "posting_status": posting_status,
            "payment_status": payment_status,
            "status": posting_status,
            "paid_amount_paise": i.paid_amount_paise}


def foreclosure(f: LoanForeclosure) -> dict[str, Any]:
    return {"loan_foreclosure_id": f.loan_foreclosure_id, "loan_id": f.loan_id,
            "principal_outstanding_paise": f.principal_outstanding_paise,
            "foreclosure_fee_paise": f.foreclosure_fee_paise,
            "gst_on_fee_paise": f.gst_on_fee_paise,
            "total_payable_paise": f.total_payable_paise,
            "valid_till": _dt(f.valid_till), "status": f.status}


def quote(q: Quote) -> dict[str, Any]:
    return {"quote_id": q.quote_id, "account_id": q.account_id,
            "quote_type": q.quote_type, "amount_paise": q.amount_paise,
            "expires_at": _dt(q.expires_at), "status": q.status, "payload": q.payload}


def block_code(c: BlockCode) -> dict[str, Any]:
    return {"block_code_id": c.block_code_id,
            "alias": c.block_code_alias_name,
            "description": c.block_code_description,
            "category": c.block_code_category, "level": c.block_code_level,
            "type": c.block_code_type, "priority": c.block_code_priority,
            "status": c.block_code_status,
            "function_matrix": c.block_code_function_matrix}


def applied_block_code(a: AppliedBlockCode, alias: str | None = None) -> dict[str, Any]:
    return {"applied_block_code_id": a.applied_block_code_id,
            "block_code_id": a.block_code_id, "alias": alias,
            "account_id": a.account_id, "card_id": a.card_id, "level": a.block_code_level,
            "status": a.status, "entry_event": a.entry_event,
            "entry_timestamp": _dt(a.entry_timestamp), "exit_event": a.exit_event,
            "exit_timestamp": _dt(a.exit_timestamp), "applier": a.applier_user_id,
            "remover": a.remover_user_id, "reason": a.reason,
            "removal_reason": a.removal_reason}


def delinquency(d: Delinquency) -> dict[str, Any]:
    return {"account_id": d.account_id, "dpd": d.dpd, "bucket": d.bucket,
            "overdue_amount_paise": d.overdue_amount_paise,
            "overdue_principal_paise": d.overdue_principal_paise,
            "overdue_cash_principal_paise": d.overdue_cash_principal_paise,
            "overdue_emi_principal_paise": d.overdue_emi_principal_paise,
            "overdue_emi_interest_paise": d.overdue_emi_interest_paise,
            "overdue_fee_paise": d.overdue_fee_paise,
            "overdue_charge_paise": d.overdue_charge_paise,
            "overdue_gst_paise": d.overdue_gst_paise,
            "oldest_due_date": _dt(d.oldest_due_date),
            "last_payment_date": _dt(d.last_payment_date),
            "last_payment_amount_paise": d.last_payment_amount_paise,
            "status": d.delinquency_status, "as_of": _dt(d.as_of)}


def dispute(d: Dispute) -> dict[str, Any]:
    return {"dispute_id": d.dispute_id, "account_id": d.account_id,
            "entry_id": d.entry_id, "amount_paise": d.amount_paise,
            "transaction_paid": d.transaction_paid,
            "paid_portion_paise": d.paid_portion_paise,
            "unpaid_portion_paise": d.unpaid_portion_paise,
            "stage": d.stage, "resolved_paise": d.resolved_paise,
            "adjustment_voucher_id": d.adjustment_voucher_id,
            "status": d.dispute_status,
            "provisional_credit_paise": d.provisional_credit_paise,
            "hold_kind": d.hold_kind, "reason": d.reason,
            "resolution_reason": d.resolution_reason,
            "opened_at": _dt(d.opened_at), "resolved_at": _dt(d.resolved_at)}


def apportionment(a: RepaymentApportionment) -> dict[str, Any]:
    return {"apportionment_id": a.apportionment_id,
            "account_id": a.account_id,
            "repayment_voucher_id": a.repayment_voucher_id,
            "allocation_voucher_id": a.allocation_voucher_id,
            "bill_id": a.bill_id, "billing_cycle_id": a.billing_cycle_id,
            "component": a.component, "ledger_code": a.ledger_code,
            "amount_paise": a.amount_paise, "sequence_no": a.sequence_no,
            "strategy": a.strategy, "applied_at": _dt(a.applied_at)}


def day_run(d: DayRun, runs: list[JobRun] | None = None) -> dict[str, Any]:
    return {"day_run_id": d.day_run_id, "business_date": _dt(d.business_date),
            "day_type": d.day_type, "status": d.day_run_status,
            "day_type_reason": d.day_type_reason,
            "eod_started_at": _dt(d.eod_started_at),
            "eod_completed_at": _dt(d.eod_completed_at),
            "sod_started_at": _dt(d.sod_started_at),
            "sod_completed_at": _dt(d.sod_completed_at),
            "triggered_by": d.triggered_by,
            "jobs": [job_run(j) for j in (runs or [])]}


def job_run(j: JobRun) -> dict[str, Any]:
    return {"job_run_id": j.job_run_id, "job_code": j.job_code,
            "phase": j.job_phase, "sequence_no": j.sequence_no,
            "status": j.job_run_status, "started_at": _dt(j.started_at),
            "finished_at": _dt(j.finished_at), "result": j.result,
            "error": j.error}


def snapshot(s: BalanceSnapshot) -> dict[str, Any]:
    return {"snapshot_id": s.snapshot_id, "account_id": s.account_id,
            "business_date": _dt(s.business_date),
            "total_outstanding_paise": s.total_outstanding_paise,
            "billed_outstanding_paise": s.billed_outstanding_paise,
            "unbilled_outstanding_paise": s.unbilled_outstanding_paise,
            "surplus_paise": s.surplus_paise,
            "authorised_paise": s.authorised_paise, "books": s.books}


def bucket_balance(b: BucketBalance) -> dict[str, Any]:
    return {"bucket": b.bucket,
            "principal_paise": b.principal_paise,
            "cash_principal_paise": b.cash_principal_paise,
            "emi_principal_paise": b.emi_principal_paise,
            "emi_interest_paise": b.emi_interest_paise,
            "fee_paise": b.fee_paise,
            "charge_paise": b.charge_paise,
            "gst_paise": b.gst_paise,
            "total_paise": b.total_paise,
            "bill_count": b.bill_count,
            "max_dpd": b.max_dpd,
            "oldest_due_date": _dt(b.oldest_due_date),
            "as_of": _dt(b.as_of)}


def service_request(r: ServiceRequest) -> dict[str, Any]:
    return {"service_request_id": r.service_request_id,
            "number": r.request_number,
            "customer_id": r.customer_id, "account_id": r.account_id,
            "category": r.service_request_category, "type": r.service_request_type,
            "subject": r.subject, "description": r.description,
            "status": r.service_request_status, "priority": r.priority,
            "catalogue_code": r.catalogue_code, "workflow_type": r.workflow_type,
            "assigned_team_id": r.assigned_team_id,
            "resolution": r.resolution, "resolution_reason": r.resolution_reason,
            "resolved_by": r.resolved_by, "resolved_at": _dt(r.resolved_at),
            "channel": r.channel, "assigned_to": r.assigned_to,
            "created_by": r.created_by, "operation_id": r.operation_id,
            "response_payload": r.response_payload,
            "sla_due_at": _dt(r.sla_due_at), "parameters": r.parameters,
            "escalation_level": r.escalation_level or 0,
            "escalated_at": _dt(r.escalated_at),
            **_sla(r),
            "created_at": _dt(r.created_at), "updated_at": _dt(r.updated_at)}


def _sla(r: ServiceRequest) -> dict[str, Any]:
    from cms.services.sr_workflow import sla_state

    return sla_state(r)


def ots_case(o) -> dict[str, Any]:
    return {
        "ots_case_id": o.ots_case_id,
        "account_id": o.account_id,
        "total_outstanding_paise": o.total_outstanding_paise,
        "agreed_settlement_paise": o.agreed_settlement_paise,
        "waived_amount_paise": o.waived_amount_paise,
        "payment_due_date": _dt(o.payment_due_date),
        "status": o.status,
        "approval_ref": o.approval_ref,
        "approved_by": o.approved_by,
        "reason": o.reason,
        "voucher_id": o.voucher_id,
        "created_at": _dt(o.created_at),
    }
