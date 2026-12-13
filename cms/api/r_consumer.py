"""Consumer app API.

The customer-facing surface, deliberately separate from the operator APIs:

* **Sign-in is the registered mobile number only** (no password, no OTP): this is
  a simulation. It is switched by ``CMS_CONSUMER_PHONE_LOGIN``, on by default only
  in local and test. The token it issues is signed and short-lived, and every
  route checks the caller owns the account it touches.
* **Self-service** (payments, cards, disputes, EMI, rewards, profile) lives in
  ``r_consumer_actions``; this module holds sign-in, reads and the support call.

Routes live under ``/api/app/v1`` and are served by the same process as the
console. The customer UI is static files under ``/app``.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, Query, WebSocket
from pydantic import BaseModel, Field
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from cms.api.deps import db
from cms.core.config import settings
from cms.core.errors import ApiError, NotFound
from cms.core.ids import new
from cms.domain.chart import MAIN_LEDGER_CODES
from cms.models import (
    Account,
    BillLine,
    Customer,
    LedgerEntry,
    Product,
    Program,
    VoiceAgent,
    VoiceSession,
    VoiceTurn,
)

#: What the customer sees in Activity: the main-ledger (customer) side of each
#: voucher, the same rows the console calls "customer side". The other leg
#: (merchant payable, income, expense) is the bank's and would duplicate every
#: row. Reward points are not money owed or paid, so they get their own card.
VISIBLE_CODES = MAIN_LEDGER_CODES
#: Money received (payments, redeemed points) lands here first, then is applied.
RECEIPT_CODE = "REPAYMENT"
from cms.services.billing import BillingService
from cms.services.ledger import LedgerService
from cms.services.limits import LimitsService
from cms.services.loans import LoanService
from cms.services.rewards import RewardService

router = APIRouter(prefix="/app/v1", tags=["Consumer App"])
logger = logging.getLogger(__name__)

TOKEN_TTL_SECONDS = 12 * 60 * 60
#: Mobile-only sign-in and the seeded-customer list. Off outside local and test
#: unless CMS_CONSUMER_PHONE_LOGIN=1 is set explicitly.
DEMO_MODE = settings.consumer_phone_login


class Unauthorised(ApiError):
    status_code = 401
    code = "CONSUMER_UNAUTHORISED"


class LoginRequest(BaseModel):
    mobile: str = Field(min_length=10, max_length=15, pattern=r"^\+?[0-9]{10,15}$")


class MessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1000)


class CallRequest(BaseModel):
    account_id: str
    reason: str | None = Field(default=None, max_length=120)


def _secret() -> str:
    return settings.actor_secret or "unhold-consumer-dev-secret"


def _sign(payload: str) -> str:
    return hmac.new(_secret().encode(), payload.encode(), hashlib.sha256).hexdigest()


def issue_token(customer_id: str) -> str:
    body = base64.urlsafe_b64encode(json.dumps(
        {"cid": customer_id, "exp": int(time.time()) + TOKEN_TTL_SECONDS}
    ).encode()).decode().rstrip("=")
    return f"{body}.{_sign(body)}"


def read_token(token: str) -> str:
    try:
        body, signature = token.split(".", 1)
        if not hmac.compare_digest(signature, _sign(body)):
            raise ValueError("bad signature")
        padded = body + "=" * (-len(body) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded))
        if int(claims["exp"]) < int(time.time()):
            raise ValueError("expired")
        return str(claims["cid"])
    except Exception:
        raise Unauthorised("Your session has ended. Sign in again.") from None


def consumer_customer(
    x_consumer_token: str | None = Header(default=None, alias="X-Consumer-Token"),
    session: Session = Depends(db),
) -> Customer:
    if not x_consumer_token:
        raise Unauthorised("Sign in with your registered mobile number")
    customer = session.get(Customer, read_token(x_consumer_token))
    if not customer or customer.customer_status != "ACTIVE":
        raise Unauthorised("This customer is not active")
    return customer


def _account_for(session: Session, customer: Customer, account_id: str) -> Account:
    account = session.get(Account, account_id)
    if not account or account.customer_id != customer.customer_id:
        # Same response for "missing" and "not yours": the customer cannot probe
        # for other people's account ids.
        raise NotFound("Account not found")
    return account


def _account_brief(session: Session, account: Account) -> dict:
    limits = LimitsService(session).snapshot(account.account_id)
    balance = LedgerService(session).balance(account.account_id)
    bills = BillingService(session).list_bills(account.account_id, limit=1)
    current = bills[0] if bills else None
    program = session.get(Program, account.program_id)
    product = session.get(Product, program.product_id) if program else None
    try:
        svc = RewardService(session)
        points = svc.balance(account.account_id) if svc.policy(account.program_id) else None
    except Exception:
        logger.exception("rewards summary failed for %s", account.account_id)
        points = None
    loan_svc = LoanService(session)
    active_loans = [l for l in loan_svc.list_loans(account.account_id) if l.loan_status == "ACTIVE"]
    return {
        "account_id": account.account_id, "number": account.account_number,
        "program_id": account.program_id,
        "program_name": program.program_name if program else None,
        # CREDIT_CARD, CREDIT_LINE or PERSONAL_LOAN: decides which home the app shows.
        "product_type": product.product_type if product else None,
        "reward_points": points,
        # Whether the program lends against purchases, so the app only offers
        # "Convert to EMI" where it can work.
        "emi_offered": bool(product and product.product_type != "PERSONAL_LOAN"
                            and loan_svc.policies.loan_policy(account.program_id)),
        "active_loans_count": len(active_loans),
        "monthly_emi_paise": sum(int(l.emi_amount_paise or 0) for l in active_loans),
        "loans_outstanding_paise": sum(int(l.outstanding_principal_paise or 0) for l in active_loans),
        "status": account.account_status, "lifecycle": account.account_lifecycle,
        "currency": account.currency,
        "total_paise": limits["total_paise"], "used_paise": limits["used_paise"],
        "available_paise": limits["open_to_buy_paise"],
        "cash_available_paise": limits["cash_open_to_buy_paise"],
        "outstanding_paise": balance.total_outstanding_paise,
        "billed_paise": balance.billed_outstanding_paise,
        "unbilled_paise": balance.unbilled_outstanding_paise,
        "next_due": {
            "bill_id": current.bill_id, "number": current.bill_reference,
            "statement_date": current.statement_date.isoformat(),
            "due_date": current.payment_due_date.isoformat(),
            "total_due_paise": current.total_amount_due_paise,
            "minimum_due_paise": current.minimum_amount_due_paise,
            "paid_paise": current.amount_paid_paise,
            "status": current.bill_status,
        } if current else None,
    }


def _customer_payload(customer: Customer) -> dict:
    return {"customer_id": customer.customer_id, "name": customer.customer_full_name,
            "cif": customer.customer_cif, "mobile": customer.customer_mobile_number}


@router.post("/login", summary="Sign in with the registered mobile number")
def login(payload: LoginRequest, session: Session = Depends(db)):
    if not DEMO_MODE:
        raise ApiError("Sign-in is not available in this environment",
                       code="CONSUMER_LOGIN_DISABLED", status_code=403)
    mobile = payload.mobile.lstrip("+")[-10:]
    customer = session.scalar(
        select(Customer).where(Customer.customer_mobile_number == mobile,
                               Customer.customer_status == "ACTIVE").limit(1))
    if not customer:
        raise NotFound("No account is registered with that mobile number",
                       code="CONSUMER_NOT_FOUND")
    accounts = list(session.scalars(
        select(Account).where(Account.customer_id == customer.customer_id)))
    return {"token": issue_token(customer.customer_id),
            "customer": _customer_payload(customer),
            "accounts": [_account_brief(session, a) for a in accounts]}


@router.get("/me", summary="The signed-in customer and their accounts")
def me(customer: Customer = Depends(consumer_customer),
       session: Session = Depends(db)):
    accounts = list(session.scalars(
        select(Account).where(Account.customer_id == customer.customer_id)))
    return {"customer": _customer_payload(customer),
            "accounts": [_account_brief(session, a) for a in accounts]}


@router.get("/accounts/{account_id}/transactions", summary="Recent activity")
def transactions(account_id: str, q: str | None = None,
                 limit: int = Query(default=50, le=200), offset: int = 0,
                 customer: Customer = Depends(consumer_customer),
                 session: Session = Depends(db)):
    account = _account_for(session, customer, account_id)
    # Filtered in the query, before limit/offset: filtering afterwards returned
    # short pages (a 5-row request gave 3) and made paging skip rows.
    stmt = _activity_query(account.account_id)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(LedgerEntry.transaction_code.ilike(like),
                              LedgerEntry.narrative.ilike(like),
                              LedgerEntry.merchant_name.ilike(like)))
    entries = list(session.scalars(
        stmt.order_by(LedgerEntry.posted_at.desc(), LedgerEntry.entry_id.desc())
        .limit(limit).offset(offset)))
    return {"items": [_txn(e) for e in entries], "count": len(entries)}


def _applying_vouchers(account_id: str):
    """Vouchers that spend money already received (a payment, a redemption)
    against what is owed: they debit the repayment ledger."""
    return select(LedgerEntry.voucher_id).where(
        LedgerEntry.account_id == account_id,
        LedgerEntry.ledger_code == RECEIPT_CODE, LedgerEntry.entry_direction == "D")


def _activity_query(account_id: str):
    """One row per thing the customer did or was charged.

    Money in shows once, as the receipt, for its full amount. The credits that
    apply it to each bill and component are bookkeeping: listing them turned one
    payment into several "repayment applied to bill 2" rows.
    """
    return select(LedgerEntry).where(
        LedgerEntry.account_id == account_id,
        or_(and_(LedgerEntry.ledger_code.in_(VISIBLE_CODES),
                 or_(LedgerEntry.entry_direction == "D",
                     LedgerEntry.voucher_id.not_in(_applying_vouchers(account_id)))),
            and_(LedgerEntry.ledger_code == RECEIPT_CODE,
                 LedgerEntry.entry_direction == "C")))


def _txn(e: LedgerEntry) -> dict:
    receipt = e.ledger_code == RECEIPT_CODE
    return {
        # A plain name for money in; everything else is named by merchant or narrative.
        "label": (("Reward points redeemed" if e.component == "REWARD" else "Payment received")
                  if receipt else None),
        "receipt": receipt,
        "entry_id": e.entry_id, "number": e.transaction_number,
        "date": e.value_date.isoformat(), "code": e.transaction_code,
        "type": e.transaction_type, "direction": e.entry_direction,
        "amount_paise": e.transaction_amount_paise,
        "due_paise": e.due_amount_paise,
        "merchant": e.merchant_name, "narrative": e.narrative,
        "billed": e.is_billed, "bill_number": e.bill_number,
        # What the app may offer on this row; the action routes check again.
        "disputable": (e.entry_direction == "D" and not e.reversal_of
                       and e.ledger_code in ("PRINCIPAL", "CASH_PRINCIPAL")),
        "convertible": (e.entry_direction == "D" and not e.reversal_of
                        and e.ledger_code == "PRINCIPAL" and e.component == "PURCHASE"),
    }


@router.get("/accounts/{account_id}/transactions/{entry_id}",
            summary="One transaction")
def transaction(account_id: str, entry_id: str,
                customer: Customer = Depends(consumer_customer),
                session: Session = Depends(db)):
    account = _account_for(session, customer, account_id)
    # A direct lookup by id or transaction number (the old version scanned the
    # last 2,000 postings and missed anything older). The bank's side of a
    # voucher is not the customer's to open.
    if entry_id.isdigit():
        entry = session.scalar(select(LedgerEntry).where(
            LedgerEntry.transaction_number == int(entry_id)))
    else:
        entry = session.get(LedgerEntry, entry_id)
    visible = entry is not None and session.scalar(
        _activity_query(account.account_id).where(LedgerEntry.entry_id == entry.entry_id))
    if not visible:
        raise NotFound("Transaction not found")
    return {**_txn(entry), "posted_at": entry.posted_at.isoformat(),
            "cycle_number": entry.billing_cycle_number}


@router.get("/accounts/{account_id}/bills", summary="Statements")
def bills(account_id: str, customer: Customer = Depends(consumer_customer),
          session: Session = Depends(db)):
    account = _account_for(session, customer, account_id)
    rows = BillingService(session).list_bills(account.account_id, limit=24)
    return {"items": [{
        "bill_id": b.bill_id, "number": b.bill_reference,
        "statement_date": b.statement_date.isoformat(),
        "due_date": b.payment_due_date.isoformat(),
        "total_paise": b.total_amount_due_paise,
        "minimum_paise": b.minimum_amount_due_paise,
        "paid_paise": b.amount_paid_paise, "status": b.bill_status,
    } for b in rows], "count": len(rows)}


@router.get("/accounts/{account_id}/bills/{bill_id}", summary="One statement")
def bill(account_id: str, bill_id: str,
         customer: Customer = Depends(consumer_customer),
         session: Session = Depends(db)):
    account = _account_for(session, customer, account_id)
    row = BillingService(session).get(bill_id)
    if row.account_id != account.account_id:
        raise NotFound("Statement not found")
    # Bill has no `lines` relationship; the old hasattr() check meant every
    # statement showed "No line items".
    lines = [{"component": line.bill_component, "description": line.description,
              "amount_paise": line.amount_paise}
             for line in session.scalars(select(BillLine).where(BillLine.bill_id == row.bill_id)
                                         .order_by(BillLine.created_at))]
    return {
        "bill_id": row.bill_id, "number": row.bill_reference,
        "statement_date": row.statement_date.isoformat(),
        "due_date": row.payment_due_date.isoformat(),
        "total_paise": row.total_amount_due_paise,
        "minimum_paise": row.minimum_amount_due_paise,
        "paid_paise": row.amount_paid_paise, "status": row.bill_status,
        "previous_paise": row.previous_balance_paise,
        "purchases_paise": row.purchases_paise,
        "fees_paise": row.fees_paise, "interest_paise": row.interest_paise,
        "taxes_paise": row.taxes_paise,
        "lines": lines,
    }


@router.get("/accounts/{account_id}/rewards", summary="Reward points balance and history")
def rewards(account_id: str, customer: Customer = Depends(consumer_customer),
            session: Session = Depends(db)):
    account = _account_for(session, customer, account_id)
    r = RewardService(session).summary(account.account_id)
    return {"offered": r["offered"], "points": r["points_balance"],
            "value_paise": r["cash_value_paise"],
            "min_redemption_points": r["min_redemption_points"],
            "items": [{"type": e["entry_type"], "points": e["points"],
                       "narrative": e["narrative"], "at": e["created_at"]}
                      for e in r["entries"][:50]]}


@router.get("/accounts/{account_id}/loans", summary="Loans and EMI plans")
def loans(account_id: str, customer: Customer = Depends(consumer_customer),
          session: Session = Depends(db)):
    account = _account_for(session, customer, account_id)
    service = LoanService(session)
    rows = service.list_loans(account.account_id)
    return {"items": [{
        "loan_id": l.loan_id, "number": l.loan_number, "type": l.loan_type,
        "status": l.loan_status, "principal_paise": l.principal_paise,
        "emi_paise": l.emi_amount_paise, "tenure_months": l.tenure_months,
        "roi_bp": l.roi_bp, "outstanding_paise": l.outstanding_principal_paise,
        "started_on": l.start_date.isoformat(),
    } for l in rows], "count": len(rows)}


@router.get("/accounts/{account_id}/loans/{loan_id}", summary="One loan and its EMI schedule")
def loan(account_id: str, loan_id: str,
         customer: Customer = Depends(consumer_customer),
         session: Session = Depends(db)):
    account = _account_for(session, customer, account_id)
    service = LoanService(session)
    row = service.get(loan_id)
    if row.account_id != account.account_id:
        raise NotFound("Loan not found")
    schedule = service.schedule(row.loan_id)
    return {
        "loan_id": row.loan_id, "number": row.loan_number, "type": row.loan_type,
        "status": row.loan_status, "principal_paise": row.principal_paise,
        "emi_paise": row.emi_amount_paise, "tenure_months": row.tenure_months,
        "roi_bp": row.roi_bp, "outstanding_paise": row.outstanding_principal_paise,
        "total_interest_paise": row.total_interest_paise,
        "started_on": row.start_date.isoformat(),
        "first_emi_on": row.first_emi_date.isoformat(),
        "schedule": [{
            "number": i.emi_number, "installment_no": i.installment_no,
            "due_date": i.due_date.isoformat(),
            "principal_paise": i.principal_paise,
            "interest_paise": i.interest_paise,
            "gst_paise": i.gst_paise,
            "total_paise": i.total_paise, "status": i.installment_status,
        } for i in schedule],
    }


# ---------------------------------------------------------------------------
# Support: a simulated call, answered by a voice agent
# ---------------------------------------------------------------------------
ELIGIBLE_AGENTS = (
    "adk.inbound",
    "adk.query_specialist",
    "adk.support_specialist",
    "adk.complaint_specialist",
    "adk.predue",
    "adk.collections",
)


def _agent_for(session: Session) -> VoiceAgent:
    """Return the active inbound coordinator of the voice harness (seeding the voice roster
    from docs/agents when it is empty). The call is answered by the harness, so it opens
    under the coordinator, as every harness call does."""
    from cms.seed import seed_voice_platform

    def find() -> VoiceAgent | None:
        return session.scalar(select(VoiceAgent).where(
            VoiceAgent.agent_code == "coordinator", VoiceAgent.agent_status == "ACTIVE"))

    agent = find()
    if not agent:
        seed_voice_platform(session)
        session.flush()
        agent = find()
    if not agent:
        raise ApiError("The support agents are not set up yet", code="AGENTS_NOT_SEEDED",
                       status_code=503)
    return agent


def _next_seq(session: Session, call_id: str) -> int:
    from sqlalchemy import func

    last = session.scalar(select(func.coalesce(func.max(VoiceTurn.sequence_no), 0))
                          .where(VoiceTurn.session_id == call_id))
    return int(last or 0) + 1


def _add_turn(session: Session, call_id: str, speaker: str, text: str) -> None:
    session.add(VoiceTurn(turn_id=new("voice_turn"), session_id=call_id,
                          sequence_no=_next_seq(session, call_id),
                          speaker=speaker, text=text,
                          spoken_at=datetime.now(UTC)))


def _call_state(session: Session, call: VoiceSession) -> dict:
    turns = list(session.scalars(
        select(VoiceTurn).where(VoiceTurn.session_id == call.voice_session_id)
        .order_by(VoiceTurn.sequence_no)))
    agent = session.get(VoiceAgent, call.agent_id)
    return {
        "call_id": call.voice_session_id, "status": call.session_status,
        "started_at": call.started_at.isoformat(),
        "ended_at": call.ended_at.isoformat() if call.ended_at else None,
        "agent": {"code": agent.agent_code, "name": agent.agent_name,
                  "persona": agent.persona} if agent else None,
        "turns": [{"speaker": t.speaker, "text": t.text,
                   "at": t.spoken_at.isoformat()} for t in turns],
    }


@router.post("/support/calls", status_code=201,
             summary="Start a simulated call with support")
def start_call(payload: CallRequest, customer: Customer = Depends(consumer_customer),
               session: Session = Depends(db)):
    account = _account_for(session, customer, payload.account_id)
    agent = _agent_for(session)
    call = VoiceSession(
        voice_session_id=new("voice_session"), agent_id=agent.voice_agent_id,
        customer_id=customer.customer_id, account_id=account.account_id,
        channel="APP_CHAT", direction="INBOUND", started_at=datetime.now(UTC),
        session_status="ACTIVE", intent=payload.reason or "SUPPORT",
        sentiment="NEUTRAL")
    session.add(call)
    session.flush()

    greeting = (f"Hi {customer.customer_first_name}, you're through to {agent.agent_name} "
                f"at Unhold support. I can see your account. How can I help today?")
    _add_turn(session, call.voice_session_id, "AGENT", greeting)
    session.commit()
    return {"call_id": call.voice_session_id, "agent": {"code": agent.agent_code,
                                                        "name": agent.agent_name,
                                                        "persona": agent.persona},
            "greeting": greeting}


@router.post("/support/calls/{call_id}/messages", summary="Say something to the agent")
async def say(call_id: str, payload: MessageRequest,
              customer: Customer = Depends(consumer_customer),
              session: Session = Depends(db)):
    call = session.get(VoiceSession, call_id)
    if not call or call.customer_id != customer.customer_id:
        raise NotFound("Call not found")
    if call.session_status != "ACTIVE":
        raise ApiError("This call has ended", code="CALL_ENDED", status_code=409)
    account_id = call.account_id
    session.close()

    import asyncio

    from agents.harness.llm import ModelFailed
    from agents.harness.orchestrator import run_turn
    from cms.api.r_unhold import _CHAT_TURN_TIMEOUT_S

    # The support call is an inbound call: it runs on the voice harness like /chat does. The
    # harness asks the caller to verify before any account detail or change (the app login
    # does not stand in for it).
    try:
        turn = await asyncio.wait_for(
            run_turn(account_id, payload.message, session_id=call_id, channel="APP_CHAT"),
            timeout=_CHAT_TURN_TIMEOUT_S)
    except TimeoutError:
        raise ApiError("The agent took too long to answer. Say it again.",
                       code="AGENT_TIMEOUT", status_code=504) from None
    except ModelFailed as exc:
        raise ApiError(str(exc), code="NO_MODEL_CONFIGURED", status_code=503) from None
    # Only what a caller would hear. Tool traces, internal agent names and
    # logged actions are the bank's record and stay in the console.
    return {"reply": turn.reply, "language": turn.language}


@router.post("/support/calls/{call_id}/end", summary="End the call")
def end_call(call_id: str, customer: Customer = Depends(consumer_customer),
             session: Session = Depends(db)):
    call = session.get(VoiceSession, call_id)
    if not call or call.customer_id != customer.customer_id:
        raise NotFound("Call not found")
    if call.session_status != "ACTIVE":
        return _call_state(session, call)
    now = datetime.now(UTC)
    call.ended_at = now
    call.duration_seconds = max(0, int((now - call.started_at).total_seconds()))
    call.session_status = "COMPLETED"
    call.outcome = call.outcome or "COMPLETED"
    session.commit()
    return _call_state(session, call)


@router.get("/support/calls/{call_id}", summary="Call transcript")
def get_call(call_id: str, customer: Customer = Depends(consumer_customer),
             session: Session = Depends(db)):
    call = session.get(VoiceSession, call_id)
    if not call or call.customer_id != customer.customer_id:
        raise NotFound("Call not found")
    return _call_state(session, call)


class RingRespondRequest(BaseModel):
    action: str = Field(..., pattern=r"^(ACCEPT|DECLINE|accept|decline)$")


@router.get("/support/incoming", summary="Poll for an incoming outbound call to this customer")
def poll_incoming_call(customer: Customer = Depends(consumer_customer)):
    from cms.services.ring import pending_for_relationship

    ring = pending_for_relationship(customer.relationship_id)
    return {"ring": ring.to_dict() if ring else None}


@router.post("/support/incoming/{ring_id}/respond", summary="Accept or decline an incoming outbound call")
def respond_incoming_call(
    ring_id: str,
    payload: RingRespondRequest,
    customer: Customer = Depends(consumer_customer),
):
    from cms.services.ring import respond_ring

    ring = respond_ring(ring_id, customer.relationship_id, payload.action)
    if not ring:
        raise NotFound("Incoming call not found or expired")
    return {"ok": True, "ring": ring.to_dict()}


@router.websocket("/support/live")
async def consumer_live_voice(
    websocket: WebSocket,
    token: str,
    account_id: str,
    mode: str = "INBOUND",
    task_id: str | None = None,
    language: str | None = None,
):
    """Real-time bidirectional Gemini Live voice call for an authenticated consumer
    (supports both inbound support calls and accepted outbound campaign calls)."""
    from agents.runtime import run_live_voice_session
    from cms.core.db import SessionLocal
    from cms.domain import languages as _languages

    try:
        customer_id = read_token(token)
    except ApiError:
        await websocket.close(code=4401)
        return

    session = SessionLocal()
    try:
        customer = session.get(Customer, customer_id)
        if not customer or customer.customer_status != "ACTIVE":
            await websocket.close(code=4401)
            return
        account = session.get(Account, account_id)
        if not account:
            await websocket.close(code=4404)
            return
        # Allow any account belonging to the signed-in customer or their relationship
        if account.customer_id != customer.customer_id:
            acct_cust = session.get(Customer, account.customer_id)
            if not acct_cust or acct_cust.relationship_id != customer.relationship_id:
                await websocket.close(code=4404)
                return
        caller_phone = customer.customer_mobile_number
        caller_name = customer.customer_full_name
        pref_lang = _languages.normalise(language) or customer.customer_preferred_language
    finally:
        session.close()

    await run_live_voice_session(
        websocket,
        account_id,
        mode=(mode or "INBOUND").upper(),
        task_id=task_id or None,
        caller_verified=True,
        caller_phone=caller_phone,
        caller_name=caller_name,
        language=pref_lang,
    )


@router.get("/demo-customers", summary="Seeded mobile numbers for the simulation")
def demo_customers(session: Session = Depends(db)):
    if not DEMO_MODE:
        raise NotFound("Not available")
    rows = list(session.scalars(select(Customer).where(
        Customer.customer_status == "ACTIVE").limit(6)))
    return {"items": [{"name": c.customer_full_name,
                       "mobile": c.customer_mobile_number} for c in rows]}
