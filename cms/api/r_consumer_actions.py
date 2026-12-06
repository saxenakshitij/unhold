"""Consumer app: what a customer can do for themselves.

Each route checks the caller owns the account (or card) first, then wraps the
same service the console uses in ``run_operation``, so a retry with the same
``Idempotency-Key`` is replayed rather than repeated, and the change shows in
the account's activity log as ``consumer:<customer_id>``.

Nothing here is new business logic: payments, card blocks, disputes, EMI
quotes and point redemptions keep the rules they have in the console.
"""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from cms.api import serializers as s
from cms.api.deps import db, idempotency_key, run_operation
from cms.api.r_consumer import _account_for, consumer_customer
from cms.core.errors import ApiError, Conflict, NotFound, PolicyDenied, ValidationFailed
from cms.domain import languages
from cms.models import (
    Account,
    AppliedBlockCode,
    BlockCode,
    Card,
    Customer,
    Dispute,
    LedgerEntry,
    Loan,
    ServiceRequest,
)
from cms.services.billing import BillingService
from cms.services.blockcodes import BlockCodeService
from cms.services.card_pin import CardPinService
from cms.services.cards import CardService
from cms.services.disputes import DisputeService
from cms.services.ledger import LedgerService
from cms.services.loans import LoanService
from cms.services.preferences import PreferenceService
from cms.services.rewards import RewardService

router = APIRouter(prefix="/app/v1", tags=["Consumer App"])

FREEZE_ALIAS = "CARD_TEMP_BLOCK"
LOST_ALIAS = "CARD_PERMANENT_BLOCK"
CONTROL_FIELDS = ("domestic_atm", "domestic_pos", "domestic_ecom",
                  "domestic_contactless", "international_atm", "international_pos",
                  "international_ecom", "international_contactless", "upi_enabled")


def _actor(customer: Customer) -> str:
    return f"consumer:{customer.customer_id}"


# ---------------------------------------------------------------------------
# Pay a bill
# ---------------------------------------------------------------------------
PAY_METHODS = {"UPI": "UPI", "DEBIT_CARD": "Debit card", "NETBANKING": "Net banking"}


class PaymentIn(BaseModel):
    amount_paise: int = Field(gt=0, le=10_000_000_000)
    #: How the customer paid at the (simulated) gateway; kept on the receipt.
    method: Literal[tuple(PAY_METHODS)] = "UPI"  # type: ignore[valid-type]


@router.post("/accounts/{account_id}/payments", status_code=201,
             summary="Pay towards the outstanding (simulated payment gateway)")
def pay(account_id: str, payload: PaymentIn,
        customer: Customer = Depends(consumer_customer),
        session: Session = Depends(db), key: str | None = Depends(idempotency_key)):
    account = _account_for(session, customer, account_id)

    # Checks run inside the operation, so a retry with the same key after a
    # dropped connection replays the receipt instead of saying "nothing due".
    def work(op):
        outstanding = LedgerService(session).balance(account.account_id).total_outstanding_paise
        if outstanding <= 0:
            raise Conflict("There's nothing to pay right now.", code="NOTHING_DUE")
        if payload.amount_paise > outstanding:
            # An overpayment would sit as a credit balance the customer then has
            # to ask for back; the app only takes up to what is owed.
            raise ValidationFailed(
                "That's more than you owe. Pay up to the outstanding amount.",
                code="AMOUNT_ABOVE_OUTSTANDING", details={"outstanding_paise": outstanding})
        # Short enough to read out to support; the operation id stays the record.
        reference = "APP" + op.operation_id.rsplit("_", 1)[-1][-10:].upper()
        service = BillingService(session)
        result = service.receive_repayment(
            account.account_id, amount_paise=payload.amount_paise,
            channel=f"APP_{payload.method}",
            external_ref=reference, operation_id=op.operation_id)
        after = service.ledger.balance(account.account_id)
        return {"account_id": account.account_id, "reference": reference,
                "method": payload.method, "method_label": PAY_METHODS[payload.method],
                "amount_paise": payload.amount_paise,
                "allocated_paise": result.get("allocated_paise", 0),
                "outstanding_paise": after.total_outstanding_paise,
                "paid_at": datetime.now(UTC).isoformat()}

    return run_operation(session, operation_type="REPAYMENT", key=key,
                         payload={"account_id": account.account_id,
                                  "channel": f"APP_{payload.method}",
                                  "amount_paise": payload.amount_paise},
                         actor_name=_actor(customer), account_id=account.account_id, fn=work)


# ---------------------------------------------------------------------------
# Cards
# ---------------------------------------------------------------------------
def _card_for(session: Session, customer: Customer, card_id: str) -> Card:
    card = session.get(Card, card_id)
    account = session.get(Account, card.account_id) if card else None
    if not card or not account or account.customer_id != customer.customer_id:
        raise NotFound("Card not found")
    return card


def _active_card_codes(session: Session, card: Card) -> list[tuple[AppliedBlockCode, str]]:
    rows = session.execute(
        select(AppliedBlockCode, BlockCode.block_code_alias_name)
        .join(BlockCode, BlockCode.block_code_id == AppliedBlockCode.block_code_id)
        .where(AppliedBlockCode.account_id == card.account_id,
               AppliedBlockCode.card_id == card.card_id,
               AppliedBlockCode.block_code_level == "CARD",
               AppliedBlockCode.status == "ACTIVE"))
    return [(applied, alias) for applied, alias in rows]


def _require_code(session: Session, card: Card, alias: str) -> None:
    """Refuse in the customer's words if the program has no such block code."""
    try:
        BlockCodeService(session).definition(card.program_id, alias)
    except NotFound:
        raise ApiError("This can't be done in the app for this card. Call support.",
                       code="CARD_ACTION_UNAVAILABLE", status_code=409,
                       details={"alias": alias}) from None


def _card_view(session: Session, card: Card) -> dict:
    aliases = [alias for _, alias in _active_card_codes(session, card)]
    frozen_by_you = FREEZE_ALIAS in aliases
    usable = card.card_status not in ("PERM_BLOCKED", "EXPIRED")
    return {
        "card_id": card.card_id, "last4": card.card_last_four_digits,
        "network": card.card_network, "category": card.card_category,
        "variant": card.card_variant, "name": card.card_customer_name,
        "expiry": card.card_expiry_date.strftime("%m/%y"),
        "status": card.card_status,
        "frozen": frozen_by_you,
        # A block the bank put on (fraud, collections) is not the customer's to
        # lift; the app says so instead of offering a switch that will fail.
        "held_by_bank": any(a != FREEZE_ALIAS for a in aliases),
        "usable": usable,
        "replaces": card.replaced_card_id,
        "controls": {f: bool(getattr(card, f)) for f in CONTROL_FIELDS},
        **CardPinService(session).status(card.card_id),
    }


@router.get("/accounts/{account_id}/cards", summary="Cards on the account")
def cards(account_id: str, customer: Customer = Depends(consumer_customer),
          session: Session = Depends(db)):
    account = _account_for(session, customer, account_id)
    rows = CardService(session).list_for_account(account.account_id)
    # Live cards first, then the ones that were replaced or closed.
    rows.sort(key=lambda c: (c.card_status in ("PERM_BLOCKED", "EXPIRED"),
                             -(c.created_at.timestamp() if c.created_at else 0)))
    return {"items": [_card_view(session, c) for c in rows], "count": len(rows)}


@router.post("/cards/{card_id}/freeze", summary="Freeze the card for now")
def freeze(card_id: str, customer: Customer = Depends(consumer_customer),
           session: Session = Depends(db), key: str | None = Depends(idempotency_key)):
    card = _card_for(session, customer, card_id)

    def work(op):
        if card.card_status in ("PERM_BLOCKED", "EXPIRED"):
            raise Conflict("This card can't be used any more.", code="CARD_NOT_USABLE")
        if any(alias == FREEZE_ALIAS for _, alias in _active_card_codes(session, card)):
            # Already frozen: nothing to do.
            return {"account_id": card.account_id, **_card_view(session, card)}
        _require_code(session, card, FREEZE_ALIAS)
        BlockCodeService(session).apply(
            account_id=card.account_id, alias=FREEZE_ALIAS,
            reason="Frozen by the customer in the app", actor=_actor(customer),
            level="CARD", card_id=card.card_id)
        session.flush()
        return {"account_id": card.account_id, **_card_view(session, card)}

    return run_operation(session, operation_type="CARD_BLOCK", key=key,
                         payload={"card_id": card.card_id, "mode": "TEMPORARY",
                                  "channel": "APP"},
                         actor_name=_actor(customer), account_id=card.account_id, fn=work)


@router.post("/cards/{card_id}/unfreeze", summary="Unfreeze a card you froze")
def unfreeze(card_id: str, customer: Customer = Depends(consumer_customer),
             session: Session = Depends(db)):
    card = _card_for(session, customer, card_id)
    service = BlockCodeService(session)
    released = 0
    for applied, alias in _active_card_codes(session, card):
        if alias != FREEZE_ALIAS:
            continue
        try:
            service.remove(applied.applied_block_code_id,
                           reason="Unfrozen by the customer in the app",
                           actor=_actor(customer))
            released += 1
        except PolicyDenied:
            pass
    session.commit()
    view = _card_view(session, card)
    if not released and view["held_by_bank"]:
        raise Conflict("This card is on hold by the bank. Call support to lift it.",
                       code="CARD_HELD_BY_BANK")
    return view


class ControlsIn(BaseModel):
    domestic_atm: bool | None = None
    domestic_pos: bool | None = None
    domestic_ecom: bool | None = None
    domestic_contactless: bool | None = None
    international_atm: bool | None = None
    international_pos: bool | None = None
    international_ecom: bool | None = None
    international_contactless: bool | None = None
    upi_enabled: bool | None = None


@router.patch("/cards/{card_id}/controls", summary="Turn card uses on or off")
def controls(card_id: str, payload: ControlsIn,
             customer: Customer = Depends(consumer_customer),
             session: Session = Depends(db)):
    card = _card_for(session, customer, card_id)
    changes = payload.model_dump(exclude_none=True)
    if not changes:
        raise ValidationFailed("Choose a setting to change.", code="NO_CHANGES")
    CardService(session).update_controls(card.card_id, **changes)
    from cms.services.ledger import record_operation

    record_operation(session, "CARD_CONTROLS", actor=_actor(customer),
                     account_id=card.account_id, payload={"card_id": card.card_id,
                                                         **changes},
                     result={"card_id": card.card_id})
    session.commit()
    return _card_view(session, card)


class PinIn(BaseModel):
    pin: str = Field(min_length=4, max_length=4, pattern=r"^[0-9]{4}$")
    current_pin: str | None = Field(default=None, min_length=4, max_length=4,
                                    pattern=r"^[0-9]{4}$")


@router.put("/cards/{card_id}/pin", summary="Set or change the card PIN")
def set_pin(card_id: str, payload: PinIn, customer: Customer = Depends(consumer_customer),
            session: Session = Depends(db)):
    card = _card_for(session, customer, card_id)
    result = CardPinService(session).set_pin(card.card_id, payload.pin,
                                             current_pin=payload.current_pin,
                                             actor=_actor(customer))
    if not result["changed"]:
        session.commit()  # keep the attempt count; the refusal below rolls back
        raise ValidationFailed(result["message"], code=result["code"],
                               details={"attempts_left": result["attempts_left"]})
    from cms.services.ledger import record_operation

    # The PIN itself is never recorded, only that it changed.
    record_operation(session, "CARD_PIN_SET", actor=_actor(customer),
                     account_id=card.account_id,
                     payload={"card_id": card.card_id, "first_time": result["first_time"]},
                     result={"card_id": card.card_id})
    session.commit()
    return _card_view(session, card)


class LostIn(BaseModel):
    reason: Literal["LOST", "STOLEN", "DAMAGED"]
    replace: bool = True


@router.post("/cards/{card_id}/report", status_code=201,
             summary="Report a card lost, stolen or damaged and block it for good")
def report_card(card_id: str, payload: LostIn,
                customer: Customer = Depends(consumer_customer),
                session: Session = Depends(db), key: str | None = Depends(idempotency_key)):
    card = _card_for(session, customer, card_id)

    def work(op):
        if card.card_status in ("PERM_BLOCKED", "EXPIRED"):
            raise Conflict("This card is already blocked for good.", code="CARD_NOT_USABLE")
        _require_code(session, card, LOST_ALIAS)
        reason = f"Reported {payload.reason.lower()} by the customer in the app"
        new_card = None
        if payload.replace:
            # replace() checks the account may get a new card before it blocks
            # the old one, so a refusal leaves the old card as it was.
            new_card = CardService(session).replace(card.card_id, reason=reason,
                                                    operation_id=op.operation_id)
        BlockCodeService(session).apply(
            account_id=card.account_id, alias=LOST_ALIAS, reason=reason,
            actor=_actor(customer), level="CARD", card_id=card.card_id,
            allow_permanent=True)
        session.flush()
        return {"account_id": card.account_id, "blocked": _card_view(session, card),
                "replacement": _card_view(session, new_card) if new_card else None}

    return run_operation(session, operation_type="CARD_BLOCK", key=key,
                         payload={"card_id": card.card_id, "mode": "PERMANENT",
                                  "reason": payload.reason, "replace": payload.replace,
                                  "channel": "APP"},
                         actor_name=_actor(customer), account_id=card.account_id, fn=work)


# ---------------------------------------------------------------------------
# Statement PDF
# ---------------------------------------------------------------------------
@router.get("/accounts/{account_id}/bills/{bill_id}/statement.pdf",
            response_class=FileResponse, summary="Download the statement PDF")
def statement_pdf(account_id: str, bill_id: str,
                  customer: Customer = Depends(consumer_customer),
                  session: Session = Depends(db)):
    account = _account_for(session, customer, account_id)
    bill = BillingService(session).get(bill_id)
    if bill.account_id != account.account_id:
        raise NotFound("Statement not found")
    path = Path(bill.statement_pdf_path) if bill.statement_pdf_path else None
    if not path or not path.exists():
        raise Conflict("This statement isn't ready to download yet. Try again later.",
                       code="STATEMENT_NOT_READY")
    return FileResponse(str(path), media_type="application/pdf",
                        filename=f"unhold-statement-{bill.bill_reference}.pdf")


# ---------------------------------------------------------------------------
# Disputes and requests
# ---------------------------------------------------------------------------
DISPUTE_REASONS = {
    "NOT_RECOGNISED": "I don't recognise this transaction",
    "CHARGED_TWICE": "I was charged more than once",
    "NOT_RECEIVED": "I didn't receive the goods or service",
    "WRONG_AMOUNT": "The amount is wrong",
    "REFUND_NOT_RECEIVED": "I was promised a refund that never came",
    "CANCELLED": "I cancelled but was still charged",
}


class DisputeIn(BaseModel):
    reason: Literal[tuple(DISPUTE_REASONS)]  # type: ignore[valid-type]
    amount_paise: int | None = Field(default=None, gt=0)
    details: str | None = Field(default=None, max_length=300)


@router.post("/accounts/{account_id}/transactions/{entry_id}/dispute", status_code=201,
             summary="Dispute a transaction")
def dispute(account_id: str, entry_id: str, payload: DisputeIn,
            customer: Customer = Depends(consumer_customer),
            session: Session = Depends(db), key: str | None = Depends(idempotency_key)):
    account = _account_for(session, customer, account_id)
    entry = session.get(LedgerEntry, entry_id)
    if not entry or entry.account_id != account.account_id:
        raise NotFound("Transaction not found")
    if (entry.entry_direction != "D" or entry.reversal_of
            or entry.ledger_code not in ("PRINCIPAL", "CASH_PRINCIPAL")):
        raise Conflict("Only purchases and cash withdrawals can be disputed.",
                       code="ENTRY_NOT_DISPUTABLE")
    amount = payload.amount_paise or entry.transaction_amount_paise
    reason = DISPUTE_REASONS[payload.reason]
    if payload.details:
        reason = f"{reason}. {payload.details.strip()}"

    def work(op):
        open_one = session.scalar(select(Dispute).where(
            Dispute.entry_id == entry.entry_id, Dispute.dispute_status == "OPEN"))
        if open_one:
            raise Conflict("You've already disputed this transaction. Track it under Requests.",
                           code="DISPUTE_ALREADY_OPEN",
                           details={"dispute_id": open_one.dispute_id})
        row = DisputeService(session).open(
            account.account_id, amount_paise=amount, entry_id=entry.entry_id,
            stage="CHARGEBACK", reason=reason[:240], operation_id=op.operation_id)
        return {"account_id": account.account_id, **_dispute_view(row)}

    return run_operation(session, operation_type="DISPUTE_OPEN", key=key,
                         payload={"account_id": account.account_id,
                                  "entry_id": entry.entry_id, "amount_paise": amount,
                                  "reason": payload.reason, "channel": "APP"},
                         actor_name=_actor(customer), account_id=account.account_id, fn=work)


def _dispute_view(d: Dispute) -> dict:
    raw = s.dispute(d)
    return {"kind": "DISPUTE", "id": d.dispute_id, "entry_id": d.entry_id,
            "title": "Dispute", "detail": d.reason, "status": raw["status"],
            "amount_paise": d.amount_paise, "opened_at": raw["opened_at"],
            "closed_at": raw["resolved_at"],
            "outcome": d.resolution_reason}


@router.get("/accounts/{account_id}/requests", summary="Your disputes and service requests")
def requests(account_id: str, customer: Customer = Depends(consumer_customer),
             session: Session = Depends(db)):
    account = _account_for(session, customer, account_id)
    disputes = [_dispute_view(d) for d in DisputeService(session).list(account.account_id)]
    srs = list(session.scalars(
        select(ServiceRequest)
        .where(ServiceRequest.customer_id == customer.customer_id,
               or_(ServiceRequest.account_id == account.account_id,
                   ServiceRequest.account_id.is_(None)))
        .order_by(ServiceRequest.created_at.desc()).limit(50)))
    items = disputes + [{
        "kind": "REQUEST", "id": r.service_request_id,
        "number": r.request_number, "title": r.subject,
        "detail": r.service_request_type, "status": r.service_request_status,
        "opened_at": r.created_at.isoformat() if r.created_at else None,
        "closed_at": r.resolved_at.isoformat() if r.resolved_at else None,
        "due_at": r.sla_due_at.isoformat() if r.sla_due_at else None,
        "outcome": r.resolution_reason,
    } for r in srs]
    items.sort(key=lambda i: i["opened_at"] or "", reverse=True)
    return {"items": items, "count": len(items)}


# ---------------------------------------------------------------------------
# Rewards
# ---------------------------------------------------------------------------
class RedeemIn(BaseModel):
    points: int = Field(gt=0, le=100_000_000)


@router.post("/accounts/{account_id}/rewards/redeem", status_code=201,
             summary="Redeem points as a statement credit")
def redeem(account_id: str, payload: RedeemIn,
           customer: Customer = Depends(consumer_customer),
           session: Session = Depends(db), key: str | None = Depends(idempotency_key)):
    account = _account_for(session, customer, account_id)

    def work(op):
        result = RewardService(session).redeem(account.account_id, points=payload.points,
                                               actor=_actor(customer),
                                               operation_id=op.operation_id)
        return {"account_id": account.account_id, **result}

    return run_operation(session, operation_type="REWARD_REDEEM", key=key,
                         payload={"account_id": account.account_id,
                                  "points": payload.points, "channel": "APP"},
                         actor_name=_actor(customer), account_id=account.account_id, fn=work)


# ---------------------------------------------------------------------------
# Convert a purchase to EMI
# ---------------------------------------------------------------------------
def _loan_offer(session: Session, account: Account) -> dict:
    """What this account may convert: the policy bounds, or why it can't."""
    from cms.services.sr_policy import ServiceRequestPolicyService

    service = LoanService(session)
    try:
        policy = service.loan_policy(account.program_id)
    except PolicyDenied as exc:
        return {"eligible": False, "message": "EMI conversion isn't offered on this card.",
                "code": exc.code}
    gate = ServiceRequestPolicyService(session).evaluate(account.account_id,
                                                         "LOAN_CONVERSION")
    if not gate["permitted"]:
        return {"eligible": False, "code": gate.get("reason_code"),
                "message": gate.get("summary") or "EMI conversion isn't available right now."}
    rules = policy.rules
    ladder = rules.get("tenures") or []
    if ladder:
        tenures = [{"months": int(r["months"]), "apr_bp": int(r["apr_bp"])} for r in ladder]
    else:
        lo, hi = int(rules.get("min_tenure_months", 3)), int(rules.get("max_tenure_months", 36))
        tenures = [{"months": m, "apr_bp": None} for m in (3, 6, 9, 12, 18, 24, 36)
                   if lo <= m <= hi]
    return {"eligible": True, "min_amount_paise": int(rules["min_amount_paise"]),
            "max_amount_paise": int(rules["max_amount_paise"]), "tenures": tenures}


@router.get("/accounts/{account_id}/emi-offers",
            summary="Purchases you can convert to EMI, and the tenures on offer")
def emi_offers(account_id: str, customer: Customer = Depends(consumer_customer),
               session: Session = Depends(db)):
    account = _account_for(session, customer, account_id)
    offer = _loan_offer(session, account)
    if not offer["eligible"]:
        return {**offer, "items": []}
    converted: set[str] = set()
    for loan in session.scalars(select(Loan).where(Loan.account_id == account.account_id,
                                                   Loan.source_entry_ids.is_not(None))):
        converted.update(loan.source_entry_ids or [])
    reversed_ids = set(session.scalars(select(LedgerEntry.reversal_of).where(
        LedgerEntry.account_id == account.account_id,
        LedgerEntry.reversal_of.is_not(None))))
    rows = session.scalars(
        select(LedgerEntry).where(
            LedgerEntry.account_id == account.account_id,
            LedgerEntry.ledger_code == "PRINCIPAL", LedgerEntry.entry_direction == "D",
            LedgerEntry.component == "PURCHASE", LedgerEntry.reversal_of.is_(None),
            LedgerEntry.transaction_amount_paise >= offer["min_amount_paise"],
            LedgerEntry.transaction_amount_paise <= offer["max_amount_paise"])
        .order_by(LedgerEntry.value_date.desc()).limit(60))
    items = [{"entry_id": e.entry_id, "date": e.value_date.isoformat(),
              "merchant": e.merchant_name, "narrative": e.narrative,
              "amount_paise": e.transaction_amount_paise, "billed": e.is_billed}
             for e in rows
             if e.entry_id not in converted and e.entry_id not in reversed_ids]
    return {**offer, "items": items[:30]}


class EmiQuoteIn(BaseModel):
    entry_id: str = Field(min_length=1, max_length=40)
    tenure_months: int = Field(ge=1, le=60)


@router.post("/accounts/{account_id}/emi/quote", status_code=201,
             summary="Price a purchase as EMIs")
def emi_quote(account_id: str, payload: EmiQuoteIn,
              customer: Customer = Depends(consumer_customer),
              session: Session = Depends(db)):
    account = _account_for(session, customer, account_id)
    offer = _loan_offer(session, account)
    if not offer["eligible"]:
        raise PolicyDenied(offer["message"], code=offer.get("code") or "EMI_NOT_OFFERED")
    entry = session.get(LedgerEntry, payload.entry_id)
    if not entry or entry.account_id != account.account_id:
        raise NotFound("Transaction not found")
    quote = LoanService(session).quote_conversion(
        account.account_id, entry_ids=[entry.entry_id], tenure_months=payload.tenure_months)
    session.commit()
    p = quote.payload
    return {"quote_id": quote.quote_id, "expires_at": quote.expires_at.isoformat(),
            "principal_paise": p["principal_paise"], "tenure_months": p["tenure_months"],
            "roi_bp": p["roi_bp"], "emi_paise": p["emi_amount_paise"],
            "interest_paise": p["total_interest_paise"],
            "gst_paise": p["gst_on_interest_paise"],
            "total_paise": p["total_payable_paise"],
            "processing_fee_code": p.get("processing_fee_code")}


class EmiConvertIn(BaseModel):
    quote_id: str = Field(min_length=1, max_length=40)
    accept_terms: bool


@router.post("/accounts/{account_id}/emi", status_code=201,
             summary="Convert a purchase to EMI against a quote you accepted")
def emi_convert(account_id: str, payload: EmiConvertIn,
                customer: Customer = Depends(consumer_customer),
                session: Session = Depends(db), key: str | None = Depends(idempotency_key)):
    account = _account_for(session, customer, account_id)
    if not payload.accept_terms:
        raise ValidationFailed("Accept the EMI terms to continue.", code="CONSENT_REQUIRED")
    consent_ref = f"APP-{customer.customer_id}-{int(datetime.now(UTC).timestamp())}"

    def work(op):
        loan = LoanService(session).convert(account.account_id, quote_id=payload.quote_id,
                                            consent_ref=consent_ref,
                                            operation_id=op.operation_id)
        return {"account_id": account.account_id, "loan_id": loan.loan_id,
                "number": loan.loan_number, "emi_paise": loan.emi_amount_paise,
                "tenure_months": loan.tenure_months}

    return run_operation(session, operation_type="LOAN_CONVERT", key=key,
                         payload={"account_id": account.account_id,
                                  "quote_id": payload.quote_id, "channel": "APP"},
                         actor_name=_actor(customer), account_id=account.account_id, fn=work)


# ---------------------------------------------------------------------------
# Profile and language
# ---------------------------------------------------------------------------
def _mask_email(value: str | None) -> str | None:
    if not value or "@" not in value:
        return None
    name, domain = value.split("@", 1)
    return f"{name[:2]}{'•' * max(len(name) - 2, 1)}@{domain}"


@router.get("/profile", summary="Your details and preferences")
def profile(customer: Customer = Depends(consumer_customer),
            session: Session = Depends(db)):
    from cms.services.otp import mask_mobile

    lang = languages.get(customer.customer_preferred_language)
    return {"name": customer.customer_full_name, "cif": customer.customer_cif,
            "mobile": mask_mobile(customer.customer_mobile_number),
            "email": _mask_email(customer.customer_email_id),
            "language": lang.code, "language_label": lang.label,
            "languages": languages.as_list()}


class LanguageIn(BaseModel):
    language: str = Field(min_length=2, max_length=20)


@router.put("/profile/language", summary="Change your preferred language")
def set_language(payload: LanguageIn, customer: Customer = Depends(consumer_customer),
                 session: Session = Depends(db)):
    account = session.scalar(select(Account).where(
        Account.customer_id == customer.customer_id).limit(1))
    if not account:
        raise ApiError("There's no account to save this against.", code="NO_ACCOUNT",
                       status_code=409)
    result = PreferenceService(session).set_language(account.account_id, payload.language,
                                                     actor=_actor(customer))
    session.commit()
    return {"language": result["language"], "language_label": result["label"]}
