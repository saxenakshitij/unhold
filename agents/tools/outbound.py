"""Write tools used on outbound campaign calls (legacy mode until W10)."""
from __future__ import annotations

from datetime import date
from typing import Any

from agents.gateway import DEFAULT_GATEWAY
from agents.tools.context import current_context
from agents.tools.registry import tool
from cms.core.errors import ApiError


@tool("record_promise_to_pay")
def record_promise_to_pay(task_id: str, ptp_date_iso: str, ptp_amount_paise: int,
                          summary: str) -> dict[str, Any]:
    """Record a customer's Promise-to-Pay (PTP) date & amount on an outbound campaign task."""
    ctx = current_context()
    try:
        ptp_dt = date.fromisoformat(ptp_date_iso)
        res = DEFAULT_GATEWAY.record_ptp(
            task_id, ptp_date=ptp_dt, ptp_amount_paise=int(ptp_amount_paise),
            summary=summary[:400], voice_session_id=ctx.session_id)
    except (ApiError, ValueError) as exc:
        return {"ok": False, "error": getattr(exc, "code", "INVALID"), "message": str(exc)}
    DEFAULT_GATEWAY.record_voice_action(
        ctx.session_id, action_type="PAYMENT", reference_type="OUTBOUND_TASK",
        reference_id=res["task_id"],
        description=f"PTP captured: INR {ptp_amount_paise / 100:,.2f} by {ptp_date_iso}",
        amount_paise=ptp_amount_paise)
    return {"ok": True, **res, "ptp_date": ptp_date_iso, "ptp_amount_paise": ptp_amount_paise}


@tool("capture_beneficiary_bank_details")
def capture_beneficiary_bank_details(task_id: str, account_holder_name: str,
                                     account_number: str, ifsc_code: str,
                                     bank_name: str = "", account_type: str = "SAVINGS",
                                     confirmation_id: str = "") -> dict[str, Any]:
    """Record the bank account an aged surplus should be refunded to.

    Validates the account number (9-18 digits) and IFSC (e.g. HDFC0001234), stores a
    masked beneficiary and logs a SURPLUS_WITHDRAWAL request for team approval.
    """
    ctx = current_context()
    try:
        res = DEFAULT_GATEWAY.capture_beneficiary(
            task_id, account_holder_name=account_holder_name, bank_name=bank_name,
            account_number=account_number, ifsc_code=ifsc_code, account_type=account_type,
            actor=ctx.agent_code, voice_session_id=ctx.session_id)
    except ApiError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}
    DEFAULT_GATEWAY.record_voice_action(
        ctx.session_id, action_type="SERVICE_REQUEST", reference_type="SERVICE_REQUEST",
        reference_id=res["service_request_id"],
        description=(f"Surplus refund bank details captured: {res['bank_name']} "
                     f"{res['account_masked']} ({res['ifsc_code']})"),
        amount_paise=res["amount_paise"])
    return {"ok": True, **res}


@tool("submit_dispute_form")
def submit_dispute_form(task_id: str, reason_code: str, description: str,
                        card_in_possession: bool = True, merchant_contacted: bool = False,
                        merchant_contact_date_iso: str = "",
                        confirmation_id: str = "") -> dict[str, Any]:
    """Submit the dispute form collected on an outbound dispute-form call.

    reason_code is one of the program's allowed codes, e.g. NOT_RECEIVED,
    DUPLICATE_CHARGE, AMOUNT_MISMATCH, UNAUTHORISED, CANCELLED_NOT_REFUNDED,
    DEFECTIVE_GOODS, OTHER.
    """
    ctx = current_context()
    try:
        contact_date = (date.fromisoformat(merchant_contact_date_iso)
                        if merchant_contact_date_iso else None)
        res = DEFAULT_GATEWAY.submit_dispute_form(
            task_id, reason_code=reason_code, description=description,
            card_in_possession=card_in_possession, merchant_contacted=merchant_contacted,
            merchant_contact_date=contact_date, actor=ctx.agent_code,
            voice_session_id=ctx.session_id)
    except (ApiError, ValueError) as exc:
        return {"ok": False, "error": getattr(exc, "code", "INVALID"), "message": str(exc)}
    DEFAULT_GATEWAY.record_voice_action(
        ctx.session_id, action_type="DISPUTE", reference_type="DISPUTE",
        reference_id=res["dispute_id"],
        description=f"Dispute form submitted ({res['reason_code']}): {description}"[:240])
    return {"ok": True, **res}
