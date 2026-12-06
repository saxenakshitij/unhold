from __future__ import annotations


from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from cms.api import serializers as s
from cms.api.deps import actor, db, idempotency_key, run_operation
from datetime import datetime, timezone

from cms.core.errors import NotFound
from cms.models import Quote
from cms.schemas import (ConsentExecute, LoanConvertRequest,
                         LoanDisburseRequest, LoanQuoteRequest)
from cms.services.loans import LoanService
from cms.services.sr_policy import require_permitted

router = APIRouter(tags=["EMI and Loan Management"])


@router.get("/quotes/{quote_id}", summary="Read and re-validate a quote before execution")
def get_quote(quote_id: str, session: Session = Depends(db)):
    quote = session.get(Quote, quote_id)
    if not quote:
        raise NotFound("quote not found", details={"quote_id": quote_id})
    expired = quote.expires_at < datetime.now(timezone.utc)
    if expired and quote.status == "ACTIVE":
        quote.status = "EXPIRED"
        session.flush()
    return {**s.quote(quote), "is_valid": quote.status == "ACTIVE" and not expired}


@router.get("/accounts/{account_id}/loans", summary="Loans on the account")
def list_loans(account_id: str, session: Session = Depends(db)):
    loans = LoanService(session).list_loans(account_id)
    return {"items": [s.loan(loan) for loan in loans], "count": len(loans)}


@router.post("/accounts/{account_id}/loans/quotes", status_code=201,
             summary="Quote a conversion under the program's loan policy")
def quote_conversion(account_id: str, payload: LoanQuoteRequest,
                     session: Session = Depends(db)):
    require_permitted(session, account_id, "LOAN_CONVERSION")
    quote = LoanService(session).quote_conversion(
        account_id, entry_ids=payload.entry_ids, tenure_months=payload.tenure_months)
    return s.quote(quote)


@router.post("/accounts/{account_id}/loans", status_code=201,
             summary="Execute a conversion against a quote and consent")
def convert(account_id: str, payload: LoanConvertRequest, session: Session = Depends(db),
            actor_name: str = Depends(actor), key: str | None = Depends(idempotency_key)):
    def work(op):
        loan = LoanService(session).convert(
            account_id, quote_id=payload.quote_id, consent_ref=payload.consent_ref,
            operation_id=op.operation_id)
        return {"loan": s.loan(loan),
                "schedule": [s.installment(i)
                             for i in LoanService(session).schedule(loan.loan_id)]}

    return run_operation(session, operation_type="LOAN_CONVERT", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "account_id": account_id},
                         actor_name=actor_name, account_id=account_id, fn=work)


@router.get("/loans/{loan_id}", summary="Loan detail")
def get_loan(loan_id: str, session: Session = Depends(db)):
    return s.loan(LoanService(session).get(loan_id))


@router.get("/loans/{loan_id}/schedule", summary="Instalment schedule")
def get_schedule(loan_id: str, session: Session = Depends(db)):
    service = LoanService(session)
    service.get(loan_id)
    return {"items": [s.installment(i) for i in service.schedule(loan_id)]}


@router.post("/accounts/{account_id}/loans/disburse", status_code=201,
             summary="Originate a loan on a loan program")
def disburse(account_id: str, payload: LoanDisburseRequest, session: Session = Depends(db),
             actor_name: str = Depends(actor),
             key: str | None = Depends(idempotency_key)):
    def work(op):
        loan = LoanService(session).disburse(
            account_id, principal_paise=payload.principal_paise,
            tenure_months=payload.tenure_months,
            operation_id=op.operation_id)
        return {"loan": s.loan(loan),
                "schedule": [s.installment(i) for i in
                             LoanService(session).schedule(loan.loan_id)]}

    return run_operation(session, operation_type="LOAN_DISBURSE", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "account_id": account_id},
                         actor_name=actor_name, account_id=account_id, fn=work)


@router.post("/loans/{loan_id}/installments/{installment_no}/post",
             summary="Post an instalment: principal, interest and GST to the ledger")
def post_installment(loan_id: str, installment_no: int, session: Session = Depends(db),
                     actor_name: str = Depends(actor),
                     key: str | None = Depends(idempotency_key)):
    loan = LoanService(session).get(loan_id)

    def work(op):
        installment = LoanService(session).post_installment(
            loan_id, installment_no, operation_id=op.operation_id)
        return {"installment": s.installment(installment)}

    return run_operation(session, operation_type="EMI_POST", key=key,
                         payload={"loan_id": loan_id,
                                  "installment_no": installment_no},
                         actor_name=actor_name, account_id=loan.account_id, fn=work)


@router.post("/loans/{loan_id}/foreclosure-quotes", status_code=201,
             summary="Quote a foreclosure under the program's foreclosure policy")
def quote_foreclosure(loan_id: str, session: Session = Depends(db)):
    require_permitted(session, LoanService(session).get(loan_id).account_id, "LOAN_FORECLOSURE")
    return s.foreclosure(LoanService(session).quote_foreclosure(loan_id))


@router.post("/foreclosures/{foreclosure_id}/execute",
             summary="Execute a foreclosure")
def execute_foreclosure(foreclosure_id: str, payload: ConsentExecute,
                        session: Session = Depends(db),
                        actor_name: str = Depends(actor),
                        key: str | None = Depends(idempotency_key)):
    def work(op):
        return LoanService(session).execute_foreclosure(
            foreclosure_id, consent_ref=payload.consent_ref,
            operation_id=op.operation_id)

    return run_operation(session, operation_type="LOAN_FORECLOSE", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "foreclosure_id": foreclosure_id},
                         actor_name=actor_name, account_id=None, fn=work)


@router.post("/loans/{loan_id}/cancel", summary="Cancel under the program's cancellation policy")
def cancel_loan(loan_id: str, reason: str, session: Session = Depends(db),
                actor_name: str = Depends(actor),
                key: str | None = Depends(idempotency_key)):
    loan = LoanService(session).get(loan_id)

    def work(op):
        cancelled = LoanService(session).cancel(loan_id, reason=reason,
                                                operation_id=op.operation_id)
        return {"loan": s.loan(cancelled)}

    return run_operation(session, operation_type="LOAN_CANCEL", key=key,
                         payload={"loan_id": loan_id, "reason": reason},
                         actor_name=actor_name, account_id=loan.account_id, fn=work)
