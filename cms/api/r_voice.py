"""The voice layer's WebSocket: one browser call on the voice harness.

``GET /api/cms/v1/unhold/voice`` (see docs/voice.md for the message protocol). Authentication is
the same as the ``/unhold/live`` sockets (``actor`` and ``sig`` query parameters, or the X-Actor
headers); like them it happens in the handler, because a WebSocket never passes through the
HTTP dependencies. The socket is accepted first and closed with a code afterwards, so a browser
can read why (a refused handshake only shows as an anonymous failure).
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketDisconnect

from agents.voice import provider
from agents.voice.session import CallRejected, VoiceCall
from cms.core.db import session_scope
from cms.core.errors import ApiError
from cms.core.security import authenticate
from cms.models import Account

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/unhold", tags=["Unhold"])


async def _refuse(websocket: WebSocket, code: int, error: str, message: str) -> None:
    try:
        await websocket.send_json({"type": "error", "code": error, "message": message})
        await websocket.close(code=code)
    except Exception:                                # the client already left
        pass


def _account_exists(account_id: str) -> bool:
    with session_scope() as db:
        return db.get(Account, account_id) is not None


@router.websocket("/voice")
async def unhold_voice(
    websocket: WebSocket,
    account_id: str | None = None,
    language: str | None = None,
    session_id: str | None = None,
    stt: str = "browser",
    tts: str = "browser",
):
    """A voice call: caller utterances in (text, or PCM16 16 kHz audio with ``stt=server``),
    harness replies out (text, and PCM16 24 kHz audio with ``tts=server``)."""
    await websocket.accept()
    try:
        authenticate(
            x_actor=websocket.headers.get("X-Actor") or websocket.query_params.get("actor"),
            x_actor_signature=(websocket.headers.get("X-Actor-Signature")
                               or websocket.query_params.get("sig")),
        )
    except ApiError:
        return await _refuse(websocket, 4401, "UNAUTHENTICATED", "a valid actor signature is required")
    if not account_id or not await asyncio.to_thread(_account_exists, account_id):
        return await _refuse(websocket, 4404, "ACCOUNT_NOT_FOUND", "account not found")

    async def send_json(frame: dict[str, Any]) -> None:
        await websocket.send_text(json.dumps(frame, ensure_ascii=False))

    async def close_socket(code: int) -> None:
        await websocket.close(code=code)

    stt_mode = "server" if stt.lower() == "server" else "browser"
    tts_mode = "server" if tts.lower() == "server" else "browser"
    call = VoiceCall(
        account_id=account_id, send_json=send_json, send_bytes=websocket.send_bytes,
        close_socket=close_socket, stt=provider.stt_provider() if stt_mode == "server" else None,
        tts=provider.tts_provider() if tts_mode == "server" else None,
        stt_mode=stt_mode, tts_mode=tts_mode, language=language, session_id=session_id)
    try:
        await call.start()
    except CallRejected as exc:
        return await _refuse(websocket, exc.close_code, exc.code, exc.message)

    async def receive() -> None:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            if message.get("bytes") is not None:
                call.on_audio(message["bytes"])
                continue
            try:
                event = json.loads(message.get("text") or "")
                kind = event.get("type")
            except (json.JSONDecodeError, AttributeError):
                await send_json({"type": "error", "code": "BAD_FRAME",
                                 "message": "frames are JSON objects with a type"})
                continue
            if kind == "utterance":
                confidence = event.get("confidence")
                await call.on_utterance(
                    str(event.get("text") or ""),
                    float(confidence) if isinstance(confidence, (int, float)) else None,
                    event.get("language") if isinstance(event.get("language"), str) else None)
            elif kind == "audio_end":
                await call.on_audio_end()
            elif kind == "interrupt":
                await call.on_interrupt()
            elif kind == "ping":
                await send_json({"type": "pong"})
            elif kind == "end":
                await call.on_end()
                return
            else:
                await send_json({"type": "error", "code": "UNKNOWN_FRAME",
                                 "message": f"unknown frame type {str(kind)[:32]}"})

    reader = asyncio.create_task(receive())
    closed = asyncio.create_task(call.ended.wait())
    try:
        await asyncio.wait({reader, closed}, return_when=asyncio.FIRST_COMPLETED)
    except WebSocketDisconnect:
        pass
    finally:
        for task in (reader, closed):
            if not task.done():
                task.cancel()
        await asyncio.gather(reader, closed, return_exceptions=True)
        await call.shutdown()
