from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from cms.api import serializers as s
from cms.api.deps import actor, db, idempotency_key, run_operation
from cms.core.errors import NotFound
from cms.schemas import (AuthorisationCreate, RefundCreate, ReversalCreate,
                         SettlementCreate, SurplusPayoutCreate)
from cms.services.authorisations import AuthorisationService, SettlementService
from cms.services.ledger import LedgerService

router = APIRouter(tags=["Transaction Management", "Authorisation", "Settlement"])


# ---- authorisation (no ledger effect) ------------------------------------
@router.post("/accounts/{account_id}/authorisations", status_code=201,
             summary="Authorise a spend - places a hold, posts nothing")
def authorise(account_id: str, payload: AuthorisationCreate,
              session: Session = Depends(db), actor_name: str = Depends(actor),
              key: str | None = Depends(idempotency_key)):
    def work(op):
        auth = AuthorisationService(session).authorise(
            account_id=account_id, amount_paise=payload.amount_paise,
            channel=payload.channel, card_id=payload.card_id,
            merchant_name=payload.merchant_name, mcc=payload.merchant_category_code,
            external_ref=payload.external_ref, operation_id=op.operation_id)
        return {"authorisation": s.authorisation(auth),
                "limits": s.limits(LedgerService(session).limits.get(account_id)),
                "ledger_effect": "none"}

    return run_operation(session, operation_type="AUTHORISE", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "account_id": account_id},
                         actor_name=actor_name, account_id=account_id, fn=work)


@router.get("/authorisations/{authorisation_id}", summary="Authorisation detail")
def get_authorisation(authorisation_id: str, session: Session = Depends(db)):
    return s.authorisation(AuthorisationService(session).get(authorisation_id))


@router.get("/accounts/{account_id}/authorisations", summary="Authorisations on an account")
def list_authorisations(account_id: str, limit: int = Query(default=50, le=200),
                        session: Session = Depends(db)):
    from sqlalchemy import select

    from cms.models import Authorisation

    rows = list(session.scalars(
        select(Authorisation).where(Authorisation.account_id == account_id)
        .order_by(Authorisation.authorised_at.desc()).limit(limit)))
    return {"items": [s.authorisation(a) for a in rows], "count": len(rows)}


# ---- settlement (the ledger event) ---------------------------------------
@router.post("/authorisations/{authorisation_id}/settle", status_code=201,
             summary="Settle an authorisation - posts principal to the ledger")
def settle(authorisation_id: str, payload: SettlementCreate,
           session: Session = Depends(db), actor_name: str = Depends(actor),
           key: str | None = Depends(idempotency_key)):
    def work(op):
        settlement = SettlementService(session).settle(
            authorisation_id,
            settled_amount_paise=payload.settled_amount_paise,
            batch_ref=payload.batch_ref, operation_id=op.operation_id)
        entries = LedgerService(session).entries_of(settlement.voucher_id)
        return {"settlement": s.settlement(settlement),
                "voucher_id": settlement.voucher_id,
                "entries": [s.entry(e) for e in entries]}

    return run_operation(session, operation_type="SETTLE", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "authorisation_id": authorisation_id},
                         actor_name=actor_name, account_id=None, fn=work)


@router.post("/settlements/{settlement_id}/refund", status_code=201,
             summary="Refund a settled transaction (posts back to principal)")
def refund_settlement(settlement_id: str, payload: RefundCreate,
                      session: Session = Depends(db), actor_name: str = Depends(actor),
                      key: str | None = Depends(idempotency_key)):
    def work(op):
        result = SettlementService(session).refund(
            settlement_id, amount_paise=payload.amount_paise, reason=payload.reason,
            operation_id=op.operation_id)
        entries = LedgerService(session).entries_of(result["voucher_id"])
        return {"refund": s.settlement(result["refund"]),
                "voucher_id": result["voucher_id"],
                "surplus_paise": result["surplus_paise"],
                "entries": [s.entry(e) for e in entries]}

    return run_operation(session, operation_type="SETTLEMENT_REFUND", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "settlement_id": settlement_id},
                         actor_name=actor_name, account_id=None, fn=work)


@router.get("/accounts/{account_id}/settlements", summary="Settlements and refunds")
def list_settlements(account_id: str, limit: int = Query(default=50, le=200),
                     session: Session = Depends(db)):
    from sqlalchemy import select as _select

    from cms.models import Settlement

    rows = list(session.scalars(
        _select(Settlement).where(Settlement.account_id == account_id)
        .order_by(Settlement.settled_at.desc()).limit(limit)))
    return {"items": [s.settlement(x) for x in rows], "count": len(rows)}


@router.get("/accounts/{account_id}/surplus",
            summary="Surplus balance and its movements")
def surplus(account_id: str, session: Session = Depends(db)):
    ledger = LedgerService(session)
    movements = [s.entry(e) for e in
                 ledger.entries(account_id, ledger_code="SURPLUS", limit=100)]
    return {"account_id": account_id,
            "surplus_paise": ledger.surplus(account_id),
            "movements": movements}


@router.post("/accounts/{account_id}/surplus/payout", status_code=201,
             summary="Refund the surplus back to the customer")
def payout_surplus(account_id: str, payload: SurplusPayoutCreate,
                   session: Session = Depends(db), actor_name: str = Depends(actor),
                   key: str | None = Depends(idempotency_key)):
    from cms.services.accounts import AccountService

    def work(op):
        account = AccountService(session).get(account_id)
        voucher = LedgerService(session).payout_surplus(
            account=account, amount_paise=payload.amount_paise, reason=payload.reason,
            operation_id=op.operation_id)
        return {"voucher_id": voucher.voucher_id,
                "surplus_paise": LedgerService(session).surplus(account_id),
                "entries": [s.entry(e)
                            for e in LedgerService(session).entries_of(voucher.voucher_id)]}

    return run_operation(session, operation_type="SURPLUS_PAYOUT", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "account_id": account_id},
                         actor_name=actor_name, account_id=account_id, fn=work)


@router.get("/settlements/{settlement_id}", summary="Settlement detail")
def get_settlement(settlement_id: str, session: Session = Depends(db)):
    return s.settlement(SettlementService(session).get(settlement_id))


@router.post("/settlements/{settlement_id}/reverse", summary="Reverse a settlement")
def reverse_settlement(settlement_id: str, payload: ReversalCreate,
                       session: Session = Depends(db),
                       actor_name: str = Depends(actor),
                       key: str | None = Depends(idempotency_key)):
    def work(op):
        return SettlementService(session).reverse(
            settlement_id, reason=payload.reason, operation_id=op.operation_id)

    return run_operation(session, operation_type="SETTLEMENT_REVERSE", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "settlement_id": settlement_id},
                         actor_name=actor_name, account_id=None, fn=work)


# ---- ledger ---------------------------------------------------------------
@router.get("/accounts/{account_id}/ledgers",
            summary="Every sub-ledger with debits, credits and balance")
def books(account_id: str, session: Session = Depends(db)):
    ledger = LedgerService(session)
    return {"account_id": account_id, "books": ledger.books(account_id),
            "consolidated": ledger.consolidated_books(account_id),
            "balance": ledger.balance(account_id).to_dict()}


@router.get("/accounts/{account_id}/ledgers/group/{group_code}",
            summary="One consolidated ledger group (MAIN, RETAIL, CASH, EMI_PRINCIPAL, FEES_CHARGES, GST, PAYMENTS, SURPLUS)")
def ledger_group(account_id: str, group_code: str, limit: int = Query(default=300, le=500),
                 session: Session = Depends(db)):
    ledger = LedgerService(session)
    book, entries = ledger.consolidated_entries(account_id, group_code, limit=limit)
    return {"book": book, "entries": [s.entry(e) for e in entries]}


@router.get("/accounts/{account_id}/ledgers/{ledger_code}",
            summary="One sub-ledger: its totals and entries")
def ledger_book(account_id: str, ledger_code: str, limit: int = Query(default=100, le=500),
                session: Session = Depends(db)):
    ledger = LedgerService(session)
    book = next((b for b in ledger.books(account_id)
                 if b["ledger_code"] == ledger_code), None)
    if not book:
        raise NotFound("ledger code not found", details={"ledger_code": ledger_code})
    # Individual ledgers carry no due amount: that belongs to the common ledger.
    return {"book": book,
            "entries": [s.ledger_line(e) for e in ledger.entries(
                account_id, ledger_code=ledger_code, limit=limit)]}


@router.get("/accounts/{account_id}/ledger",
            summary="The common ledger - every posting, all codes")
def common_ledger(account_id: str, ledger_code: str | None = None,
                  component: str | None = None, q: str | None = None,
                  billed: bool | None = None, from_date: date | None = None,
                  to_date: date | None = None, merchant: str | None = None,
                  direction: str | None = None,
                  customer_only: bool = False,
                  limit: int = Query(default=100, le=500), offset: int = 0,
                  session: Session = Depends(db)):
    ls = LedgerService(session)
    entries = ls.entries(
        account_id, ledger_code=ledger_code, component=component, q=q,
        billed=billed, from_date=from_date, to_date=to_date, merchant=merchant,
        direction=direction, customer_only=customer_only, limit=limit, offset=offset)
    total = ls.count_entries(
        account_id, ledger_code=ledger_code, component=component, q=q,
        billed=billed, from_date=from_date, to_date=to_date, merchant=merchant,
        direction=direction, customer_only=customer_only)
    return {"items": [s.entry(e) for e in entries], "count": len(entries), "total": total}


@router.get("/accounts/{account_id}/ledger/{entry_id}",
            summary="One posting with its voucher, settlement, authorisation, bill and source")
def transaction_detail(account_id: str, entry_id: str, session: Session = Depends(db)):
    from cms.services.txn_detail import transaction_detail as detail

    d = detail(session, account_id, entry_id)
    return {
        "entry": s.entry(d.entry),
        "voucher": {**s.voucher(d.voucher), "entries": [s.entry(e) for e in d.legs]},
        "settlement": s.settlement(d.settlement) if d.settlement is not None else None,
        "authorisation": s.authorisation(d.authorisation) if d.authorisation is not None else None,
        "bill": s.bill(d.bill) if d.bill is not None else None,
        "source": d.source,
    }


@router.get("/accounts/{account_id}/vouchers", summary="Vouchers with their lines")
def vouchers(account_id: str, limit: int = Query(default=30, le=200),
             session: Session = Depends(db)):
    ledger = LedgerService(session)
    out = []
    for voucher in ledger.vouchers(account_id, limit=limit):
        out.append({**s.voucher(voucher),
                    "entries": [s.entry(e) for e in ledger.entries_of(voucher.voucher_id)]})
    return {"items": out, "count": len(out)}


@router.get("/vouchers/{voucher_id}", summary="One voucher and its balanced lines")
def voucher(voucher_id: str, session: Session = Depends(db)):
    ledger = LedgerService(session)
    voucher_row = ledger.voucher(voucher_id)
    return {**s.voucher(voucher_row),
            "entries": [s.entry(e) for e in ledger.entries_of(voucher_id)]}


@router.get("/accounts/{account_id}/balance", summary="Outstanding, billed, held")
def balance(account_id: str, session: Session = Depends(db)):
    return LedgerService(session).balance(account_id).to_dict()
