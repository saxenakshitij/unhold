"""Consumer app: incoming calls from the bank's Collections and Offers campaigns.

An operator rings the customer's app from Voice Footprint. The app asks ``/calls/incoming``
every few seconds; when a call is ringing it shows Pick up and Decline. Picking up opens
``/calls/{id}/live``, the same live voice bridge an inbound support call uses, but with the
campaign's own agent, which opens the conversation. Hanging up, declining or letting it ring
out ends the campaign call and applies the campaign's outcome rule
(``cms.services.app_calls``).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, WebSocket
from sqlalchemy.orm import Session

from cms.api.deps import db
from cms.api.r_consumer import consumer_customer, read_token
from cms.core.errors import ApiError
from cms.models import Customer
from cms.models_collections import CvAgent, CvAppCall, CvCampaign
from cms.services.app_calls import AppCallService

router = APIRouter(prefix="/app/v1", tags=["Consumer App"])

PURPOSE = {"OFFERS": "About a pre-approved offer for you", "COLLECTIONS": "About your card payment"}


def _actor(customer: Customer) -> str:
    return f"consumer:{customer.customer_id}"


def _call_view(session: Session, svc: AppCallService, a: CvAppCall | None) -> dict | None:
    if a is None:
        return None
    c = session.get(CvCampaign, a.campaign_id)
    agent = session.get(CvAgent, c.agent_id) if c else None
    return {**svc.view(a), "caller": "Unhold Bank", "purpose": PURPOSE.get(a.kind, "A call from your bank"),
            "agent_name": agent.name if agent else None, "account_id": a.account_id}


@router.get("/calls/incoming", summary="A call from the bank ringing on this app, if any")
def incoming_call(customer: Customer = Depends(consumer_customer), session: Session = Depends(db)):
    svc = AppCallService(session)
    return {"call": _call_view(session, svc, svc.incoming(customer.customer_id))}


@router.get("/calls/{app_call_id}", summary="One incoming call: ringing, picked up or ended")
def incoming_call_state(app_call_id: str, customer: Customer = Depends(consumer_customer),
                        session: Session = Depends(db)):
    svc = AppCallService(session)
    return _call_view(session, svc, svc.get_for_customer(app_call_id, customer.customer_id))


@router.post("/calls/{app_call_id}/answer", summary="Pick up the call")
def answer_call(app_call_id: str, customer: Customer = Depends(consumer_customer), session: Session = Depends(db)):
    svc = AppCallService(session)
    a = svc.answer(svc.get_for_customer(app_call_id, customer.customer_id))
    return _call_view(session, svc, a)


@router.post("/calls/{app_call_id}/decline", summary="Decline the call")
def decline_call(app_call_id: str, customer: Customer = Depends(consumer_customer), session: Session = Depends(db)):
    svc = AppCallService(session)
    out = svc.decline(svc.get_for_customer(app_call_id, customer.customer_id), _actor(customer))
    return {"status": out.get("status"), "disposition": out.get("disposition")}


@router.post("/calls/{app_call_id}/hangup", summary="Hang up the call")
def hang_up_call(app_call_id: str, customer: Customer = Depends(consumer_customer), session: Session = Depends(db)):
    svc = AppCallService(session)
    out = svc.hang_up(svc.get_for_customer(app_call_id, customer.customer_id), _actor(customer))
    return {"status": out.get("status"), "disposition": out.get("disposition")}


@router.websocket("/calls/{app_call_id}/live")
async def incoming_call_live(websocket: WebSocket, app_call_id: str, token: str):
    """The live conversation of a picked-up call: the customer's microphone and the campaign's agent."""
    from agents.runtime import run_live_voice_session
    from cms.core.db import SessionLocal

    session = SessionLocal()
    try:
        try:
            customer = session.get(Customer, read_token(token))
        except ApiError:
            customer = None
        if not customer or customer.customer_status != "ACTIVE":
            await websocket.close(code=4401)
            return
        svc = AppCallService(session)
        try:
            a = svc.get_for_customer(app_call_id, customer.customer_id)
        except ApiError:
            await websocket.close(code=4404)
            return
        if a.status != "ANSWERED":
            await websocket.close(code=4409)
            return
        svc.attach_session(a)           # a reconnect continues the same conversation
        account_id, call_id, mode = a.account_id, a.call_id, ("OF_OFFERS" if a.kind == "OFFERS" else "CV_COLLECTIONS")
        session_id = a.voice_session_id
        phone, name = customer.customer_mobile_number, customer.customer_full_name
        lang = customer.customer_preferred_language
    finally:
        session.close()

    # The agent places the call, so it speaks first; it verifies the customer itself, as its rules say.
    await run_live_voice_session(websocket, account_id, session_id=session_id, mode=mode, task_id=call_id,
                                 caller_verified=True, caller_phone=phone, caller_name=name, language=lang)
