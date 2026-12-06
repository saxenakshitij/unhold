"""Verification codes and customer-care signals."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from cms.api.deps import actor, db
from cms.core.errors import ValidationFailed
from cms.domain import languages
from cms.services.otp import OtpService
from cms.services.preferences import PreferenceService
from cms.services.signals import SIGNAL_TYPES, SignalService

router = APIRouter(tags=["Account Management"])


class EmailOtpRequest(BaseModel):
    email: str = Field(min_length=3, max_length=160)


class EmailOtpVerify(BaseModel):
    challenge_id: str = Field(min_length=4, max_length=40)
    code: str = Field(min_length=4, max_length=10)
    email: str = Field(min_length=3, max_length=160)


@router.post("/accounts/{account_id}/otp/email-change", status_code=201,
             summary="Send a code to the registered mobile to confirm a new e-mail")
def send_email_change_otp(account_id: str, payload: EmailOtpRequest,
                          session: Session = Depends(db),
                          actor_name: str = Depends(actor)):
    return OtpService(session).issue_email_change(account_id, payload.email, actor_name)


@router.post("/accounts/{account_id}/otp/email-change/verify",
             summary="Confirm the code the customer read back")
def verify_email_change_otp(account_id: str, payload: EmailOtpVerify,
                            session: Session = Depends(db)):
    result = OtpService(session).verify_email_change(
        account_id, payload.challenge_id, payload.code, payload.email)
    if not result["verified"]:
        session.commit()  # keep the attempt count; the refusal below rolls back
        raise ValidationFailed(result["message"], code=result["code"],
                               details={"attempts_left": result["attempts_left"]})
    return result


class SignalCreate(BaseModel):
    signal_type: Literal[tuple(SIGNAL_TYPES)]  # type: ignore[valid-type]
    severity: Literal["LOW", "MEDIUM", "HIGH"] = "MEDIUM"
    evidence: str | None = Field(default=None, max_length=240)


class SignalResolve(BaseModel):
    note: str = Field(min_length=2, max_length=240)


@router.get("/accounts/{account_id}/signals",
            summary="Bereavement, vulnerability and hardship signals on the customer")
def list_signals(account_id: str, include_resolved: bool = False,
                 session: Session = Depends(db)):
    service = SignalService(session)
    items = service.list_for_account(account_id, include_resolved=include_resolved)
    return {"items": [service.serialize(i) for i in items], "count": len(items)}


@router.post("/accounts/{account_id}/signals", status_code=201,
             summary="Raise a care signal on the customer")
def raise_signal(account_id: str, payload: SignalCreate, session: Session = Depends(db),
                 actor_name: str = Depends(actor)):
    service = SignalService(session)
    signal = service.raise_signal(account_id, payload.signal_type, severity=payload.severity,
                                  evidence=payload.evidence, source="STAFF",
                                  actor=actor_name)
    return service.serialize(signal)


@router.post("/signals/{signal_id}/resolve", summary="Close a care signal")
def resolve_signal(signal_id: str, payload: SignalResolve, session: Session = Depends(db),
                   actor_name: str = Depends(actor)):
    service = SignalService(session)
    return service.serialize(service.resolve(signal_id, payload.note, actor_name))


# ---- language -----------------------------------------------------------------
class LanguageSet(BaseModel):
    language: str = Field(min_length=2, max_length=20)


@router.get("/languages", summary="Languages the agents can speak")
def list_languages():
    return {"items": languages.as_list(), "default": languages.DEFAULT_LANGUAGE}


@router.get("/accounts/{account_id}/language", summary="Customer's preferred language")
def get_language(account_id: str, session: Session = Depends(db)):
    return PreferenceService(session).language(account_id)


@router.put("/accounts/{account_id}/language",
            summary="Set the language agents use with this customer")
def set_language(account_id: str, payload: LanguageSet, session: Session = Depends(db),
                 actor_name: str = Depends(actor)):
    return PreferenceService(session).set_language(account_id, payload.language,
                                                   actor=actor_name)
