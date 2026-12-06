"""A fake `/api/cms/v1/unhold/voice` WebSocket for trying the console's "Voice call (harness)"
panel without the real server voice layer.

It wraps the real app (so the console, the seed data and the account picker all work) and adds
one WebSocket route that speaks the shared voice protocol with canned replies:

    CMS_DATABASE_URL=sqlite:///var/voice_ui.db .venv/bin/python -m cms.seed --reset
    CMS_DATABASE_URL=sqlite:///var/voice_ui.db .venv/bin/python -m uvicorn scripts.voice_fake_server:app --port 8041

Then open http://127.0.0.1:8041/console/#/agents. Type (or say) these to drive the client:

    anything              -> reply "You said: ..." (state, agent, language, timings)
    wait ...              -> a filler ("One moment please."), 1.5 s later the reply
    confirm ...           -> a reply carrying a pending confirmation
    long ...              -> a long reply (about 6 s of audio) to practise barge-in
    notts ...             -> tts=server only: TTS_UNAVAILABLE warning, then the reply as text
    silence ...           -> reply, then 2 s later a silence prompt, 2 s later closed SILENCE
    escalate ...          -> reply, then closed ESCALATED
    drop ...              -> the socket dies without a goodbye (use "Resume call")
    bye ...               -> reply, then closed ENDED

Account ids: "unknown" closes 4404, "busy" closes 4409; a missing actor closes 4401.
Everything the fake receives is kept at GET /_fake/log (JSON), cleared by DELETE /_fake/log.
"""
from __future__ import annotations

import asyncio
import json
import math
import struct
import time
import uuid

from fastapi import WebSocket, WebSocketDisconnect

from app import app

LOG: list[dict] = []
SESSIONS: dict[str, dict] = {}


def _tone(seconds: float, rate: int = 24000, hz: float = 220.0) -> bytes:
    n = int(seconds * rate)
    return b"".join(
        struct.pack("<h", int(9000 * math.sin(2 * math.pi * hz * i / rate) * min(1, i / 400, (n - i) / 400)))
        for i in range(n)
    )


async def _speak(ws: WebSocket, seconds: float, state: dict) -> None:
    """Stream a tone as server TTS audio in 100 ms chunks; stops early when `state['stop']` is set."""
    await ws.send_json({"type": "audio_start", "sample_rate": 24000, "encoding": "pcm16"})
    pcm = _tone(seconds)
    step = 24000 * 2 // 10  # 100 ms
    for i in range(0, len(pcm), step):
        if state.get("stop"):
            break
        await ws.send_bytes(pcm[i:i + step])
        await asyncio.sleep(0.09)
    await ws.send_json({"type": "audio_end"})


@app.get("/_fake/log")
def fake_log():
    return LOG


@app.delete("/_fake/log")
def fake_log_clear():
    LOG.clear()
    return {"cleared": True}


@app.websocket("/api/cms/v1/unhold/voice")
async def fake_voice(ws: WebSocket):
    q = ws.query_params
    await ws.accept()
    LOG.append({"event": "connect", "query": dict(q)})
    if not (q.get("actor") or ws.headers.get("x-actor")):
        await ws.close(code=4401)
        return
    account = q.get("account_id", "")
    if account == "unknown":
        await ws.close(code=4404)
        return
    if account == "busy":
        await ws.close(code=4409)
        return
    stt, tts = q.get("stt", "browser"), q.get("tts", "browser")
    language = q.get("language") or "en"
    resumed = q.get("session_id") in SESSIONS
    session_id = q.get("session_id") or f"vs_{uuid.uuid4().hex[:10]}"
    SESSIONS[session_id] = {"turns": 0}
    sess = SESSIONS[session_id]
    state = {"stop": False}
    tasks: set[asyncio.Task] = set()
    audio_bytes = 0
    await ws.send_json({
        "type": "ready", "session_id": session_id, "language": language, "stt": stt, "tts": tts,
        "greeting": "" if resumed else "Hello, this is Unhold support. How can I help you today?",
    })
    if tts == "server" and not resumed:
        t = asyncio.create_task(_speak(ws, 1.5, state))
        tasks.add(t)

    async def respond(text: str, heard: bool = False) -> None:
        sess["turns"] += 1
        low = text.lower()
        t0 = time.perf_counter()
        if heard:
            await ws.send_json({"type": "transcript", "speaker": "CUSTOMER", "text": text})
        elif stt == "browser":
            await ws.send_json({"type": "transcript", "speaker": "CUSTOMER", "text": text})
        if low.startswith("wait"):
            await ws.send_json({"type": "filler", "text": "One moment please."})
            if tts == "server":
                await _speak(ws, 0.8, state)
            await asyncio.sleep(1.5)
        if low.startswith("drop"):
            await ws.close(code=1011)
            return
        reply_text = ("Your total amount due is 4,250 rupees, due on the 18th. " * 6).strip() if low.startswith("long") \
            else f"You said: {text}"
        reply = {
            "type": "reply", "turn_id": sess["turns"], "text": reply_text,
            "state": "AWAITING_CONFIRMATION" if low.startswith("confirm") else "ACTIVE",
            "agent": "billing", "language": language if language != "hinglish" else "hinglish",
            "confirmation": {"read_back": "I will block your card ending 1234. Is that right?"} if low.startswith("confirm") else None,
            "interrupted": False,
            "timings_ms": {"stt_ms": 90 if stt == "server" else 0, "llm_ms": int((time.perf_counter() - t0) * 1000) + 640, "tts_ms": 210, "total_ms": 940},
        }
        state["stop"] = False
        if tts == "server" and low.startswith("notts"):
            await ws.send_json({"type": "warning", "code": "TTS_UNAVAILABLE"})
            await ws.send_json(reply)
        else:
            await ws.send_json(reply)
            if tts == "server":
                await _speak(ws, 6.0 if low.startswith("long") else 1.6, state)
        if low.startswith("silence"):
            await asyncio.sleep(2)
            await ws.send_json({"type": "silence", "text": "Are you still there?"})
            if tts == "server":
                await _speak(ws, 0.8, state)
            await asyncio.sleep(2)
            await ws.send_json({"type": "closed", "reason": "SILENCE"})
            await ws.close(code=1000)
        elif low.startswith("escalate"):
            await ws.send_json({"type": "closed", "reason": "ESCALATED"})
            await ws.close(code=1000)
        elif low.startswith("bye"):
            await ws.send_json({"type": "closed", "reason": "ENDED"})
            await ws.close(code=1000)

    def spawn(coro) -> None:
        t = asyncio.create_task(coro)
        tasks.add(t)
        t.add_done_callback(tasks.discard)

    try:
        while True:
            m = await ws.receive()
            if m.get("type") == "websocket.disconnect":
                break
            if m.get("bytes") is not None:
                audio_bytes += len(m["bytes"])
                continue
            msg = json.loads(m["text"])
            LOG.append({"event": "recv", **({"audio_bytes_before": audio_bytes} if msg["type"] == "audio_end" else {}), **msg})
            kind = msg.get("type")
            if kind == "ping":
                await ws.send_json({"type": "pong"})
            elif kind == "utterance":
                spawn(respond(msg.get("text", "")))
            elif kind == "audio_end":
                heard = f"wait this is {audio_bytes // 32} milliseconds of speech" if audio_bytes else "hello"
                audio_bytes = 0
                spawn(respond(heard, heard=True))
            elif kind == "interrupt":
                state["stop"] = True
            elif kind == "end":
                await ws.send_json({"type": "closed", "reason": "ENDED"})
                await ws.close(code=1000)
                break
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        for t in list(tasks):
            t.cancel()
