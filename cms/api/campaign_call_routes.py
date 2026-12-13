"""Voice Footprint routes shared by Collections Voice (/cv) and Offer Calls (/of).

An operator starts a simulated outbound call to a campaign contact, plays the customer,
and ends the call; see ``cms.services.campaign_calls``.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from cms.api.deps import actor, db, run_operation
from cms.services.campaign_calls import CampaignCallService


class CallStart(BaseModel):
    campaign_id: str = Field(min_length=1, max_length=40)
    contact_id: str | None = Field(default=None, max_length=40)
    voice: bool = Field(default=False, description="Open the call by live voice (microphone) instead of typed turns")
    ring_app: bool = Field(default=False, description="Ring the customer's consumer app; the customer picks up and "
                                                       "talks to the agent there")


class CallTurn(BaseModel):
    session_id: str = Field(min_length=1, max_length=40)
    text: str = Field(min_length=1, max_length=1000)


class CallEnd(BaseModel):
    session_id: str | None = Field(default=None, max_length=40,
                                   description="The conversation; optional for a call rung to the consumer app")
    disposition: str | None = Field(default=None, max_length=32,
                                    description="Only for a call that never became a conversation: NO_ANSWER, BUSY, "
                                                "UNREACHABLE, REJECTED or WRONG_NUMBER")


def add_call_routes(router: APIRouter, kind: str) -> None:
    op = "OF" if kind == "OFFERS" else "CV"

    @router.get("/calls/overview", summary="Voice Footprint: callable campaigns and recent operator calls")
    def calls_overview(session: Session = Depends(db)):
        return CampaignCallService(session, kind).overview()

    @router.get("/sessions", summary="Campaign conversations with their call outcome (Sessions screen)")
    def campaign_sessions(campaign_id: str | None = None, source: str | None = None, escalated: bool = False,
                          limit: int = 100, session: Session = Depends(db)):
        return CampaignCallService(session, kind).sessions(campaign_id=campaign_id, source=source,
                                                           escalated=escalated, limit=limit)

    @router.get("/calls/campaigns/{campaign_id}/contacts", summary="Customers in a campaign that can be called now")
    def call_contacts(campaign_id: str, session: Session = Depends(db)):
        return CampaignCallService(session, kind).contacts(campaign_id)

    @router.post("/calls", status_code=201, summary="Start a simulated outbound call with the campaign's agent")
    def start_call(body: CallStart, session: Session = Depends(db), who: str = Depends(actor)):
        result = CampaignCallService(session, kind).start(body.campaign_id, body.contact_id, who, voice=body.voice,
                                                          ring_app=body.ring_app)
        # The audit record keeps ids only; the transcript and customer details stay in the call.
        audit = run_operation(session, operation_type=f"{op}_OPERATOR_CALL_START", key=None,
                              payload={"campaign_id": body.campaign_id, "contact_id": result["contact"]["contact_id"]},
                              actor_name=who, account_id=result["account_id"],
                              fn=lambda _: {"call_id": result["call_id"], "voice": body.voice,
                                            "ring_app": body.ring_app})
        return {**result, "operation_id": audit["operation_id"]}

    @router.get("/calls/{call_id}", summary="A call with its transcript so far")
    def get_call(call_id: str, session: Session = Depends(db)):
        return CampaignCallService(session, kind).get(call_id)

    @router.post("/calls/{call_id}/turn", summary="Say something to the agent as the customer")
    def call_turn(call_id: str, body: CallTurn, session: Session = Depends(db)):
        return CampaignCallService(session, kind).turn(call_id, body.session_id, body.text)

    @router.post("/calls/{call_id}/end", summary="End the call: record the attempt and apply the campaign's outcome rule")
    def end_call(call_id: str, body: CallEnd, session: Session = Depends(db), who: str = Depends(actor)):
        result = CampaignCallService(session, kind).end(call_id, body.session_id, who, body.disposition)
        return run_operation(session, operation_type=f"{op}_OPERATOR_CALL_END", key=None,
                             payload={"call_id": call_id, "disposition": result.get("disposition")},
                             actor_name=who, account_id=None, fn=lambda _: result)
