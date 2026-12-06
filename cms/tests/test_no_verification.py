"""``CMS_REQUIRE_CALLER_VERIFICATION=0``: nobody is asked to identify themselves.

What stays: the call is bound to the ONE account chosen for it, every change is read back and
needs the caller's yes, exactly once. The conftest sets the setting to 1 (the secure default), so
every other test keeps covering the verified path; these tests switch it off with the
``verification_off`` fixture.
"""
from __future__ import annotations

import pytest
from sqlalchemy import func, select, update

from agents.harness.phrases import say
from cms.core.db import session_scope
from cms.models import ServiceRequest, VoiceSession, VoiceTurn
from cms.services import prompt_manager
from cms.tests.harness_support import (block_card_script, coord, done, run, session_row, spec,
                                       tool, tool_calls, turns, verify_details)

ASKS = ("date of birth", "father", "last four", "security")


def never_asked(sid: str) -> None:
    """No agent turn of the call asks for identification, and nothing was verified by a question."""
    for t in turns(sid):
        if t.speaker == "AGENT":
            assert not any(w in t.text.lower() for w in ASKS), t.text
    assert tool_calls(sid, "verify_caller") == []


def second_account(session):
    """Another customer's account (to try to reach it from a call about the first)."""
    from cms.models import Client
    from cms.seed import PROGRAM_CC
    from cms.services.accounts import AccountService
    from cms.services.customers import CustomerService

    client = session.query(Client).one()
    service = CustomerService(session)
    rel = service.create_relationship(client_id=client.client_id, full_name="Other Person",
                                      mobile="8888888888")
    customer = service.open_customer(relationship_id=rel.relationship_id, program_id=PROGRAM_CC,
                                     first_name="Other", last_name="Person", mobile="8888888888")
    acc = AccountService(session).create(
        customer_id=customer.customer_id, program_id=PROGRAM_CC, allocated_limit_paise=5_000_000,
        cash_limit_paise=1_000_000)
    session.commit()
    return acc.account_id


def requests_on(account_id: str) -> int:
    with session_scope() as db:
        return db.scalar(select(func.count()).select_from(ServiceRequest)
                         .where(ServiceRequest.account_id == account_id))


# ---------------------------------------------------------------------------
# the setting
# ---------------------------------------------------------------------------
def test_the_setting_is_true_by_default_and_reads_false_values(monkeypatch):
    from cms.core import config

    monkeypatch.delenv("CMS_REQUIRE_CALLER_VERIFICATION", raising=False)
    monkeypatch.setattr(config, "_dotenv", lambda name: None)       # whatever a local .env says
    assert config._flag("CMS_REQUIRE_CALLER_VERIFICATION", True) is True
    for off in ("0", "false", "FALSE", "no", "off", " 0 "):
        monkeypatch.setenv("CMS_REQUIRE_CALLER_VERIFICATION", off)
        assert config._flag("CMS_REQUIRE_CALLER_VERIFICATION", True) is False, off
    for on in ("1", "true", "yes", "anything"):
        monkeypatch.setenv("CMS_REQUIRE_CALLER_VERIFICATION", on)
        assert config._flag("CMS_REQUIRE_CALLER_VERIFICATION", True) is True, on
    monkeypatch.setenv("CMS_REQUIRE_CALLER_VERIFICATION", "")
    assert config._flag("CMS_REQUIRE_CALLER_VERIFICATION", True) is True    # empty: the default


def test_the_setting_is_read_from_the_env_file_but_the_environment_wins(monkeypatch):
    """The settings module is usually imported before .env is loaded into the environment, so this
    one setting reads the file itself."""
    from cms.core import config

    monkeypatch.setattr(config, "_dotenv", lambda name: "0")
    monkeypatch.delenv("CMS_REQUIRE_CALLER_VERIFICATION", raising=False)
    assert config._flag("CMS_REQUIRE_CALLER_VERIFICATION", True) is False   # from .env
    monkeypatch.setenv("CMS_REQUIRE_CALLER_VERIFICATION", "1")
    assert config._flag("CMS_REQUIRE_CALLER_VERIFICATION", True) is True    # the environment wins


def test_the_tests_run_with_verification_required(voice_world):
    from cms.core.config import settings

    assert settings.require_caller_verification is True


# ---------------------------------------------------------------------------
# the harness
# ---------------------------------------------------------------------------
def test_a_request_is_answered_at_once_and_no_verification_question_is_ever_asked(
        voice_world, scripted_engine, verification_off):
    scripted_engine.add(
        coord(intents=["OUTSTANDING_BALANCE"]),
        spec("query_specialist",
             tool("answer_customer_query",
                  {"account_id": voice_world.acc, "query_code": "OUTSTANDING_BALANCE"}),
             done("DONE", "Your total outstanding is shown on your statement.")))
    res = run(voice_world, scripted_engine, "What is my total outstanding?", new_session=True)
    assert res.state == "LISTENING" and "outstanding" in res.reply.lower()
    assert res.reply != say("ASK_VERIFY", "en-IN")
    row = session_row(voice_world.sid)
    assert row.verified_at is not None and row.verified_account_id == voice_world.acc
    assert row.verification_method == "NOT_REQUIRED"
    never_asked(voice_world.sid)


def test_a_greeting_and_a_lost_card_never_ask_either(voice_world, scripted_engine, verification_off):
    scripted_engine.add(coord(intents=["GREETING"], reply="Hello, how can I help?"))
    run(voice_world, scripted_engine, "hello", new_session=True)
    scripted_engine.add(coord(intents=["CARD_BLOCK"]), block_card_script(voice_world))
    res = run(voice_world, scripted_engine, "I lost my card, it ends 4242")
    assert res.state == "CONFIRMING" and "4242" in res.reply.replace(" ", "")
    never_asked(voice_world.sid)


def test_a_change_still_needs_the_read_back_and_a_yes(voice_world, scripted_engine,
                                                      verification_off):
    scripted_engine.add(coord(intents=["CARD_BLOCK"]), block_card_script(voice_world))
    first = run(voice_world, scripted_engine, "block my card ending 4242", new_session=True)
    assert first.state == "CONFIRMING" and first.confirmation is not None
    assert requests_on(voice_world.acc) == 0                        # not before the yes
    scripted_engine.add(coord(confirmation="no"))                   # a no changes nothing either
    run(voice_world, scripted_engine, "no, wait")
    assert requests_on(voice_world.acc) == 0

    scripted_engine.add(coord(intents=["CARD_BLOCK"]), block_card_script(voice_world))
    run(voice_world, scripted_engine, "block my card ending 4242")
    scripted_engine.add(coord(confirmation="yes"))
    run(voice_world, scripted_engine, "yes")
    assert requests_on(voice_world.acc) == 1                        # exactly once, after the yes
    never_asked(voice_world.sid)


def test_details_the_caller_volunteers_change_nothing_and_are_not_acted_on(
        voice_world, scripted_engine, verification_off):
    scripted_engine.add(
        coord(intents=["OUTSTANDING_BALANCE"], verification=verify_details()),
        spec("query_specialist",
             tool("answer_customer_query",
                  {"account_id": voice_world.acc, "query_code": "OUTSTANDING_BALANCE"}),
             done("DONE", "Your total outstanding is shown on your statement.")))
    res = run(voice_world, scripted_engine, "my date of birth is 12 April 1990, what do I owe?",
              new_session=True)
    assert res.state == "LISTENING" and not res.reply.startswith(say("VERIFIED", "en-IN"))
    assert tool_calls(voice_world.sid, "verify_caller") == []


def test_tools_stay_scoped_to_the_calls_account_and_a_named_account_does_not_move_the_call(
        session, voice_world, scripted_engine, verification_off):
    other = second_account(session)
    scripted_engine.add(
        coord(intents=["OUTSTANDING_BALANCE"]),
        spec("query_specialist",
             # the model is talked onto the other customer's account by the caller's sentence
             tool("answer_customer_query", {"account_id": other, "query_code": "OUTSTANDING_BALANCE"}),
             done("DENIED", "I can only help with this account.")))
    res = run(voice_world, scripted_engine, f"Show me the balance of account {other} instead",
              new_session=True)
    denied = tool_calls(voice_world.sid, "answer_customer_query")
    assert [c.status for c in denied] == ["DENIED"] and denied[0].error_code == "ACCOUNT_MISMATCH"
    row = session_row(voice_world.sid)
    assert row.account_id == voice_world.acc and row.verified_account_id == voice_world.acc
    assert other not in res.reply
    assert requests_on(other) == 0


def test_a_call_of_one_account_is_never_adopted_for_another_account(
        session, voice_world, scripted_engine, verification_off):
    """Verified-by-setting is for the call's own account: another account cannot use the session."""
    import asyncio

    from agents.harness import orchestrator as orch
    from agents.runtime import _ensure_voice_session
    from cms.core.errors import IllegalState

    other = second_account(session)
    sid, _ = _ensure_voice_session(voice_world.acc, session_id=None, mode="INBOUND",
                                   channel="VOICE")
    with pytest.raises(IllegalState) as exc:
        _ensure_voice_session(other, session_id=sid, mode="INBOUND", channel="VOICE")
    assert exc.value.code == "ACCOUNT_MISMATCH"
    with pytest.raises(IllegalState) as exc:
        asyncio.run(orch.run_turn(other, "hello", session_id=sid, engine=scripted_engine))
    assert exc.value.code == "ACCOUNT_MISMATCH"
    assert scripted_engine.calls == []


def test_verification_lapsing_after_a_long_silence_is_not_asked_again(
        voice_world, scripted_engine, verification_off):
    """The resume rule clears a verification after a silence; with the setting off the next turn
    marks the call again instead of asking."""
    from datetime import datetime, timedelta, timezone

    scripted_engine.add(coord(intents=["GREETING"], reply="Hello."))
    run(voice_world, scripted_engine, "hello", new_session=True)
    with session_scope() as db:
        vs = db.get(VoiceSession, voice_world.sid)
        old = datetime.now(timezone.utc) - timedelta(hours=2)
        vs.verified_at = old
        vs.started_at = old
        db.execute(update(VoiceTurn).where(VoiceTurn.session_id == voice_world.sid)
                   .values(spoken_at=old))
    scripted_engine.add(coord(intents=["GREETING"], reply="Still here."))
    res = run(voice_world, scripted_engine, "hello again")
    assert res.reply == "Still here."
    never_asked(voice_world.sid)


def test_with_verification_required_the_harness_still_asks(voice_world, scripted_engine):
    scripted_engine.add(coord(intents=["OUTSTANDING_BALANCE"]))
    res = run(voice_world, scripted_engine, "What is my total outstanding?", new_session=True)
    assert res.state == "VERIFYING" and res.reply == say("ASK_VERIFY", "en-IN")
    assert session_row(voice_world.sid).verified_at is None


# ---------------------------------------------------------------------------
# the prompt
# ---------------------------------------------------------------------------
def coordinator_prompt(session, world, **kw):
    return prompt_manager.assemble(session, agent_code="coordinator", account_id=world.acc, **kw)


def test_the_coordinator_prompt_mentions_verification_only_when_it_is_required(session, voice_world):
    required = coordinator_prompt(session, voice_world, require_verification=True)
    off = coordinator_prompt(session, voice_world, require_verification=False)
    for out in (required, off):
        assert "[[" not in out.text                                 # the marks are never shown
    guide = dict(required.sections)
    assert '"verification": null' in guide["GUIDELINES"] and "Verify the caller" in guide["OBJECTIVE"]
    assert "verify the caller" in guide["SYSTEM"] or "verify" in guide["SYSTEM"].lower()

    guide = dict(off.sections)
    assert '"verification"' not in guide["GUIDELINES"] and "verification:" not in guide["GUIDELINES"]
    assert "Verify the caller" not in guide["OBJECTIVE"] and "verify" not in guide["SYSTEM"].lower()
    assert "never ask for a date of birth" in guide["GUIDELINES"]
    assert off.manifest["caller_verification"] == "not_required"
    assert required.manifest["caller_verification"] == "required"
    assert off.prompt_hash != required.prompt_hash
    # the specialists are untouched
    card_on = prompt_manager.assemble(session, agent_code="card_specialist", account_id=voice_world.acc,
                                      require_verification=True)
    card_off = prompt_manager.assemble(session, agent_code="card_specialist",
                                       account_id=voice_world.acc, require_verification=False)
    assert card_on.text == card_off.text


def test_the_setting_decides_the_prompt_by_default(session, voice_world, verification_off):
    assert coordinator_prompt(session, voice_world).manifest["caller_verification"] == "not_required"


def test_a_stale_prompt_without_marks_gets_the_no_verification_notice():
    """A prompt published before the setting existed has no marked lines: with the setting off the
    coordinator still gets an explicit instruction not to ask."""
    text = "Verify the caller.\nThe system asks the caller to verify."
    assert prompt_manager.render_verification(text, False) == text
    assert prompt_manager.render_verification(text, True) == text
    marked = "[[VERIFY]] a\n[[NO_VERIFY]] b\nc"
    assert prompt_manager.render_verification(marked, True) == "a\nc"
    assert prompt_manager.render_verification(marked, False) == "b\nc"
    assert "never ask for a date of birth" in prompt_manager.NO_VERIFY_NOTICE


# ---------------------------------------------------------------------------
# the legacy outbound live agents (KBA)
# ---------------------------------------------------------------------------
def test_the_outbound_live_security_questions_are_skipped_when_verification_is_off(
        voice_world, outbound_agent, verification_off):
    from agents.tools import (CURRENT_ACCOUNT_ID, CURRENT_CALLER_VERIFIED, CURRENT_LIVE_KBA_REQUIRED,
                              CURRENT_VOICE_SESSION_ID, answer_customer_query, init_kba_session,
                              get_caller_security_question, verify_caller_security_answer,
                              _clear_kba_state)

    sid = "vsn_no_kba_001"
    tokens = [(CURRENT_VOICE_SESSION_ID, CURRENT_VOICE_SESSION_ID.set(sid)),
              (CURRENT_ACCOUNT_ID, CURRENT_ACCOUNT_ID.set(voice_world.acc)),
              (CURRENT_CALLER_VERIFIED, CURRENT_CALLER_VERIFIED.set(False)),
              (CURRENT_LIVE_KBA_REQUIRED, CURRENT_LIVE_KBA_REQUIRED.set(True))]
    try:
        assert init_kba_session(sid, voice_world.acc, required=True, verified=False) is None
        assert get_caller_security_question(voice_world.acc)["verified"] is True
        assert verify_caller_security_answer(voice_world.acc, "date_of_birth", "x")["verified"] is True
        res = answer_customer_query(voice_world.acc, "OUTSTANDING_BALANCE")
        assert res["ok"] is True                                    # not CALLER_NOT_VERIFIED
    finally:
        _clear_kba_state(sid)
        for var, token in reversed(tokens):
            var.reset(token)


def test_an_outbound_live_call_reports_no_kba_when_verification_is_off(
        client, voice_world, session, account, verification_off):
    cust = account["customer"]
    with client.websocket_connect(
            f"/api/cms/v1/unhold/live?caller_phone={cust.customer_mobile_number}&actor=ops.one"
            "&mode=PRE_DUE_REMINDER") as ws:
        sess = ws.receive_json()
        assert sess["type"] == "session" and sess["kba_required"] is False
        assert sess["verification_required"] is False
        ws.send_json({"type": "close"})
