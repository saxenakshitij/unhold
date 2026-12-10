"""RBI V-CIP (Live Video KYC) API — Consumer App (REST + Gemini Live Multimodal WS) & Console Concurrent Audit."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from cms.api.deps import db, idempotency_key, run_operation
from cms.api.r_consumer import consumer_customer, read_token
from cms.core.db import SessionLocal
from cms.core.security import require_module
from cms.models import Customer
from cms.services.vkyc import ALLOWED_OVD_TYPES, VideoKycService, serialize_vkyc

logger = logging.getLogger(__name__)

consumer_router = APIRouter(prefix="/app/v1/vkyc", tags=["Consumer App — Video KYC (V-CIP)"])
console_router = APIRouter(prefix="/vkyc", tags=["Video KYC Concurrent Audit"])


class VkycStartRequest(BaseModel):
    account_id: str | None = None
    ovd_type: str = Field(default="PAN", max_length=32)
    consent_given: bool = True
    geo_lat: float | None = None
    geo_lng: float | None = None
    geo_accuracy_m: float | None = None


class VkycLivenessRequest(BaseModel):
    image_b64: str = Field(min_length=100)


class VkycOvdRequest(BaseModel):
    ovd_type: str | None = Field(default=None, max_length=32)
    ovd_image_b64: str = Field(min_length=100)


class VkycAuditRequest(BaseModel):
    decision: str = Field(pattern="^(APPROVED|REJECTED)$")
    notes: str = Field(default="", max_length=600)


# -------------------- Consumer App V-CIP Endpoints --------------------

@consumer_router.get("/ovd-types", summary="List RBI-approved OVD types for Video KYC")
def list_ovd_types():
    return {
        "items": [{"code": k, **v} for k, v in ALLOWED_OVD_TYPES.items()],
    }


@consumer_router.post("/start", status_code=201, summary="Start an RBI V-CIP session with consent & India geo-tag")
def start_vkyc(
    payload: VkycStartRequest,
    request: Request,
    customer: Customer = Depends(consumer_customer),
    session: Session = Depends(db),
):
    client_ip = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (
        request.client.host if request.client else None
    )
    row = VideoKycService(session).start_session(
        customer_id=customer.customer_id,
        account_id=payload.account_id,
        ovd_type=payload.ovd_type,
        consent_given=payload.consent_given,
        geo_lat=payload.geo_lat,
        geo_lng=payload.geo_lng,
        geo_accuracy_m=payload.geo_accuracy_m,
        client_ip=client_ip,
    )
    return {"session": serialize_vkyc(row)}


@consumer_router.post("/{vkyc_id}/liveness", summary="Verify live customer presence and anti-spoofing")
def verify_liveness(
    vkyc_id: str,
    payload: VkycLivenessRequest,
    customer: Customer = Depends(consumer_customer),
    session: Session = Depends(db),
):
    svc = VideoKycService(session)
    row = svc.get(vkyc_id)
    if row.customer_id != customer.customer_id:
        from cms.core.errors import Forbidden
        raise Forbidden("This Video KYC session belongs to another customer.")
    updated = svc.verify_liveness(vkyc_id, image_b64=payload.image_b64)
    return {"session": serialize_vkyc(updated, include_images=True)}


@consumer_router.post("/{vkyc_id}/ovd", summary="Capture OVD photo, verify document, and run real-time face match")
def verify_ovd(
    vkyc_id: str,
    payload: VkycOvdRequest,
    customer: Customer = Depends(consumer_customer),
    session: Session = Depends(db),
):
    svc = VideoKycService(session)
    row = svc.get(vkyc_id)
    if row.customer_id != customer.customer_id:
        from cms.core.errors import Forbidden
        raise Forbidden("This Video KYC session belongs to another customer.")
    updated = svc.verify_ovd_and_match(
        vkyc_id,
        ovd_type=payload.ovd_type,
        ovd_image_b64=payload.ovd_image_b64,
    )
    return {"session": serialize_vkyc(updated, include_images=True)}


@consumer_router.get("/{vkyc_id}", summary="Get current Video KYC session status and results")
def get_vkyc_consumer(
    vkyc_id: str,
    customer: Customer = Depends(consumer_customer),
    session: Session = Depends(db),
):
    row = VideoKycService(session).get(vkyc_id)
    if row.customer_id != customer.customer_id:
        from cms.core.errors import Forbidden
        raise Forbidden("This Video KYC session belongs to another customer.")
    return {"session": serialize_vkyc(row, include_images=True)}


# -------------------- Live Multimodal Audio + Video WebSocket (Gemini Live) --------------------

@consumer_router.websocket("/{vkyc_id}/live")
async def vkyc_live_ws(
    websocket: WebSocket,
    vkyc_id: str,
    token: str = Query(default=""),
):
    await websocket.accept()
    send_lock = asyncio.Lock()

    async def ws_send(payload: dict[str, Any]) -> None:
        async with send_lock:
            try:
                await websocket.send_json(payload)
            except Exception:
                pass

    try:
        cid = read_token(token)
    except Exception:
        await ws_send({"type": "error", "message": "Invalid or expired consumer token."})
        await websocket.close(code=4401)
        return

    with SessionLocal() as s:
        try:
            row = VideoKycService(s).get(vkyc_id)
        except Exception:
            await ws_send({"type": "error", "message": "Video KYC session not found."})
            await websocket.close(code=4404)
            return
        if row.customer_id != cid:
            await ws_send({"type": "error", "message": "Unauthorised Video KYC session."})
            await websocket.close(code=4403)
            return
        cust_name = row.customer_name
        ovd_label = ALLOWED_OVD_TYPES.get(row.ovd_type, {}).get("label", row.ovd_type)
        liveness_code = row.liveness_code
        liveness_prompt = row.liveness_prompt

    api_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
    if not api_key:
        await ws_send({
            "type": "session",
            "engine": "text_guided",
            "message": f"Namaste {cust_name}, I am Ananya, your Unhold Video KYC Officer. Please complete the liveness check with code {liveness_code}, then show your {ovd_label}.",
        })
        try:
            while True:
                raw = await websocket.receive_text()
                msg = json.loads(raw)
                if msg.get("type") == "ping":
                    await ws_send({"type": "pong"})
                elif msg.get("type") == "event" and msg.get("text"):
                    await ws_send({"type": "text", "text": f"Ananya: Noted — {msg['text']}"})
        except WebSocketDisconnect:
            return

    from google import genai
    from google.genai import types

    live_model = os.getenv("ADK_LIVE_MODEL", "gemini-3.1-flash-live-preview")
    system_instruction = (
        "You are Ananya, an Authorized Video KYC (V-CIP) Officer for Unhold Bank conducting an RBI-compliant "
        "Video-based Customer Identification Process.\n"
        f"- Customer Name: {cust_name}\n"
        f"- Selected OVD to verify: {ovd_label}\n"
        f"- Live Dynamic Liveness Challenge: {liveness_prompt}\n"
        "STRICT RULES:\n"
        "1. Always introduce yourself first as 'Ananya from Unhold Bank Video KYC' in a warm, clear Indian accent.\n"
        "2. Mirror the customer's language immediately (English, Hindi, Hinglish, Punjabi, Tamil, Telugu, etc.) — ALWAYS maintaining an Indian accent.\n"
        "3. You can SEE live video frames from the customer's camera! Guide them naturally:\n"
        "   - First, ask them to keep their face centered in good lighting and complete the liveness check (speaking code "
        f"{liveness_code}) and tap 'Capture Live Selfie'.\n"
        f"   - Second, once liveness passes, ask them to hold their original physical {ovd_label} steady inside the frame (avoiding glare) and tap 'Capture OVD & Match Face'.\n"
        "   - Third, once the system sends you the real-time OVD & face-match result event, announce the outcome clearly and inform them that per RBI V-CIP guidelines, their session has been submitted for mandatory Concurrent Audit.\n"
        "4. Keep every spoken turn concise (1-2 short sentences), polite, and reassuring."
    )

    client = genai.Client(api_key=api_key, http_options={"api_version": "v1alpha"})
    config = types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Aoede")
            )
        ),
        system_instruction=types.Content(parts=[types.Part.from_text(text=system_instruction)]),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )

    await ws_send({"type": "session", "engine": "gemini_live", "vkyc_id": vkyc_id})

    try:
        async with client.aio.live.connect(model=live_model, config=config) as live_sess:
            # Kick off Ananya's opening greeting immediately
            await live_sess.send_realtime_input(
                text=f"Start the Video KYC session now. Greet {cust_name} warmly as Ananya and guide them to Step 1 (liveness check with code {liveness_code})."
            )

            async def upstream_loop() -> None:
                while True:
                    raw = await websocket.receive_text()
                    msg = json.loads(raw)
                    mtype = msg.get("type")
                    if mtype == "ping":
                        await ws_send({"type": "pong"})
                    elif mtype == "audio" and msg.get("data"):
                        pcm = base64.b64decode(msg["data"])
                        await live_sess.send_realtime_input(
                            audio=types.Blob(data=pcm, mime_type="audio/pcm;rate=16000")
                        )
                    elif mtype == "video" and msg.get("data"):
                        jpg = base64.b64decode(msg["data"])
                        await live_sess.send_realtime_input(
                            video=types.Blob(data=jpg, mime_type="image/jpeg")
                        )
                    elif mtype in ("text", "event") and msg.get("text"):
                        await live_sess.send_realtime_input(text=str(msg["text"]))

            async def downstream_loop() -> None:
                async for resp in live_sess.receive():
                    sc = getattr(resp, "server_content", None)
                    if not sc:
                        continue
                    if getattr(sc, "interrupted", False):
                        await ws_send({"type": "interrupted"})
                    in_tr = getattr(sc, "input_transcription", None)
                    if in_tr and getattr(in_tr, "text", None):
                        await ws_send({"type": "input_transcript", "text": in_tr.text, "finished": bool(getattr(in_tr, "finished", False))})
                    out_tr = getattr(sc, "output_transcription", None)
                    if out_tr and getattr(out_tr, "text", None):
                        await ws_send({"type": "output_transcript", "text": out_tr.text, "finished": bool(getattr(out_tr, "finished", False))})
                    mt = getattr(sc, "model_turn", None)
                    if mt and getattr(mt, "parts", None):
                        for part in mt.parts:
                            inline = getattr(part, "inline_data", None)
                            if inline and getattr(inline, "data", None):
                                b64 = base64.b64encode(inline.data).decode()
                                await ws_send({"type": "audio", "data": b64})
                    if getattr(sc, "turn_complete", False):
                        await ws_send({"type": "turn_complete"})

            t_up = asyncio.create_task(upstream_loop())
            t_dn = asyncio.create_task(downstream_loop())
            done, pending = await asyncio.wait({t_up, t_dn}, return_when=asyncio.FIRST_COMPLETED)
            for p in pending:
                p.cancel()
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.warning("V-CIP live session ended: %s", exc)
        await ws_send({"type": "error", "message": "Live voice guide paused — you can still complete the camera capture steps below."})


# -------------------- Console Concurrent Audit Endpoints --------------------

@console_router.get("/sessions", summary="List RBI V-CIP Video KYC sessions for Concurrent Audit")
def list_vkyc_sessions(
    status: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    session: Session = Depends(db),
):
    rows = VideoKycService(session).list_sessions(status=status, limit=limit)
    return {
        "items": [serialize_vkyc(r, include_images=False) for r in rows],
        "count": len(rows),
    }


@console_router.get("/sessions/{vkyc_id}", summary="Inspect full V-CIP session with captured Selfie & OVD photos")
def get_vkyc_console(vkyc_id: str, session: Session = Depends(db)):
    row = VideoKycService(session).get(vkyc_id)
    return {"session": serialize_vkyc(row, include_images=True)}


@console_router.post("/sessions/{vkyc_id}/audit", summary="RBI Mandatory Concurrent Audit decision (Approve / Reject)")
def audit_vkyc(
    vkyc_id: str,
    payload: VkycAuditRequest,
    session: Session = Depends(db),
    actor_name: str = Depends(require_module("operations")),
    key: str | None = Depends(idempotency_key),
):
    def work(op):
        row = VideoKycService(session).concurrent_audit(
            vkyc_id, decision=payload.decision, notes=payload.notes, actor=actor_name
        )
        return {"session": serialize_vkyc(row, include_images=False)}

    return run_operation(
        session,
        operation_type="VKYC_CONCURRENT_AUDIT",
        key=key,
        payload={"vkyc_id": vkyc_id, "decision": payload.decision, "notes": payload.notes},
        actor_name=actor_name,
        account_id=None,
        fn=work,
    )
