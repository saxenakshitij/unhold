"""The voice layer end to end: the real WebSocket (Starlette TestClient), the real harness with a
scripted model, and fake speech providers. No network, no key, no audio device."""
from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import anyio
import pytest
from sqlalchemy import func, select
from starlette.websockets import WebSocketDisconnect

from agents.harness import locale, orchestrator as orch
from agents.harness.llm import Script
from agents.harness.phrases import say
from agents.tools import REGISTRY
from agents.voice import google_cloud, provider
from agents.voice import session as vsess
from agents.voice.gemini_stt import GeminiStt
from agents.voice.provider import (ProviderFailed, ProviderUnavailable, Transcript,
                                   wav_from_pcm16)
from cms.core import config
from cms.core.db import session_scope
from cms.models import ServiceRequest, VoiceSession, VoiceTurn
from cms.models_agent import AgentSpan
from cms.tests.harness_support import (DOB, block_card_script, comp, coord, done, session_row, spans,
                                       spec, turns, verify_details)

BASE = "/api/cms/v1/unhold/voice"


# ---------------------------------------------------------------------------
# fakes and helpers
# ---------------------------------------------------------------------------
class FakeStt:
    name = "fake-stt"
    model = "fake-model"

    def __init__(self, *texts: str, language: str | None = None, error: Exception | None = None):
        self.texts, self.language, self.error = list(texts), language, error
        self.calls: list[tuple[int, str | None]] = []

    async def transcribe(self, pcm16_16k: bytes, language_hint: str | None) -> Transcript:
        self.calls.append((len(pcm16_16k), language_hint))
        if self.error:
            raise self.error
        return Transcript(self.texts.pop(0), 0.91, self.language)


class FakeTts:
    name = "fake-tts"

    def __init__(self, sizes=(10000, 10000, 10000)):
        self.sizes, self.texts = sizes, []

    async def synthesize(self, text, language, voice_gender="MALE"):
        self.texts.append((text, language, voice_gender))
        for n in self.sizes:
            yield b"\x10\x00" * (n // 2)


class Wire:
    """A websocket with a timeout on every read (a missing frame fails, it does not hang)."""

    def __init__(self, ws):
        self.ws = ws
        self.closed = False

    def next(self, timeout: float = 8.0) -> dict:
        async def get():
            with anyio.fail_after(timeout):
                return await self.ws._send_rx.receive()
        try:
            message = self.ws.portal.call(get)
        except TimeoutError:
            raise AssertionError(f"no frame within {timeout}s") from None
        if message["type"] == "websocket.close":
            self.closed = True
            return {"type": "_close", "code": message.get("code", 1000)}
        if message.get("bytes") is not None:
            return {"type": "_bytes", "data": message["bytes"]}
        return json.loads(message["text"])

    def until(self, kind: str, timeout: float = 8.0) -> tuple[list[dict], dict]:
        """Every frame up to and including the first of this type."""
        seen = []
        while True:
            frame = self.next(timeout)
            seen.append(frame)
            if frame["type"] == kind:
                return seen[:-1], frame
            if frame["type"] == "_close":
                raise AssertionError(f"closed before {kind}: {seen}")

    def hangup(self) -> None:
        """Say goodbye and wait for the server to finish: the TestClient cancels the app the
        moment the socket context exits, which would cut the call's own clean-up short."""
        if self.closed:
            return
        try:
            self.send(type="end")
            for _ in range(200):
                if self.next(5)["type"] == "_close":
                    return
        except Exception:
            pass

    def send(self, **frame) -> None:
        self.ws.send_json(frame)

    def say(self, text: str, **extra) -> None:
        self.send(type="utterance", text=text, **extra)


@contextlib.contextmanager
def dial(client, path: str, **kwargs):
    with client.websocket_connect(path, **kwargs) as raw:
        wire = Wire(raw)
        try:
            yield wire
        finally:
            wire.hangup()


def url(world, **params) -> str:
    params = {"account_id": world.acc, "actor": "ops.one", **params}
    return BASE + "?" + "&".join(f"{k}={v}" for k, v in params.items())


@pytest.fixture()
def speech():
    """Fake providers for the process; returns (stt, tts) holders to replace per test."""
    holder = SimpleNamespace(stt=FakeStt(), tts=FakeTts())
    provider.set_providers(holder.stt, holder.tts)
    yield holder
    provider.set_providers()


def use(holder, stt=None, tts=None):
    if stt is not None:
        holder.stt = stt
    if tts is not None:
        holder.tts = tts
    provider.set_providers(holder.stt, holder.tts)


def timers(monkeypatch, **overrides) -> None:
    """Short timers; the client's playback time (which the silence clock waits for) is zero."""
    monkeypatch.setattr(vsess, "settings", replace(config.settings, **overrides))
    monkeypatch.setattr(vsess, "PLAYBACK_S_PER_CHAR", 0)


def sql(query, *args):
    with session_scope() as db:
        return db.scalar(query(*args))


def count_requests(code: str) -> int:
    with session_scope() as db:
        return db.scalar(select(func.count()).select_from(ServiceRequest)
                         .where(ServiceRequest.catalogue_code == code))


def span_rows(sid: str, kind: str) -> list[AgentSpan]:
    return [s for s in spans(sid) if s.span_type == kind]


# ---------------------------------------------------------------------------
# ready, greeting, one turn
# ---------------------------------------------------------------------------
def test_ready_frame_and_a_spoken_greeting_that_is_not_a_model_turn(client, voice_world, scripted_engine):
    with dial(client, url(voice_world)) as wire:
        ready = wire.next()
        assert ready["type"] == "ready" and ready["language"] == "en-IN"
        assert (ready["stt"], ready["tts"]) == ("browser", "browser")
        assert ready["greeting"] == say("GREETING", "en-IN")
        sid = ready["session_id"]
        wire.send(type="ping")
        assert wire.next()["type"] == "pong"
        wire.send(type="end")
        assert wire.until("closed")[1]["reason"] == "ENDED"
    assert scripted_engine.calls == []                          # the greeting is no model turn
    lines = turns(sid)
    assert [(t.speaker, t.text, t.route) for t in lines] == [
        ("AGENT", say("GREETING", "en-IN"), "voice:greeting")]
    row = session_row(sid)
    assert row.channel == "VOICE" and row.session_status == "COMPLETED" and row.ended_at is not None


@pytest.mark.parametrize("language", ["hi-IN", "hinglish"])
def test_the_greeting_is_in_the_callers_language(client, voice_world, scripted_engine, language):
    with dial(client, url(voice_world, language=language)) as wire:
        ready = wire.next()
    assert ready["language"] == language and ready["greeting"] == say("GREETING", language)


def test_an_utterance_runs_one_harness_turn_and_records_the_stt_span(client, voice_world, scripted_engine):
    scripted_engine.add(coord(intents=["OUTSTANDING_BALANCE"]))
    with dial(client, url(voice_world)) as wire:
        sid = wire.next()["session_id"]
        wire.say("how much do I owe?", confidence=0.8, language="en-IN")
        _, echo = wire.until("transcript")
        assert echo == {"type": "transcript", "speaker": "CUSTOMER", "text": "how much do I owe?"}
        _, reply = wire.until("reply")
    assert reply["text"] == say("ASK_VERIFY", "en-IN") and reply["state"] == "VERIFYING"
    assert reply["agent"] == "coordinator" and reply["language"] == "en-IN"
    assert reply["interrupted"] is False and reply["confirmation"] is None
    assert set(reply["timings_ms"]) == {"stt", "harness", "tts"}
    rows = turns(sid)
    assert [t.speaker for t in rows] == ["AGENT", "CUSTOMER", "AGENT"]
    assert rows[-1].turn_id == reply["turn_id"] and rows[-1].text == reply["text"]
    assert rows[1].text == "how much do I owe?" and rows[1].stt_confidence_bp == 8000
    stt = span_rows(sid, "STT")
    assert len(stt) == 1 and stt[0].turn_id == reply["turn_id"] and stt[0].parent_span_id
    meta = stt[0].span_metadata
    assert meta["provider"] == "browser" and meta["confidence"] == 0.8 and meta["characters"] == 18


def test_the_full_flow_to_a_confirmed_write_goes_through_the_harness(client, voice_world, scripted_engine):
    scripted_engine.add(coord(intents=["CARD_BLOCK"], verification=verify_details()),
                        block_card_script(voice_world))
    with dial(client, url(voice_world)) as wire:
        sid = wire.next()["session_id"]
        wire.say(f"block my card ending 4242, my date of birth is {DOB}")
        _, asked = wire.until("reply")
        assert asked["state"] == "CONFIRMING" and asked["confirmation"]["confirmation_id"]
        assert count_requests("CARD_BLOCK") == 0                # nothing changes before the yes
        scripted_engine.add(coord(confirmation="yes"))
        wire.say("yes please")
        _, done_reply = wire.until("reply")
    assert done_reply["state"] == "LISTENING" and "request number" in done_reply["text"]
    assert count_requests("CARD_BLOCK") == 1
    assert session_row(sid).session_status in ("ACTIVE", "COMPLETED")


# ---------------------------------------------------------------------------
# server speech
# ---------------------------------------------------------------------------
LOUD = b"\x00\x20" * 8000                                       # 0.5 s of loud PCM16 at 16 kHz


def test_audio_end_transcribes_with_the_stt_provider_and_stores_no_audio(client, voice_world,
                                                                          scripted_engine, speech):
    marker = bytes(range(200, 256)) * 40
    use(speech, stt=FakeStt("how much do I owe", language=None))
    scripted_engine.add(coord(intents=["OUTSTANDING_BALANCE"]))
    with dial(client, url(voice_world, stt="server")) as wire:
        ready = wire.next()
        assert ready["stt"] == "server"
        sid = ready["session_id"]
        for at in range(0, len(LOUD), 4096):
            wire.ws.send_bytes(LOUD[at:at + 4096])
        wire.ws.send_bytes(marker)
        wire.send(type="audio_end")
        _, heard = wire.until("transcript")
        assert heard["text"] == "how much do I owe"
        _, reply = wire.until("reply")
    assert speech.stt.calls == [(len(LOUD) + len(marker), "en-IN")]
    assert reply["timings_ms"]["stt"] >= 0 and reply["state"] == "VERIFYING"
    stt = span_rows(sid, "STT")[0]
    assert stt.model == "fake-model" and stt.turn_id == reply["turn_id"]
    assert stt.span_metadata["provider"] == "fake-stt" and stt.span_metadata["mode"] == "server"
    assert stt.span_metadata["confidence"] == 0.91
    assert stt.span_metadata["audio_seconds"] == round((len(LOUD) + len(marker)) / 32000, 2)
    assert turns(sid)[1].stt_confidence_bp == 9100
    # the audio is nowhere: not in the database file, not as a recording
    with open(config.settings.database_url.replace("sqlite:///", ""), "rb") as handle:
        assert marker not in handle.read()


def test_a_failing_stt_is_reported_and_the_call_goes_on(client, voice_world, scripted_engine, speech):
    use(speech, stt=FakeStt(error=ProviderFailed("transcription timed out after 8s")))
    with dial(client, url(voice_world, stt="server")) as wire:
        wire.next()
        wire.ws.send_bytes(LOUD)
        wire.send(type="audio_end")
        _, err = wire.until("error")
        assert err["code"] == "STT_FAILED"
        wire.send(type="ping")
        assert wire.next()["type"] == "pong"
    assert scripted_engine.calls == []


def test_server_stt_without_a_provider_falls_back_to_browser_with_a_warning(client, voice_world,
                                                                             scripted_engine, speech):
    provider.set_providers(None, None)
    with dial(client, url(voice_world, stt="server")) as wire:
        assert wire.next()["stt"] == "browser"
        assert wire.next()["code"] == "STT_UNAVAILABLE"
        wire.send(type="audio_end")
        assert wire.next()["code"] == "STT_UNAVAILABLE"


def test_a_click_is_not_an_utterance(client, voice_world, scripted_engine, speech):
    with dial(client, url(voice_world, stt="server")) as wire:
        wire.next()
        wire.ws.send_bytes(b"\x00\x20" * 100)
        wire.send(type="audio_end")
        wire.send(type="ping")
        assert wire.next()["type"] == "pong"
    assert speech.stt.calls == []


def test_tts_server_streams_reply_then_framed_pcm_chunks(client, voice_world, scripted_engine, speech):
    scripted_engine.add(coord(intents=["OUTSTANDING_BALANCE"]))
    with dial(client, url(voice_world, tts="server")) as wire:
        ready = wire.next()
        assert ready["tts"] == "server"
        sid = ready["session_id"]
        _, start = wire.until("audio_start")                    # the greeting is spoken too
        assert start == {"type": "audio_start", "sample_rate": 24000, "encoding": "pcm16"}
        greeting_audio = wire.until("audio_end")[0]
        assert all(f["type"] == "_bytes" for f in greeting_audio)
        wire.say("how much do I owe?")
        before, reply = wire.until("reply")
        assert [f["type"] for f in before] == ["transcript"]
        _, start = wire.until("audio_start")
        assert start["sample_rate"] == 24000
        frames, _ = wire.until("audio_end")
    chunks = [f["data"] for f in frames]
    assert chunks and all(len(c) <= 8192 and len(c) % 2 == 0 for c in chunks)
    assert sum(len(c) for c in chunks) == 30000
    assert reply["timings_ms"]["tts"] >= 0
    assert speech.tts.texts[-1] == (say("ASK_VERIFY", "en-IN"), "en-IN", "MALE")   # PD-17: male voice
    spans_tts = span_rows(sid, "TTS")
    reply_span = [s for s in spans_tts if s.turn_id == reply["turn_id"]][0]
    meta = reply_span.span_metadata
    assert meta["provider"] == "fake-tts" and meta["characters"] == len(reply["text"])
    assert meta["audio_seconds"] == round(30000 / 48000, 2) and reply_span.latency_ms is not None
    assert len(spans_tts) == 2                                   # the greeting's and the reply's


def test_tts_server_without_a_provider_warns_and_sends_no_audio(client, voice_world, scripted_engine, speech):
    provider.set_providers(speech.stt, None)
    scripted_engine.add(coord(intents=["OUTSTANDING_BALANCE"]))
    with dial(client, url(voice_world, tts="server")) as wire:
        wire.next()
        assert wire.next()["code"] == "TTS_UNAVAILABLE"         # the greeting
        wire.say("how much do I owe?")
        before, reply = wire.until("reply")
        warning = wire.next()
        assert warning["type"] == "warning" and warning["code"] == "TTS_UNAVAILABLE"
        wire.send(type="ping")
        assert wire.next()["type"] == "pong"                    # and no audio frame between


def test_a_tts_provider_that_fails_warns_and_the_reply_still_arrives(client, voice_world, scripted_engine,
                                                                      speech):
    class Broken(FakeTts):
        async def synthesize(self, text, language, voice_gender="MALE"):
            raise ProviderUnavailable("Google Cloud credentials: DefaultCredentialsError")
            yield b""

    use(speech, tts=Broken())
    scripted_engine.add(coord(intents=["OUTSTANDING_BALANCE"]))
    with dial(client, url(voice_world, tts="server")) as wire:
        wire.next()
        wire.until("warning")                                    # greeting
        wire.say("how much do I owe?")
        _, reply = wire.until("reply")
        assert reply["text"] == say("ASK_VERIFY", "en-IN")
        assert wire.until("warning")[1]["code"] == "TTS_UNAVAILABLE"


# ---------------------------------------------------------------------------
# timers
# ---------------------------------------------------------------------------
def slow_coordinator(seconds: float, **kwargs) -> Script:
    script = coord(**kwargs)
    return Script("coordinator", [("sleep", seconds), *script.steps], agent="coordinator")


def test_a_slow_turn_gets_one_filler_then_its_reply(client, voice_world, scripted_engine, monkeypatch):
    timers(monkeypatch, voice_turn_filler_s=0.2)
    scripted_engine.add(slow_coordinator(0.9, intents=["OUTSTANDING_BALANCE"]))
    with dial(client, url(voice_world)) as wire:
        wire.next()
        wire.say("how much do I owe?")
        before, reply = wire.until("reply")
    fillers = [f for f in before if f["type"] == "filler"]
    assert fillers == [{"type": "filler", "text": say("FILLER", "en-IN")}]
    assert [f["type"] for f in before] == ["transcript", "filler"]
    assert reply["timings_ms"]["harness"] >= 800


def test_a_fast_turn_gets_no_filler(client, voice_world, scripted_engine, monkeypatch):
    timers(monkeypatch, voice_turn_filler_s=5)
    scripted_engine.add(coord(intents=["OUTSTANDING_BALANCE"]))
    with dial(client, url(voice_world)) as wire:
        wire.next()
        wire.say("how much do I owe?")
        before, _ = wire.until("reply")
    assert [f["type"] for f in before] == ["transcript"]


def test_silence_prompts_then_closes_the_call(client, voice_world, scripted_engine, monkeypatch):
    timers(monkeypatch, voice_silence_prompt_s=0.4, voice_silence_end_s=1.2)
    with dial(client, url(voice_world)) as wire:
        sid = wire.next()["session_id"]
        started = time.monotonic()
        _, prompt = wire.until("silence")
        assert prompt["text"] == say("SILENCE_PROMPT", "en-IN")
        assert 0.3 < time.monotonic() - started < 1.0
        _, closed = wire.until("closed")
        assert closed["reason"] == "SILENCE" and 1.0 < time.monotonic() - started < 2.5
        assert wire.next() == {"type": "_close", "code": 1000}
    row = session_row(sid)
    assert row.session_status == "COMPLETED" and row.ended_at is not None and row.outcome == "NO_RESPONSE"
    assert [t.route for t in turns(sid)] == ["voice:greeting", "voice:silence"]
    assert scripted_engine.calls == []                           # hand-off is a placeholder: no escalation
    assert not row.escalated


def test_the_caller_speaking_resets_the_silence_clock(client, voice_world, scripted_engine, monkeypatch):
    timers(monkeypatch, voice_silence_prompt_s=0.6, voice_silence_end_s=3)
    scripted_engine.add(coord(intents=["OUTSTANDING_BALANCE"]))
    with dial(client, url(voice_world)) as wire:
        wire.next()
        time.sleep(0.4)
        wire.say("how much do I owe?")
        _, _ = wire.until("reply")
        started = time.monotonic()
        _, prompt = wire.until("silence")
        # counted from the reply (and the time it takes to play), not from the connect
        assert time.monotonic() - started > 0.5 and prompt["text"]


# ---------------------------------------------------------------------------
# interrupts
# ---------------------------------------------------------------------------
def test_an_interrupt_cancels_a_turn_that_has_not_written(client, voice_world, scripted_engine, monkeypatch):
    timers(monkeypatch, voice_turn_filler_s=0.2)
    scripted_engine.add(slow_coordinator(20, intents=["OUTSTANDING_BALANCE"]))
    with dial(client, url(voice_world)) as wire:
        sid = wire.next()["session_id"]
        wire.say("how much do I owe?")
        wire.until("filler")                                     # the turn is in the model call
        started = time.monotonic()
        wire.send(type="interrupt")
        _, ack = wire.until("interrupted")
        assert ack["cancelled"] is True and time.monotonic() - started < 3
        # the lease was given back: the next utterance runs at once
        scripted_engine.add(coord(intents=["OUTSTANDING_BALANCE"]))
        wire.say("how much do I owe, again?")
        _, reply = wire.until("reply")
    assert reply["state"] == "VERIFYING" and reply["interrupted"] is False
    assert [t.speaker for t in turns(sid)] == ["AGENT", "CUSTOMER", "CUSTOMER", "AGENT"]
    assert session_row(sid).turn_lease_owner is None
    assert [s.status for s in span_rows(sid, "STT")] == ["CANCELLED", "OK"]


def slow_write(monkeypatch, seconds: float = 0.8) -> threading.Event:
    """The block-card write takes a while; the event is set when it has started."""
    started = threading.Event()
    real = REGISTRY["log_service_request"]

    def slow(**kwargs):
        started.set()
        time.sleep(seconds)
        return real.wrapped(**kwargs)

    monkeypatch.setitem(REGISTRY, "log_service_request", dataclasses.replace(real, wrapped=slow))
    return started


def test_an_interrupt_never_cancels_a_running_write_and_the_reply_says_so(client, voice_world,
                                                                          scripted_engine, monkeypatch):
    scripted_engine.add(coord(intents=["CARD_BLOCK"], verification=verify_details()),
                        block_card_script(voice_world))
    with dial(client, url(voice_world)) as wire:
        sid = wire.next()["session_id"]
        wire.say("block my card ending 4242")
        _, asked = wire.until("reply")
        assert asked["state"] == "CONFIRMING"
        # arm the slow write only now: the read-back above also goes through this tool
        started = slow_write(monkeypatch)
        scripted_engine.add(coord(confirmation="yes"))
        wire.say("yes")
        assert started.wait(8)                                   # the write is running in its thread
        wire.send(type="interrupt")
        _, ack = wire.until("interrupted")
        assert ack == {"type": "interrupted", "cancelled": False, "reason": "WRITE_IN_PROGRESS"}
        _, reply = wire.until("reply")
    assert reply["interrupted"] is True and "request number" in reply["text"]   # still reported
    assert count_requests("CARD_BLOCK") == 1                     # done once, not lost, not repeated
    agent_turns = [t for t in turns(sid) if t.speaker == "AGENT"]
    assert agent_turns[-1].interrupted is True and agent_turns[-1].turn_id == reply["turn_id"]
    assert session_row(sid).turn_lease_owner is None


def test_hanging_up_during_a_write_lets_it_finish_and_still_reports_it(client, voice_world,
                                                                       scripted_engine, monkeypatch):
    scripted_engine.add(coord(intents=["CARD_BLOCK"], verification=verify_details()),
                        block_card_script(voice_world))
    with dial(client, url(voice_world)) as wire:
        sid = wire.next()["session_id"]
        wire.say("block my card ending 4242")
        wire.until("reply")
        started = slow_write(monkeypatch)
        scripted_engine.add(coord(confirmation="yes"))
        wire.say("yes")
        assert started.wait(8)
        wire.send(type="end")                                    # the caller hangs up mid-write
        _, reply = wire.until("reply")
        assert "request number" in reply["text"]
        assert wire.until("closed")[1]["reason"] == "ENDED"
    assert count_requests("CARD_BLOCK") == 1
    assert session_row(sid).ended_at is not None and session_row(sid).turn_lease_owner is None


def test_an_interrupt_while_the_agent_speaks_marks_the_agent_turn_interrupted(client, voice_world,
                                                                              scripted_engine, speech):
    use(speech, tts=FakeTts((96000, 96000)))                      # four seconds of speech
    scripted_engine.add(coord(intents=["OUTSTANDING_BALANCE"]))
    with dial(client, url(voice_world, tts="server")) as wire:
        sid = wire.next()["session_id"]
        wire.until("audio_end")                                  # the greeting
        wire.say("how much do I owe?")
        _, reply = wire.until("reply")
        wire.until("audio_end")
        wire.send(type="interrupt")                              # the client is still playing it
        _, ack = wire.until("interrupted")
        assert ack["cancelled"] is False and ack["reason"] == "SPEECH_STOPPED"
    agent = [t for t in turns(sid) if t.speaker == "AGENT"]
    assert [t.interrupted for t in agent] == [False, True]
    assert agent[-1].turn_id == reply["turn_id"]


# ---------------------------------------------------------------------------
# resume, language, privacy
# ---------------------------------------------------------------------------
def test_a_call_resumes_with_its_session_id(client, voice_world, scripted_engine):
    scripted_engine.add(coord(intents=[], verification=verify_details()))
    with dial(client, url(voice_world)) as wire:
        sid = wire.next()["session_id"]
        wire.say(f"hello, my date of birth is {DOB}")
        _, first = wire.until("reply")
        assert first["text"].startswith(say("VERIFIED", "en-IN"))
        wire.send(type="end")
        wire.until("closed")
    assert session_row(sid).ended_at is not None

    scripted_engine.add(coord(intents=["OUTSTANDING_BALANCE"]),
                        spec("query_specialist", done("DONE", "You owe nothing.")))
    with dial(client, url(voice_world, session_id=sid)) as wire:
        ready = wire.next()
        assert ready["session_id"] == sid and ready["greeting"] == say("HOW_CAN_I_HELP", "en-IN")
        assert session_row(sid).ended_at is None                 # live again
        wire.say("how much do I owe?")
        _, reply = wire.until("reply")
    assert reply["text"].endswith("You owe nothing.")             # still verified: no new questions
    assert reply["state"] != "VERIFYING"
    with session_scope() as db:
        assert db.scalar(select(func.count()).select_from(VoiceSession)
                         .where(VoiceSession.account_id == voice_world.acc)) == 1


def test_a_devanagari_utterance_is_answered_in_hindi(client, voice_world, scripted_engine):
    scripted_engine.add(coord(lang="hinglish", intents=["OUTSTANDING_BALANCE"]))
    with dial(client, url(voice_world)) as wire:
        sid = wire.next()["session_id"]
        wire.say("मेरा कुल बकाया कितना है")
        _, reply = wire.until("reply")
    assert reply["language"] == "hi-IN" and reply["text"] == say("ASK_VERIFY", "hi-IN")
    assert turns(sid)[1].language == "hi-IN"


def test_spoken_words_with_a_date_of_birth_are_not_stored_in_the_clear(client, voice_world, scripted_engine):
    scripted_engine.add(coord(intents=[], verification=verify_details()))
    with dial(client, url(voice_world)) as wire:
        sid = wire.next()["session_id"]
        wire.say(f"my date of birth is {DOB} and my mobile ends 9999")
        _, echo = wire.until("transcript")
        wire.until("reply")
        assert DOB in echo["text"]                               # the caller's own screen shows it
    stored = [t.text for t in turns(sid)]
    assert "[caller gave verification details]" in stored
    everything = json.dumps([stored, [s.span_metadata for s in spans(sid)]])
    assert DOB not in everything and "9999" not in everything


# ---------------------------------------------------------------------------
# refusals
# ---------------------------------------------------------------------------
def refused(client, path: str, **headers):
    """Connect and return (error frame, close code)."""
    with dial(client, path, headers=headers) as wire:
        err = wire.next()
        close = wire.next()
    assert err["type"] == "error" and close["type"] == "_close"
    return err["code"], close["code"]


def test_an_unknown_account_is_refused_with_4404(client, voice_world):
    assert refused(client, BASE + "?account_id=acc_nope&actor=ops.one") == ("ACCOUNT_NOT_FOUND", 4404)
    assert refused(client, BASE + "?actor=ops.one") == ("ACCOUNT_NOT_FOUND", 4404)


def test_an_unknown_or_foreign_session_is_refused_with_4404(client, voice_world):
    assert refused(client, url(voice_world, session_id="voice_session_nope")) == ("SESSION_NOT_FOUND", 4404)


def test_an_unsigned_caller_is_refused_with_4401(client, voice_world, monkeypatch):
    from cms.core import security

    monkeypatch.setattr(security, "settings", SimpleNamespace(actor_secret="s3cret"))
    assert refused(client, url(voice_world)) == ("UNAUTHENTICATED", 4401)
    assert refused(client, url(voice_world, sig="wrong")) == ("UNAUTHENTICATED", 4401)
    good = security._signature("s3cret", "ops.one")
    with dial(client, url(voice_world, sig=good)) as wire:
        assert wire.next()["type"] == "ready"
    headers = {"X-Actor": "crm.agent", "X-Actor-Signature": security._signature("s3cret", "crm.agent")}
    with dial(client, url(voice_world).replace("&actor=ops.one", ""), headers=headers) as wire:
        assert wire.next()["type"] == "ready"


def test_a_call_whose_turn_lease_is_taken_is_refused_with_4409(client, voice_world, scripted_engine):
    from datetime import datetime, timedelta, timezone

    import asyncio

    sid = asyncio.run(orch.open_session(voice_world.acc, None, channel="VOICE"))
    with session_scope() as db:
        row = db.get(VoiceSession, sid)
        row.turn_lease_owner = "lease_other_worker"
        row.turn_lease_until = datetime.now(timezone.utc) + timedelta(seconds=30)
    assert refused(client, url(voice_world, session_id=sid)) == ("TURN_IN_PROGRESS", 4409)


def test_a_lease_taken_mid_call_is_reported_not_fatal(client, voice_world, scripted_engine):
    from datetime import datetime, timedelta, timezone

    with dial(client, url(voice_world)) as wire:
        sid = wire.next()["session_id"]
        with session_scope() as db:
            row = db.get(VoiceSession, sid)
            row.turn_lease_owner = "lease_other_worker"
            row.turn_lease_until = datetime.now(timezone.utc) + timedelta(seconds=30)
        wire.say("how much do I owe?")
        _, err = wire.until("error")
        assert err["code"] == "TURN_IN_PROGRESS"
        wire.send(type="ping")
        assert wire.next()["type"] == "pong"
    assert scripted_engine.calls == []


def test_the_harness_ending_the_call_sends_the_reply_then_closed(client, voice_world, scripted_engine):
    scripted_engine.add(coord(intents=["CLOSING"], reply="Goodbye."))
    with dial(client, url(voice_world)) as wire:
        sid = wire.next()["session_id"]
        wire.say("that's all, bye")
        _, reply = wire.until("reply")
        assert reply["state"] == "COMPLETED"
        _, closed = wire.until("closed")
        assert closed["reason"] == "ENDED" and wire.next() == {"type": "_close", "code": 1000}
    assert session_row(sid).session_status == "COMPLETED"


def test_an_unknown_frame_is_an_error_not_a_crash(client, voice_world):
    with dial(client, url(voice_world)) as wire:
        wire.next()
        wire.send(type="dance")
        assert wire.next()["code"] == "UNKNOWN_FRAME"
        wire.ws.send_text("not json")
        assert wire.next()["code"] == "BAD_FRAME"


# ---------------------------------------------------------------------------
# providers (units)
# ---------------------------------------------------------------------------
def test_a_loud_frame_is_speech_and_a_quiet_one_is_not():
    assert vsess.has_speech(b"\x00\x20" * 400) is True
    assert vsess.has_speech(b"\x05\x00" * 400) is False
    assert vsess.has_speech(b"") is False


def test_the_wav_wrapper_has_a_valid_header():
    wav = wav_from_pcm16(b"\x01\x00" * 50, 16000)
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE" and len(wav) == 44 + 100


def test_gemini_stt_needs_a_key_and_a_google_provider_needs_its_packages():
    import asyncio

    with pytest.raises(ProviderUnavailable):
        asyncio.run(GeminiStt().transcribe(b"\x01\x00" * 100, "en-IN"))
    stt = google_cloud.GoogleCloudStt()
    with pytest.raises(ProviderUnavailable):
        asyncio.run(stt.transcribe(b"\x01\x00" * 100, "en-IN"))

    async def drain():
        return [c async for c in google_cloud.GoogleCloudTts().synthesize("hello", "en-IN")]

    with pytest.raises(ProviderUnavailable):
        asyncio.run(drain())


def test_provider_choice_follows_the_settings(monkeypatch):
    assert provider.stt_provider() is None and provider.tts_provider() is None     # no key, tts none
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(config, "settings", replace(config.settings))
    assert provider.stt_provider().name == "gemini"
    monkeypatch.setattr(config, "settings", replace(config.settings, voice_stt_provider="none",
                                                    voice_tts_provider="google"))
    assert provider.stt_provider() is None and provider.tts_provider().name == "google"


def test_hindi_ssml_reads_numbers_and_english_words_in_english():
    ssml = google_cloud.ssml_for("आपका बकाया 5,000 रुपये है, card 4242", "hi-IN")
    assert '<lang xml:lang="en-IN">5,000</lang>' in ssml and '<lang xml:lang="en-IN">4242</lang>' in ssml
    assert google_cloud.ssml_for("You owe 5,000 <rupees> & more", "en-IN") == (
        "<speak>You owe 5,000 &lt;rupees&gt; &amp; more</speak>")
    assert google_cloud._strip_wav(b"RIFF\0\0\0\0WAVEfmt " + b"\0" * 16 + b"data\x04\0\0\0abcd") == b"abcd"


def test_the_new_locale_phrases_exist_in_every_pack():
    for mode in locale.ids():
        for key in ("GREETING", "FILLER", "SILENCE_PROMPT"):
            assert say(key, mode) and locale.lookup("phrases", key, mode)
    assert locale.all_problems() == {}
