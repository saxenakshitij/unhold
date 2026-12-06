"""The per-call state machine of the voice layer.

A call is one WebSocket and one harness voice session. The caller's words go in as text (typed by
the browser's own recogniser, or transcribed here from PCM), one finished utterance at a time;
each runs ONE harness turn (``run_turn``: the harness is never bypassed, it owns verification,
read-backs and "yes before a write"); the reply goes back as text and, when asked, as audio.

States (derived, never stored):

* ``idle``      nothing in flight; the silence timers run
* ``listening`` caller audio is being collected (stt=server)
* ``thinking``  an utterance is being transcribed or a harness turn is running
* ``speaking``  the reply is being streamed (or is still playing on the client)

Timers: a turn slower than ``voice_turn_filler_s`` gets one spoken filler; a caller silent for
``voice_silence_prompt_s`` while the agent is idle is asked "are you still there?"; total silence
of ``voice_silence_end_s`` closes the call.

Barge-in (``interrupt``): the in-flight turn is cancelled if it can be (see
``orchestrator.TurnProbe``); a turn that has begun a write, or is saving its result, is never
cancelled, it finishes and its reply is delivered flagged ``interrupted``. If the agent was
already speaking, the audio stops and the stored agent turn is marked ``interrupted``.

Nothing here stores audio, and no transcript is logged: only counts and timings go into spans.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from array import array
from dataclasses import dataclass
from enum import Enum
from typing import Any, Awaitable, Callable

from sqlalchemy import select

from agents.harness import locale, orchestrator as orch
from agents.harness.llm import ModelFailed
from agents.harness.phrases import say
from agents.harness.states import TERMINAL, State
from agents.voice.provider import (AGENT_VOICE_GENDER, ProviderFailed, ProviderUnavailable,
                                   STT_SAMPLE_RATE, TTS_SAMPLE_RATE, SttProvider, TtsProvider)
from cms.core.config import settings
from cms.core.db import session_scope
from cms.core.errors import ApiError
from cms.domain import languages
from cms.models import VoiceSession, VoiceTurn
from cms.models_agent import AgentSpan, AgentToolCall
from cms.services.conversation_store import ConversationStore

logger = logging.getLogger(__name__)

AUDIO_CHUNK_BYTES = 8192                     # protocol: binary audio frames are at most 8 KB
MAX_UTTERANCE_S = 30                         # caller audio kept for one utterance
MAX_UTTERANCE_BYTES = STT_SAMPLE_RATE * 2 * MAX_UTTERANCE_S
MIN_UTTERANCE_BYTES = STT_SAMPLE_RATE * 2 // 5     # under 0.2 s is a click, not speech
SPEECH_ENERGY = 300                          # mean |sample| above this counts as caller speech
TEXT_MAX = 2000                              # same cap as POST /chat

#: harness state -> the reason sent in {"type": "closed"}
CLOSE_REASONS = {State.COMPLETED.value: "ENDED", State.ESCALATED.value: "ESCALATED",
                 State.FAILED.value: "ERROR"}

SendJson = Callable[[dict[str, Any]], Awaitable[None]]
SendBytes = Callable[[bytes], Awaitable[None]]
CloseSocket = Callable[[int], Awaitable[None]]


class CallState(str, Enum):
    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"


class CallRejected(Exception):
    """The call cannot start: an error frame is sent, then the socket closes with ``close_code``."""

    def __init__(self, code: str, message: str, close_code: int):
        super().__init__(message)
        self.code, self.message, self.close_code = code, message, close_code


@dataclass
class _Job:
    kind: str                                # "text" | "audio"
    text: str = ""
    confidence: float | None = None
    language: str | None = None
    pcm: bytes = b""


@dataclass
class _Speech:
    ok: bool = True
    first_chunk_ms: int = 0
    total_ms: int = 0
    audio_s: float = 0.0
    characters: int = 0
    status: str = "OK"
    provider: str = ""


def has_speech(pcm: bytes) -> bool:
    """Whether a PCM16 frame holds sound above room noise (cheap: samples are strided)."""
    usable = pcm[:len(pcm) // 2 * 2]
    if not usable:
        return False
    samples = array("h")
    samples.frombytes(usable)
    if sys.byteorder == "big":
        samples.byteswap()
    sub = samples[::4] or samples
    return sum(abs(s) for s in sub) / len(sub) > SPEECH_ENERGY


#: How long a browser takes to speak a character (about 15 characters a second): the silence
#: clock waits for the client to finish speaking before it starts counting.
PLAYBACK_S_PER_CHAR = 0.065


def _estimated_playback_s(text: str) -> float:
    return len(text) * PLAYBACK_S_PER_CHAR


# ---------------------------------------------------------------------------
# database helpers (each its own short transaction, run in a worker thread)
# ---------------------------------------------------------------------------
def _resume_call(account_id: str, session_id: str) -> dict[str, Any]:
    from datetime import datetime, timezone

    with session_scope() as db:
        vs = db.get(VoiceSession, session_id)
        if vs is None:
            raise CallRejected("SESSION_NOT_FOUND", "no call with that session_id", 4404)
        if vs.account_id != account_id:
            raise CallRejected("ACCOUNT_MISMATCH", "that call is about a different account", 4404)
        until = vs.turn_lease_until
        if vs.turn_lease_owner and until is not None:
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
            if until > datetime.now(timezone.utc):
                raise CallRejected("TURN_IN_PROGRESS",
                                   "another turn on this call is still being processed", 4409)
        terminal = State(vs.state or State.GREETING.value) in TERMINAL
        if vs.ended_at is not None and not terminal:     # the call dropped; it is live again
            vs.ended_at = None
            vs.session_status = "ACTIVE"
        return {"language": vs.language, "terminal": terminal}


def _store_line(vs_id: str, text: str, mode: str, route: str) -> str:
    """A fixed line the voice layer said (greeting, silence prompt) as an agent turn."""
    with session_scope() as db:
        turn = ConversationStore(db).append_turn(
            vs_id, "AGENT", text, language=mode, agent_code=orch.COORDINATOR, route=route)
        return turn.turn_id


def _after_turn(vs_id: str, *, interrupted: bool, confidence: float | None, language: str,
                stt: dict[str, Any]) -> dict[str, str | None]:
    """After a harness turn: find its agent turn, complete the caller's turn with what only the
    voice layer knows, and record the STT span linked to the turn. Returns the turn ids."""
    with session_scope() as db:
        agent = db.scalar(select(VoiceTurn).where(
            VoiceTurn.session_id == vs_id, VoiceTurn.speaker == "AGENT"
        ).order_by(VoiceTurn.sequence_no.desc()).limit(1))
        if agent is None:
            return {"turn_id": None, "span_id": None}
        customer = db.scalar(select(VoiceTurn).where(
            VoiceTurn.session_id == vs_id, VoiceTurn.speaker == "CUSTOMER",
            VoiceTurn.sequence_no < agent.sequence_no
        ).order_by(VoiceTurn.sequence_no.desc()).limit(1))
        if interrupted:
            agent.interrupted = True
        if customer is not None:
            if confidence is not None:
                customer.stt_confidence_bp = int(round(max(0.0, min(1.0, confidence)) * 10000))
            customer.language = (language or "")[:12] or None
        turn_span = db.scalar(select(AgentSpan).where(
            AgentSpan.turn_id == agent.turn_id, AgentSpan.span_type == "TURN").limit(1))
        parent = turn_span.span_id if turn_span else None
        ConversationStore(db).record_span(
            vs_id, span_type="STT", name="stt", turn_id=agent.turn_id, parent_span_id=parent,
            model=stt.pop("model", None), latency_ms=stt.pop("latency_ms", None), metadata=stt)
        return {"turn_id": agent.turn_id, "span_id": parent}


def _record_stt_only(vs_id: str, turn_id: str | None, stt: dict[str, Any]) -> None:
    """The STT span of a cancelled turn, linked to the caller's own turn."""
    with session_scope() as db:
        ConversationStore(db).record_span(
            vs_id, span_type="STT", name="stt", turn_id=turn_id, status="CANCELLED",
            model=stt.pop("model", None), latency_ms=stt.pop("latency_ms", None), metadata=stt)


def _record_tts(vs_id: str, turn_id: str | None, parent: str | None, speech: _Speech,
                language: str) -> None:
    with session_scope() as db:
        ConversationStore(db).record_span(
            vs_id, span_type="TTS", name="tts", turn_id=turn_id, parent_span_id=parent,
            latency_ms=speech.total_ms, status=speech.status,
            metadata={"provider": speech.provider, "characters": speech.characters,
                      "audio_seconds": round(speech.audio_s, 2),
                      "first_chunk_ms": speech.first_chunk_ms, "language": language,
                      "voice_gender": AGENT_VOICE_GENDER})


def _mark_interrupted(vs_id: str, turn_id: str) -> None:
    with session_scope() as db:
        turn = db.get(VoiceTurn, turn_id)
        if turn is not None and turn.session_id == vs_id:
            turn.interrupted = True


def _write_in_flight(vs_id: str, turn_id: str | None) -> bool:
    """A side-effecting tool the specialist started this turn (a protective write that needs no
    confirmation) has begun or finished: its result must still reach the caller."""
    if not turn_id:
        return False
    with session_scope() as db:
        return db.scalar(select(AgentToolCall.tool_call_id).where(
            AgentToolCall.session_id == vs_id, AgentToolCall.turn_id == turn_id,
            (AgentToolCall.status == "IN_PROGRESS") | AgentToolCall.operation_id.is_not(None)
        ).limit(1)) is not None


def _close_record(vs_id: str, outcome: str | None) -> None:
    """End the call's record (the harness already did when it ended the call itself)."""
    from agents.harness import memory

    with session_scope() as db:
        vs = db.get(VoiceSession, vs_id)
        if vs is None or vs.ended_at is not None and vs.session_status != "ACTIVE":
            return
        ConversationStore(db).close_session(vs_id)
        if outcome and not vs.outcome:
            vs.outcome = outcome
        memory.write_close_memory(db, vs_id)


# ---------------------------------------------------------------------------
# the call
# ---------------------------------------------------------------------------
class VoiceCall:
    def __init__(self, *, account_id: str, send_json: SendJson, send_bytes: SendBytes,
                 close_socket: CloseSocket, stt: SttProvider | None, tts: TtsProvider | None,
                 stt_mode: str = "browser", tts_mode: str = "browser",
                 language: str | None = None, session_id: str | None = None, engine: Any = None):
        self.account_id = account_id
        self._send_json, self._send_bytes, self._close_socket = send_json, send_bytes, close_socket
        self.stt, self.tts = stt, tts
        self.stt_mode = "server" if stt_mode == "server" and stt is not None else "browser"
        self._stt_unavailable = stt_mode == "server" and stt is None
        self.tts_mode = "server" if tts_mode == "server" else "browser"
        self._language_param = language
        self.language = orch.harness_mode(language) or "en-IN"
        self.session_id: str | None = session_id
        self.engine = engine
        self._resumed = bool(session_id)

        self._send_lock = asyncio.Lock()
        self._audio_lock = asyncio.Lock()
        self._jobs: asyncio.Queue[_Job] = asyncio.Queue()
        self._tasks: list[asyncio.Task] = []
        self._turn_task: asyncio.Task | None = None
        self._speech_task: asyncio.Task | None = None
        self._filler_task: asyncio.Task | None = None
        self._filler_fired = False
        self._probe: orch.TurnProbe | None = None
        self._interrupt_pending = False
        self._buffer = bytearray()
        self._overflow = False
        self._last_agent_turn: str | None = None     # barge-in marks this one
        self._silent_since = time.monotonic()
        self._prompted = False
        self._ended = False
        self._ws_dead = False
        self.ended = asyncio.Event()                 # set when the call is over (either side)
        self.end_reason: str | None = None

    # -- state -------------------------------------------------------------------------------
    @property
    def state(self) -> CallState:
        if self._turn_task is not None and not self._turn_task.done() or not self._jobs.empty():
            return CallState.THINKING
        if self._speech_task is not None and not self._speech_task.done():
            return CallState.SPEAKING
        if time.monotonic() < self._silent_since:
            return CallState.SPEAKING                # the client is still playing it
        if self._buffer:
            return CallState.LISTENING
        return CallState.IDLE

    # -- sending -----------------------------------------------------------------------------
    async def _send(self, frame: dict[str, Any]) -> None:
        if self._ws_dead:
            return
        try:
            async with self._send_lock:
                await self._send_json(frame)
        except Exception:                            # the socket is gone; the call will end
            self._ws_dead = True

    async def _send_audio(self, chunk: bytes) -> None:
        if self._ws_dead:
            return
        try:
            async with self._send_lock:
                await self._send_bytes(chunk)
        except Exception:
            self._ws_dead = True

    # -- start -------------------------------------------------------------------------------
    async def start(self) -> None:
        """Open (or resume) the harness call and send ``ready`` with the greeting. Raises
        ``CallRejected`` when the call cannot start."""
        if self.session_id:
            info = await asyncio.to_thread(_resume_call, self.account_id, self.session_id)
            if info["language"] and not self._language_param:
                self.language = orch.harness_mode(info["language"]) or self.language
        else:
            self.session_id = await orch.open_session(self.account_id, None, channel="VOICE")
        greeting = say("HOW_CAN_I_HELP" if self._resumed else "GREETING", self.language)
        await self._send({"type": "ready", "session_id": self.session_id,
                          "language": self.language, "stt": self.stt_mode, "tts": self.tts_mode,
                          "greeting": greeting})
        if self._stt_unavailable:
            await self._send({"type": "warning", "code": "STT_UNAVAILABLE",
                              "message": "server speech recognition is not configured; "
                                         "send utterances as text"})
        self._last_agent_turn = await asyncio.to_thread(
            _store_line, self.session_id, greeting, self.language, "voice:greeting")
        self._silent_since = time.monotonic()
        self._speech_task = asyncio.create_task(
            self._speak_line(greeting, self.language, self._last_agent_turn))
        self._tasks = [asyncio.create_task(self._worker()), asyncio.create_task(self._silence_watch())]

    # -- inbound events ----------------------------------------------------------------------
    async def on_utterance(self, text: str, confidence: float | None = None,
                           language: str | None = None) -> None:
        text = (text or "").strip()[:TEXT_MAX]
        if not text or self._ended:
            return
        await self._caller_spoke()
        self._jobs.put_nowait(_Job("text", text=text, confidence=confidence, language=language))

    def on_audio(self, pcm: bytes) -> None:
        if self._ended or self.stt_mode != "server":
            return
        if has_speech(pcm):
            self._mark_active()
        if self._overflow:
            return
        if len(self._buffer) + len(pcm) > MAX_UTTERANCE_BYTES:
            self._overflow = True
            self._buffer.clear()
            return
        self._buffer.extend(pcm)

    async def on_audio_end(self) -> None:
        if self._ended:
            return
        pcm, overflow = bytes(self._buffer[:len(self._buffer) // 2 * 2]), self._overflow
        self._buffer.clear()
        self._overflow = False
        if overflow:
            await self._send({"type": "error", "code": "AUDIO_TOO_LONG",
                              "message": f"an utterance is at most {MAX_UTTERANCE_S} seconds"})
            return
        if self.stt_mode != "server":
            await self._send({"type": "error", "code": "STT_UNAVAILABLE",
                              "message": "server speech recognition is not configured"})
            return
        if len(pcm) < MIN_UTTERANCE_BYTES:
            return
        await self._caller_spoke()
        self._jobs.put_nowait(_Job("audio", pcm=pcm))

    async def on_interrupt(self) -> None:
        """The caller started speaking over the agent."""
        if self._ended:
            return
        cancelled = False
        reason = None
        busy = self._turn_task is not None and not self._turn_task.done()
        if busy:
            probe = self._probe
            safe = probe is None or probe.cancellable
            if safe and probe is not None and await asyncio.to_thread(
                    _write_in_flight, self.session_id, probe.turn_id):
                safe = False
            if safe:
                cancelled = True
                self._drop_queued()
                await self._cancel_task(self._turn_task)
                await self._cancel_task(self._filler_task)
            else:
                # a write is running or being saved: let it finish, say so in the reply
                self._interrupt_pending = True
                reason = "WRITE_IN_PROGRESS"
        else:
            self._drop_queued()
        if await self._stop_speech():
            reason = reason or "SPEECH_STOPPED"
        self._mark_active()
        await self._send({"type": "interrupted", "cancelled": cancelled, "reason": reason})

    async def on_end(self) -> None:
        await self.finish("ENDED")

    # -- helpers -----------------------------------------------------------------------------
    def _mark_active(self) -> None:
        self._silent_since = time.monotonic()
        self._prompted = False

    async def _caller_spoke(self) -> None:
        """A new utterance. Speaking over audio that is still being streamed is an interrupt of
        it (no frame: the client knows it just spoke); a reply the client may still be playing
        is not assumed to be cut off unless the client says so with ``interrupt``."""
        await self._stop_speech(explicit=False)
        self._mark_active()
        self._last_agent_turn = None

    def _drop_queued(self) -> None:
        while not self._jobs.empty():
            self._jobs.get_nowait()

    @staticmethod
    async def _cancel_task(task: asyncio.Task | None) -> None:
        if task is None or task.done():
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _stop_speech(self, *, explicit: bool = True) -> bool:
        """Stop the agent talking and mark what it was saying interrupted. True when it was
        speaking: streaming, or (for an explicit ``interrupt``, which the client sends while it
        is playing) still playing on the client by our estimate."""
        streaming = self._speech_task is not None and not self._speech_task.done()
        was_speaking = streaming or (explicit and time.monotonic() < self._silent_since)
        await self._cancel_task(self._speech_task)
        await self._cancel_task(self._filler_task)
        self._silent_since = time.monotonic()
        if was_speaking and self._last_agent_turn and self.session_id:
            await asyncio.to_thread(_mark_interrupted, self.session_id, self._last_agent_turn)
        return was_speaking

    # -- the worker: one utterance at a time ----------------------------------------------------
    async def _worker(self) -> None:
        while not self._ended:
            job = await self._jobs.get()
            self._turn_task = asyncio.create_task(self._turn(job))
            try:
                # shielded: ending the call cancels this worker, which must not cancel a turn
                # that has begun a write (``finish`` decides about the turn itself)
                await asyncio.shield(self._turn_task)
            except asyncio.CancelledError:
                if self._ended or not self._turn_task.cancelled():
                    raise
            except Exception:
                logger.exception("voice turn failed")

    async def _turn(self, job: _Job) -> None:
        probe = self._probe = orch.TurnProbe()
        self._interrupt_pending = False
        stt_span: dict[str, Any] = {"provider": "browser", "mode": "browser",
                                    "confidence": job.confidence}
        text, confidence, spoken_language = job.text, job.confidence, job.language
        stt_ms = 0
        filler: asyncio.Task | None = None
        keep_filler = False
        try:
            if job.kind == "audio":
                started = time.monotonic()
                try:
                    heard = await self.stt.transcribe(job.pcm, self.language)
                except ProviderUnavailable as exc:
                    return await self._send({"type": "error", "code": "STT_UNAVAILABLE",
                                             "message": str(exc)})
                except ProviderFailed as exc:
                    return await self._send({"type": "error", "code": "STT_FAILED",
                                             "message": str(exc)})
                stt_ms = int((time.monotonic() - started) * 1000)
                text, confidence, spoken_language = heard.text.strip()[:TEXT_MAX], heard.confidence, heard.language
                stt_span = {"provider": self.stt.name, "mode": "server", "confidence": confidence,
                            "audio_seconds": round(len(job.pcm) / (STT_SAMPLE_RATE * 2), 2),
                            "model": getattr(self.stt, "model", None), "latency_ms": stt_ms}
                if not text:
                    return                           # no speech: nothing to answer
            stt_span["characters"] = len(text)
            await self._send({"type": "transcript", "speaker": "CUSTOMER", "text": text})

            filler_mode = locale.locale_for_script(text) or self.language
            self._filler_fired = False
            filler = self._filler_task = asyncio.create_task(self._filler_after(filler_mode))
            started = time.monotonic()
            try:
                result = await orch.run_turn(
                    self.account_id, text, session_id=self.session_id, engine=self.engine,
                    language=languages.normalise(spoken_language or self._language_param),
                    channel="VOICE", probe=probe)
            except ModelFailed as exc:
                return await self._send({"type": "error", "code": "NO_MODEL_CONFIGURED",
                                         "message": str(exc)})
            except ApiError as exc:                  # e.g. 409 TURN_IN_PROGRESS
                return await self._send({"type": "error", "code": exc.code, "message": exc.message})
            harness_ms = int((time.monotonic() - started) * 1000)
            if not self._filler_fired:
                filler.cancel()
            keep_filler = True                       # a filler already being spoken is finished
            self.language = result.language or self.language

            interrupted = self._interrupt_pending
            ids = await asyncio.to_thread(
                _after_turn, self.session_id, interrupted=interrupted, confidence=confidence,
                language=result.language, stt=dict(stt_span))
            self._last_agent_turn = ids["turn_id"]
            frame = {"type": "reply", "turn_id": ids["turn_id"], "text": result.reply,
                     "state": result.state, "agent": result.agent, "language": result.language,
                     "confirmation": result.confirmation, "interrupted": interrupted,
                     "timings_ms": {"stt": stt_ms, "harness": harness_ms, "tts": 0}}
            # speech runs on its own task, so the turn is over (and an interrupt can stop it)
            self._speech_task = asyncio.create_task(self._deliver_reply(frame, result.state, ids))
        except asyncio.CancelledError:
            if probe.turn_id and self.session_id:
                await asyncio.shield(asyncio.to_thread(
                    _record_stt_only, self.session_id, probe.turn_id, dict(stt_span)))
            raise
        finally:
            if filler is not None and not keep_filler:
                filler.cancel()
                self._filler_fired = False

    async def _filler_after(self, mode: str) -> None:
        await asyncio.sleep(settings.voice_turn_filler_s)
        self._filler_fired = True
        text = say("FILLER", mode)
        await self._send({"type": "filler", "text": text})
        await self._stream_audio(text, mode)           # filler audio has no span: a few words

    # -- speaking ----------------------------------------------------------------------------
    async def _deliver_reply(self, frame: dict[str, Any], state: str, ids: dict[str, str | None]) -> None:
        mode = frame["language"] or self.language
        speech = await self._stream_audio(frame["text"], mode, frame=frame, turn_id=ids["turn_id"],
                                          parent=ids["span_id"])
        self._after_speech(frame["text"], speech)
        reason = CLOSE_REASONS.get(state)
        if reason:                                  # the harness ended the call
            await self.finish(reason, from_speech=True)

    async def _speak_line(self, text: str, mode: str, turn_id: str | None, *,
                          restart_clock: bool = True) -> None:
        """A harness-free line (greeting, silence prompt): spoken like a reply, with a TTS span."""
        speech = await self._stream_audio(text, mode, turn_id=turn_id)
        if restart_clock:
            self._after_speech(text, speech)

    def _after_speech(self, text: str, speech: _Speech) -> None:
        """The silence clock starts when the client finishes playing, not when we stop sending."""
        playing = speech.audio_s if (self.tts_mode == "server" and speech.ok and speech.audio_s) \
            else _estimated_playback_s(text)
        self._silent_since = time.monotonic() + max(0.0, playing - speech.total_ms / 1000)
        self._prompted = False

    async def _stream_audio(self, text: str, mode: str, *, frame: dict[str, Any] | None = None,
                            turn_id: str | None = None, parent: str | None = None) -> _Speech:
        """Send ``frame`` (once) and, for tts=server, the audio. The reply frame goes out when the
        first audio chunk is ready, so it carries the TTS latency and the text appears with the
        voice. A missing or failing provider sends ``warning TTS_UNAVAILABLE`` and no audio."""
        speech = _Speech(characters=len(text))
        sent = False

        async def send_frame() -> None:
            nonlocal sent
            if frame is not None and not sent:
                sent = True
                await self._send(frame)

        if self.tts_mode != "server":
            await send_frame()
            return speech
        provider = self.tts
        if provider is None:
            await send_frame()
            await self._send({"type": "warning", "code": "TTS_UNAVAILABLE",
                              "message": "text-to-speech is not configured; speak the text"})
            speech.ok, speech.status = False, "UNAVAILABLE"
            return speech
        speech.provider = provider.name
        started = time.monotonic()
        async with self._audio_lock:
            started_audio = False
            carry = b""
            try:
                chunks = provider.synthesize(text, mode, AGENT_VOICE_GENDER).__aiter__()
                try:
                    first = await chunks.__anext__()
                except StopAsyncIteration:
                    first = None
                speech.first_chunk_ms = int((time.monotonic() - started) * 1000)
                if first is None:
                    raise ProviderFailed("the provider returned no audio")
                if frame is not None:
                    frame["timings_ms"]["tts"] = speech.first_chunk_ms
                await send_frame()
                await self._send({"type": "audio_start", "sample_rate": TTS_SAMPLE_RATE,
                                  "encoding": "pcm16"})
                started_audio = True

                async def emit(data: bytes) -> None:
                    nonlocal carry
                    data = carry + data
                    whole = len(data) // 2 * 2
                    carry = data[whole:]
                    for at in range(0, whole, AUDIO_CHUNK_BYTES):
                        piece = data[at:min(at + AUDIO_CHUNK_BYTES, whole)]
                        speech.audio_s += len(piece) / (TTS_SAMPLE_RATE * 2)
                        await self._send_audio(piece)

                await emit(first)
                async for data in chunks:
                    await emit(data)
                await self._send({"type": "audio_end"})
            except asyncio.CancelledError:
                speech.status = "INTERRUPTED"
                if started_audio:
                    await asyncio.shield(self._send({"type": "audio_end"}))
                else:
                    await asyncio.shield(send_frame())
                speech.total_ms = int((time.monotonic() - started) * 1000)
                if turn_id:
                    await asyncio.shield(asyncio.to_thread(
                        _record_tts, self.session_id, turn_id, parent, speech, mode))
                raise
            except (ProviderUnavailable, ProviderFailed) as exc:
                speech.ok, speech.status = False, "FAILED"
                if started_audio:
                    await self._send({"type": "audio_end"})
                await send_frame()
                await self._send({"type": "warning", "code": "TTS_UNAVAILABLE", "message": str(exc)})
            except Exception as exc:
                logger.error("tts failed: %s", type(exc).__name__)
                speech.ok, speech.status = False, "FAILED"
                if started_audio:
                    await self._send({"type": "audio_end"})
                await send_frame()
                await self._send({"type": "warning", "code": "TTS_UNAVAILABLE",
                                  "message": "text-to-speech failed"})
        speech.total_ms = int((time.monotonic() - started) * 1000)
        if turn_id:
            await asyncio.to_thread(_record_tts, self.session_id, turn_id, parent, speech, mode)
        return speech

    # -- silence -----------------------------------------------------------------------------
    async def _silence_watch(self) -> None:
        poll = max(0.02, min(0.25, settings.voice_silence_prompt_s / 4))
        while not self._ended:
            await asyncio.sleep(poll)
            if self.state in (CallState.THINKING, CallState.SPEAKING):
                continue
            quiet = time.monotonic() - self._silent_since
            if quiet >= settings.voice_silence_end_s:
                await self.finish("SILENCE")
                return
            if quiet >= settings.voice_silence_prompt_s and not self._prompted:
                self._prompted = True
                text = say("SILENCE_PROMPT", self.language)
                await self._send({"type": "silence", "text": text})
                turn_id = await asyncio.to_thread(
                    _store_line, self.session_id, text, self.language, "voice:silence")
                self._last_agent_turn = turn_id
                # the 20 s total is not restarted by the prompt
                self._speech_task = asyncio.create_task(
                    self._speak_line(text, self.language, turn_id, restart_clock=False))

    # -- ending ------------------------------------------------------------------------------
    async def finish(self, reason: str, *, from_speech: bool = False) -> None:
        """End the call: send ``closed``, close the record, close the socket. A turn that began
        a write is waited for, never cancelled."""
        if self._ended:
            return
        self._ended = True
        self.end_reason = reason
        me = asyncio.current_task()
        for task in self._tasks:
            if task is not me:
                task.cancel()
        self._drop_queued()
        waited = False
        turn = self._turn_task
        if turn is not None and not turn.done() and turn is not me:
            if self._probe is None or self._probe.cancellable:
                await self._cancel_task(turn)
            else:
                waited = True            # a write is running or being saved: it finishes
                try:
                    await asyncio.wait_for(asyncio.shield(turn), settings.harness_turn_deadline_s
                                           + settings.harness_lease_grace_s)
                except Exception:
                    pass
        speech = self._speech_task
        if speech is not None and not speech.done() and speech is not me:
            if waited:                   # and its reply is delivered before the call closes
                try:
                    await asyncio.wait_for(asyncio.shield(speech), 15)
                except Exception:
                    pass
            elif not from_speech:
                await self._cancel_task(speech)
        await self._cancel_task(self._filler_task)
        await self._send({"type": "closed", "reason": reason})
        if self.session_id:
            outcome = {"SILENCE": "NO_RESPONSE", "ENDED": "CALLER_ENDED"}.get(reason)
            await asyncio.to_thread(_close_record, self.session_id, outcome)
        try:
            await self._close_socket(1000)
        except Exception:
            pass
        self.ended.set()

    async def shutdown(self) -> None:
        """The socket is gone (or the handler is leaving): stop everything, keep the record."""
        if not self._ended:
            self._ws_dead = True
            await self.finish("ENDED")
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
