"""Pre-approved offers and their outbound campaign."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from cms.api.deps import actor, db
from cms.services.offers import OFFER_TYPES, OfferService

router = APIRouter(tags=["Offers"])

OfferType = Literal[tuple(OFFER_TYPES)]  # type: ignore[valid-type]


class OfferGenerate(BaseModel):
    program_id: str = Field(min_length=2, max_length=40)
    offer_type: OfferType  # type: ignore[valid-type]
    account_ids: list[str] | None = Field(default=None, max_length=5000)


class OfferCampaign(BaseModel):
    batch_id: str | None = Field(default=None, max_length=40)
    offer_ids: list[str] | None = Field(default=None, max_length=5000)
    program_id: str | None = Field(default=None, max_length=40)
    offer_type: OfferType | None = None  # type: ignore[valid-type]


class OfferAccept(BaseModel):
    tenure_months: int | None = Field(default=None, ge=1, le=120)


class OfferDecline(BaseModel):
    reason: str | None = Field(default=None, max_length=200)


@router.get("/offers/types", summary="Offer types each program has a policy for")
def offer_types(program_id: str | None = None, session: Session = Depends(db)):
    return {"items": OfferService(session).types(program_id)}


@router.get("/offers/summary", summary="Offer counts by type and status")
def offer_summary(session: Session = Depends(db)):
    return OfferService(session).summary()


@router.get("/offers", summary="Generated offers")
def list_offers(program_id: str | None = None, offer_type: str | None = None,
                status: str | None = None, account_id: str | None = None,
                batch_id: str | None = None, limit: int = Query(200, ge=1, le=500),
                session: Session = Depends(db)):
    items = OfferService(session).list(program_id=program_id, offer_type=offer_type,
                                       status=status, account_id=account_id,
                                       batch_id=batch_id, limit=limit)
    return {"items": items, "count": len(items)}


@router.get("/offers/{offer_id}", summary="One offer")
def get_offer(offer_id: str, session: Session = Depends(db)):
    return OfferService(session).get(offer_id)


@router.post("/offers/generate", status_code=201,
             summary="Generate offers of one type for a program under its offer policy")
def generate_offers(payload: OfferGenerate, session: Session = Depends(db),
                    actor_name: str = Depends(actor)):
    return OfferService(session).generate(payload.program_id, payload.offer_type,
                                          actor=actor_name, account_ids=payload.account_ids)


@router.post("/offers/campaign", status_code=201,
             summary="Queue outbound calls to tell customers about their offers")
def offer_campaign(payload: OfferCampaign, session: Session = Depends(db),
                   actor_name: str = Depends(actor)):
    return OfferService(session).queue_calls(
        actor=actor_name, offer_ids=payload.offer_ids, batch_id=payload.batch_id,
        program_id=payload.program_id, offer_type=payload.offer_type)


@router.post("/offers/{offer_id}/accept", summary="Book an offer the customer accepted")
def accept_offer(offer_id: str, payload: OfferAccept | None = None,
                 session: Session = Depends(db), actor_name: str = Depends(actor)):
    return OfferService(session).accept(
        offer_id, actor=actor_name, tenure_months=payload.tenure_months if payload else None)


@router.post("/offers/{offer_id}/decline", summary="Record that the customer declined")
def decline_offer(offer_id: str, payload: OfferDecline | None = None,
                  session: Session = Depends(db), actor_name: str = Depends(actor)):
    return OfferService(session).decline(offer_id, actor=actor_name,
                                         reason=(payload.reason if payload else "") or "")
