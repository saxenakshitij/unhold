"""Inbound voice on Gemini Live: the relay (``agents.voice.live_relay``).

No network: the harness runs with the scripted engine (real runner, real tools, real checkpoint),
and the Live stream is a fake ``Runner.run_live`` that plays what the Live model would do (call
``harness_turn`` with the caller's words, then speak the reply). Real audio and the real Live
model are not exercised here.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from agents.config import ADK_LIVE_MODEL, VOICE_PERSONAS
from agents.harness import lease
from agents.harness.phrases import say
from agents.runtime import _ensure_voice_session
from agents.voice import live_relay
from cms.core.db import session_scope
from cms.models import ServiceRequest, VoiceSession, VoiceTurn
from cms.tests.harness_support import (DOB, MOBILE_LAST4, block_card_script, coord, done, spec,
                                       tool, turns, verify_details)

LIVE = "/api/cms/v1/unhold/live"


def new_call(world) -> str:
    """The voice session the runtime opens for an inbound live call."""
    vs_id, agent_code = _ensure_voice_session(world.acc, session_id=None, mode="INBOUND",
                                              channel="VOICE")
    assert agent_code == "coordinator"
    return vs_id


def relay(world, vs_id, **kw):
    return live_relay.make_harness_turn_tool(world.acc, vs_id, **kw)


def ask(fn, words):
    return asyncio.run(fn(words))


def service_requests(account_id) -> int:
    with session_scope() as db:
        return db.scalar(select(func.count()).select_from(ServiceRequest)
                         .where(ServiceRequest.account_id == account_id))


# ---------------------------------------------------------------------------
# the tool
# ---------------------------------------------------------------------------
def test_the_tool_passes_the_callers_exact_words_to_the_harness_and_returns_its_reply(
        voice_world, scripted_engine):
    """The call's session is the harness's own (coordinator, INBOUND); the words arrive unchanged,
    in the caller's script; the reply is the harness's fixed phrase, not the Live model's."""
    vs_id = new_call(voice_world)
    words = "मेरा बकाया कितना है?"
    scripted_engine.add(coord(lang="hi-IN", intents=["OUTSTANDING_BALANCE"]))
    out = ask(relay(voice_world, vs_id), words)

    assert out["reply"] == say("ASK_VERIFY", "hi-IN")            # verification is on: the harness asks
    assert out["state"] == "VERIFYING" and out["language"] == "hi-IN"
    assert out["confirmation_pending"] is False and "error" not in out
    stored = turns(vs_id)
    assert [(t.speaker, t.text) for t in stored][:1] == [("CUSTOMER", words)]
    assert stored[-1].speaker == "AGENT" and stored[-1].text == out["reply"]
    with session_scope() as db:
        row = db.get(VoiceSession, vs_id)
        assert row.direction == "INBOUND" and row.channel == "VOICE"
        assert row.account_id == voice_world.acc


def test_a_balance_question_is_answered_through_the_harness_once_verified(
        voice_world, scripted_engine):
    vs_id = new_call(voice_world)
    fn = relay(voice_world, vs_id)
    scripted_engine.add(coord(intents=["OUTSTANDING_BALANCE"]))
    assert ask(fn, "What is my total outstanding?")["state"] == "VERIFYING"
    scripted_engine.add(
        coord(verification=verify_details()),
        spec("query_specialist",
             tool("answer_customer_query",
                  {"account_id": voice_world.acc, "query_code": "OUTSTANDING_BALANCE"}),
             done("DONE", "Your total outstanding is shown on your statement.")))
    out = ask(fn, f"{DOB} {MOBILE_LAST4}")
    assert "outstanding" in out["reply"].lower() and "error" not in out
    assert out["state"] == "LISTENING"


def test_a_change_still_needs_the_harness_read_back_and_the_callers_yes(
        voice_world, scripted_engine, verification_off):
    """Two relay calls: the first ends in the read-back (nothing changed), only the second, the
    caller's yes, makes the change, exactly once."""
    vs_id = new_call(voice_world)
    fn = relay(voice_world, vs_id)
    scripted_engine.add(coord(intents=["CARD_BLOCK"]), block_card_script(voice_world))
    first = ask(fn, "mera card block kar do, 4242")
    assert first["confirmation_pending"] is True and first["state"] == "CONFIRMING"
    assert "4242" in first["reply"].replace(" ", "")
    assert service_requests(voice_world.acc) == 0                 # a read-back changes nothing

    scripted_engine.add(coord(confirmation="yes"))
    second = ask(fn, "haan")
    assert service_requests(voice_world.acc) == 1
    assert second["confirmation_pending"] is False
    assert [t.text for t in turns(vs_id) if t.speaker == "CUSTOMER"] == [
        "mera card block kar do, 4242", "haan"]                   # each utterance once, as spoken


def test_a_second_call_while_a_turn_is_running_gets_still_working_and_starts_no_turn(
        voice_world, scripted_engine):
    vs_id = new_call(voice_world)
    token, _ = lease.acquire(vs_id, 60)                           # another turn holds the call
    out = ask(relay(voice_world, vs_id), "what is my balance?")
    assert out["reply"] == live_relay.STILL_WORKING
    assert out["busy"] is True and out["error"] == "TURN_IN_PROGRESS"
    assert scripted_engine.calls == [] and turns(vs_id) == []     # no turn, nothing stored
    lease.release(vs_id, token)
    scripted_engine.add(coord(intents=["GREETING"], reply="Hello."))
    assert ask(relay(voice_world, vs_id), "hello")["reply"] == "Hello."


@pytest.mark.parametrize("failure,error", [
    ("model", "MODEL_UNAVAILABLE"), ("api", "NOT_FOUND"), ("crash", "INTERNAL_ERROR")])
def test_a_harness_failure_is_a_polite_apology_never_an_exception(
        voice_world, scripted_engine, monkeypatch, failure, error):
    from agents.harness import orchestrator as orch
    from agents.harness.llm import ModelFailed
    from cms.core.errors import NotFound

    async def broken(*a, **kw):
        raise {"model": ModelFailed("no key"), "api": NotFound("nope"),
               "crash": RuntimeError("boom")}[failure]

    monkeypatch.setattr(orch, "run_turn", broken)
    out = ask(relay(voice_world, new_call(voice_world)), "hello")
    assert out["reply"] == live_relay.APOLOGY and out["error"] == error
    assert out["confirmation_pending"] is False


def test_an_empty_utterance_is_not_sent_to_the_harness(voice_world, scripted_engine):
    out = ask(relay(voice_world, new_call(voice_world)), "   ")
    assert out["error"] == "EMPTY_MESSAGE" and out["reply"] == live_relay.NO_WORDS
    assert scripted_engine.calls == []


def test_the_model_cannot_choose_the_account_or_the_session(voice_world):
    import inspect

    fn = relay(voice_world, new_call(voice_world))
    assert list(inspect.signature(fn).parameters) == ["message"]


# ---------------------------------------------------------------------------
# the agent
# ---------------------------------------------------------------------------
def test_the_relay_agent_has_the_live_model_and_exactly_one_tool(voice_world):
    persona = VOICE_PERSONAS[0]
    agent = live_relay.build_relay_agent(voice_world.acc, new_call(voice_world), persona=persona)
    assert agent.model == ADK_LIVE_MODEL
    assert [t.__name__ for t in agent.tools] == ["harness_turn"]
    text = agent.instruction(None)
    for needle in ("harness_turn", "exactly as they said them", "EVERY number", "never add",
                   "at most ONE short filler", "Never mention the tool", persona.name):
        assert needle.lower() in text.lower(), needle
    # no security question is scripted on this path
    assert "security question" not in text.lower().replace("any security detail", "")
    assert "{" not in text.replace("{{", "")                      # no stray state placeholders


# ---------------------------------------------------------------------------
# the runtime
# ---------------------------------------------------------------------------
class FakeRunner:
    """A stand-in for ``Runner.run_live``: plays what the Live model does for a scripted call."""
    agent = None
    kickoffs: list[str] = []
    run_config = None
    caller_says = ["What is my total outstanding?"]
    play_after_tool = True

    def __init__(self, *, agent, app_name, session_service):
        FakeRunner.agent = agent

    async def run_live(self, *, user_id, session_id, live_request_queue, run_config):
        from google.genai import types

        FakeRunner.run_config = run_config
        first = await live_request_queue.get()
        FakeRunner.kickoffs.append(first.content.parts[0].text)
        for words in FakeRunner.caller_says:
            yield SimpleNamespace(content=None, input_transcription=SimpleNamespace(
                text=words, finished=True))
            result = await FakeRunner.agent.tools[0](words)
            yield SimpleNamespace(content=types.Content(role="user", parts=[types.Part(
                function_response=types.FunctionResponse(name="harness_turn", response=result))]))
            yield SimpleNamespace(content=None, output_transcription=SimpleNamespace(
                text=result["reply"], finished=True))
            if FakeRunner.play_after_tool:
                yield SimpleNamespace(content=types.Content(role="model", parts=[types.Part(
                    inline_data=types.Blob(data=b"\x00\x00" * 40,
                                           mime_type="audio/pcm;rate=24000"))]))
            yield SimpleNamespace(content=None, turn_complete=True)
        while True:                                               # the call stays open until closed
            req = await live_request_queue.get()
            if req.close:
                return


@pytest.fixture()
def fake_live(monkeypatch, scripted_engine):
    from agents import runtime

    FakeRunner.kickoffs = []
    FakeRunner.agent = None
    FakeRunner.caller_says = ["What is my total outstanding?"]
    FakeRunner.play_after_tool = True
    monkeypatch.setattr(runtime, "has_gemini_api_key", lambda: True)
    monkeypatch.setattr(runtime, "Runner", FakeRunner)
    return FakeRunner


def drain(ws, until: str) -> list[dict]:
    seen = []
    while True:
        msg = ws.receive_json()
        seen.append(msg)
        if msg["type"] == until or msg["type"] in ("error", "agent_hangup"):
            return seen


@pytest.mark.parametrize("mode", ["INBOUND", "HARNESS_LIVE", "inbound"])
def test_an_inbound_live_call_starts_with_the_relay_agent_on_the_harness_session(
        client, voice_world, fake_live, scripted_engine, mode):
    scripted_engine.add(coord(intents=["OUTSTANDING_BALANCE"]))
    with client.websocket_connect(f"{LIVE}/{voice_world.acc}?mode={mode}&actor=ops.one") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "session" and hello["engine"] == "gemini_live"
        assert hello["model"] == ADK_LIVE_MODEL and hello["mode"] == "INBOUND"
        assert hello["kba_required"] is False
        sid = hello["session_id"]
        seen = drain(ws, "turn_complete")
        ws.send_json({"type": "close"})

    # the Live agent: the live model, the one tool, bound to this call
    assert fake_live.agent.model == ADK_LIVE_MODEL
    assert [t.__name__ for t in fake_live.agent.tools] == ["harness_turn"]
    assert "greet" in fake_live.kickoffs[0].lower() and "security" not in fake_live.kickoffs[0].lower()
    cfg = fake_live.run_config
    assert list(cfg.response_modalities) == ["AUDIO"]
    assert cfg.input_audio_transcription is not None and cfg.output_audio_transcription is not None

    # the console sees the tool result; the harness asked the caller to verify (the setting is on)
    tool_evt = next(m for m in seen if m["type"] == "tool")
    assert tool_evt["name"] == "harness_turn" and tool_evt["result"]["state"] == "VERIFYING"
    assert any(m["type"] == "audio" for m in seen)

    # one consistent record: the harness's turns, each exchange once, with agent attribution
    with session_scope() as db:
        row = db.get(VoiceSession, sid)
        assert row.direction == "INBOUND" and row.channel == "VOICE"
        rows = list(db.scalars(select(VoiceTurn).where(VoiceTurn.session_id == sid)
                               .order_by(VoiceTurn.sequence_no)))
    assert [t.speaker for t in rows] == ["CUSTOMER", "AGENT"]
    assert rows[1].agent_code == "coordinator" and rows[1].text == tool_evt["result"]["reply"]
    assert rows[0].text == "What is my total outstanding?"


def test_with_verification_off_an_inbound_live_call_answers_without_asking(
        client, voice_world, fake_live, scripted_engine, verification_off):
    scripted_engine.add(
        coord(intents=["OUTSTANDING_BALANCE"]),
        spec("query_specialist",
             tool("answer_customer_query",
                  {"account_id": voice_world.acc, "query_code": "OUTSTANDING_BALANCE"}),
             done("DONE", "Your total outstanding is shown on your statement.")))
    with client.websocket_connect(f"{LIVE}/{voice_world.acc}?mode=INBOUND&actor=ops.one") as ws:
        hello = ws.receive_json()
        assert hello["verification_required"] is False
        seen = drain(ws, "turn_complete")
        ws.send_json({"type": "close"})
    result = next(m for m in seen if m["type"] == "tool")["result"]
    assert "date of birth" not in result["reply"].lower() and "outstanding" in result["reply"].lower()
    assert result["state"] == "LISTENING"


def test_the_call_hangs_up_after_the_reply_when_the_harness_ends_it(
        client, voice_world, fake_live, scripted_engine, verification_off):
    fake_live.caller_says = ["that is all, thank you"]
    scripted_engine.add(coord(intents=["CLOSING"], reply="Thank you for calling. Goodbye."))
    with client.websocket_connect(f"{LIVE}/{voice_world.acc}?mode=INBOUND&actor=ops.one") as ws:
        ws.receive_json()
        seen = drain(ws, "agent_hangup")
    assert seen[-1] == {"type": "agent_hangup", "reason": "COMPLETED"}
    tool_evt = next(m for m in seen if m["type"] == "tool")
    assert tool_evt["result"]["state"] == "COMPLETED"


def test_an_unknown_live_mode_is_still_refused_with_4409(client, voice_world):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(f"{LIVE}/{voice_world.acc}?mode=NO_SUCH_AGENT&actor=ops.one"):
            pass
    assert exc.value.code == 4409


def test_without_a_gemini_key_typed_text_still_runs_the_real_harness_turn(
        client, voice_world, scripted_engine):
    scripted_engine.add(coord(intents=["OUTSTANDING_BALANCE"]))
    with client.websocket_connect(f"{LIVE}/{voice_world.acc}?mode=INBOUND&actor=ops.one") as ws:
        hello = ws.receive_json()
        assert hello["engine"] == "local_fallback" and hello["kba_required"] is False
        ws.send_json({"type": "text", "text": "What is my total outstanding?"})
        reply = ws.receive_json()
        assert reply["type"] == "text" and reply["text"] == say("ASK_VERIFY", "en-IN")
        tool_evt = ws.receive_json()
        assert tool_evt["type"] == "tool" and tool_evt["name"] == "harness_turn"
        ws.send_json({"type": "close"})
