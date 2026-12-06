"""Telephony connector API routes (Twilio Programmable Voice + Media Streams).

Supports:
  - Inbound PSTN calls from customer phone numbers -> TwiML <Connect><Stream>
  - Real-time bidirectional Media Streams WebSocket <-> Gemini Live API
  - Outbound PSTN calls for Pre-Due Reminder & Collections/OTS campaigns
  - Call status callback + non-secret configuration/webhook inspection
"""
from __future__ import annotations

from xml.sax.saxutils import escape as xml_escape

from fastapi import APIRouter, Depends, Request, WebSocket
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from agents.telephony import (
    initiate_twilio_outbound_call,
    resolve_account_by_phone,
    run_twilio_media_stream,
    twilio_config_status,
)
from cms.api.deps import actor, db
from cms.core.errors import NotFound
from cms.models import Account, Customer

router = APIRouter(prefix="/telephony", tags=["telephony"])


class OutboundCallRequest(BaseModel):
    account_id: str
    mode: str = Field(default="OUTBOUND_PRE_DUE_REMINDER")
    task_id: str | None = None
    to_number: str | None = None


@router.get("/config", summary="Telephony connector readiness and webhook URLs")
def get_telephony_config(request: Request):
    base = str(request.base_url).rstrip("/")
    return twilio_config_status(base_url=base)


@router.post("/twilio/inbound", summary="Twilio Voice webhook for inbound & outbound TwiML")
async def twilio_inbound_twiml(
    request: Request,
    account_id: str | None = None,
    mode: str = "INBOUND",
    task_id: str | None = None,
    session: Session = Depends(db),
):
    """Handle Twilio's HTTP POST webhook and return TwiML connecting Media Streams."""
    form = await request.form()
    caller_from = str(form.get("From") or "").strip()
    call_sid = str(form.get("CallSid") or "").strip()

    resolved_account_id = account_id
    customer_name = None
    if not resolved_account_id and caller_from:
        hit = resolve_account_by_phone(session, caller_from)
        if hit:
            resolved_account_id = hit["account_id"]
            customer_name = hit["customer_name"]

    if not resolved_account_id:
        twiml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<Response>"
            "<Say voice=\"Polly.Aditi\">Welcome to Sunrise Small Finance Bank support. "
            "We could not match your phone number to an active credit account. "
            "Please call from your registered mobile number or contact customer care.</Say>"
            "<Hangup/>"
            "</Response>"
        )
        return Response(content=twiml, media_type="application/xml")

    cfg = twilio_config_status(base_url=str(request.base_url).rstrip("/"))
    stream_url = cfg["webhooks"]["media_stream_wss"]
    greeting = (
        f"Welcome {customer_name}, connecting you to Unhold AI voice support."
        if customer_name
        else "Connecting you to Unhold AI voice support."
    )
    params_xml = [
        f'<Parameter name="account_id" value="{xml_escape(resolved_account_id)}" />',
        f'<Parameter name="mode" value="{xml_escape(mode.upper())}" />',
    ]
    if caller_from:
        params_xml.append(f'<Parameter name="caller_phone" value="{xml_escape(caller_from)}" />')
    if call_sid:
        params_xml.append(f'<Parameter name="call_sid" value="{xml_escape(call_sid)}" />')
    if task_id:
        params_xml.append(f'<Parameter name="task_id" value="{xml_escape(task_id)}" />')

    twiml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Say voice="Polly.Aditi">{xml_escape(greeting)}</Say>'
        "<Connect>"
        f'<Stream url="{xml_escape(stream_url)}">'
        f'{"".join(params_xml)}'
        "</Stream>"
        "</Connect>"
        "</Response>"
    )
    return Response(content=twiml, media_type="application/xml")


@router.websocket("/twilio/stream")
async def twilio_media_stream_ws(websocket: WebSocket):
    """Bidirectional Twilio Media Streams WebSocket bridged to Gemini Live API."""
    await run_twilio_media_stream(websocket)


@router.post("/twilio/outbound", summary="Place a real outbound call via Twilio Programmable Voice")
async def twilio_outbound_call(
    payload: OutboundCallRequest,
    request: Request,
    session: Session = Depends(db),
    _actor: str = Depends(actor),
):
    acc = session.get(Account, payload.account_id)
    if not acc:
        raise NotFound("account not found", details={"account_id": payload.account_id})
    cust = session.get(Customer, acc.customer_id)
    to_number = (payload.to_number or (cust.customer_mobile_number if cust else "") or "").strip()
    if not to_number:
        raise NotFound("customer has no mobile number on file", details={"account_id": payload.account_id})
    if len(to_number) == 10 and to_number.isdigit():
        to_number = f"+91{to_number}"
    return await initiate_twilio_outbound_call(
        to_number=to_number,
        account_id=payload.account_id,
        mode=payload.mode,
        task_id=payload.task_id,
        public_base_url=str(request.base_url).rstrip("/"),
    )


@router.post("/twilio/status", summary="Twilio call status callback webhook")
async def twilio_status_callback(request: Request):
    form = await request.form()
    return {
        "received": True,
        "call_sid": form.get("CallSid"),
        "call_status": form.get("CallStatus"),
        "call_duration": form.get("CallDuration"),
    }
