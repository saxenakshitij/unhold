"""The one-time code that proves an e-mail change, as the harness servicing specialist uses it:
tools gated like every account tool, the code never stored in the clear, a dry run that does not
spend the code, and the request that does."""
from __future__ import annotations

import pytest
from sqlalchemy import select

import agents.tools as t
from agents.tool_contracts import BY_NAME
from agents.tools import registry
from agents.tools.context import HARNESS, ToolContext, use_context
from cms.core.db import session_scope
from cms.core.errors import ApiError
from cms.core.pii import mask_json, mask_text
from cms.models import VoiceAction, VoiceTurn
from cms.models_agent import AgentToolCall
from cms.services.otp import OtpService
from cms.services.service_requests import ServiceRequestService

from cms.tests.test_tool_layer import as_agent, call, new_turn, traces, verify  # noqa: F401

CODE = "483920"
NEW_EMAIL = "new.me@example.com"


@pytest.fixture(autouse=True)
def fixed_code(monkeypatch):
    monkeypatch.setenv("CMS_OTP_FIXED_CODE", CODE)


def send(call, email=NEW_EMAIL):
    with as_agent("servicing_specialist", call):
        return t.send_email_change_otp(call.acc, email)


# -- contracts and allow-list ---------------------------------------------------------
def test_the_servicing_specialist_may_use_both_tools_and_nobody_else_may():
    from cms.domain.agent_sheets import load_sheets

    sheets = {s.agent_id: s for s in load_sheets()}
    for name in ("send_email_change_otp", "verify_email_change_otp"):
        assert BY_NAME[name].requires_verification is True
        assert BY_NAME[name].requires_confirmation is False
        assert BY_NAME[name].version >= 2
        assert [a for a, s in sheets.items() if name in s.tools] == ["servicing_specialist"]


def test_a_specialist_without_the_tool_is_refused(call):
    verify(call)
    with as_agent("card_specialist", call):
        res = t.send_email_change_otp(call.acc, NEW_EMAIL)
    assert res["error"] == "NOT_ALLOWED"


def test_an_unverified_caller_gets_no_code(call):
    res = send(call)
    assert res["error"] == "CALLER_NOT_VERIFIED"
    with session_scope() as db:
        from cms.models import OtpChallenge
        assert db.scalar(select(OtpChallenge.challenge_id)) is None


def test_the_tools_are_scoped_to_the_account_of_the_call(call):
    verify(call)
    with as_agent("servicing_specialist", call):
        assert t.send_email_change_otp("acc_someone_else", NEW_EMAIL)["error"] == "ACCOUNT_MISMATCH"
        assert t.verify_email_change_otp("acc_someone_else", CODE, NEW_EMAIL, "otp_x")[
            "error"] == "ACCOUNT_MISMATCH"


def test_a_guarded_turn_sends_no_code(call):
    verify(call)
    from agents.tools.context import harness_context

    ctx = harness_context(session_id=call.vs, account_id=call.acc, agent_code="servicing_specialist",
                          turn_id=call.turn, guard="LOW_CONFIDENCE")
    with use_context(ctx):
        res = t.send_email_change_otp(call.acc, NEW_EMAIL)
    assert res["ok"] is False and res["error"] != "CALLER_NOT_VERIFIED"


# -- the flow, and where the code may appear -------------------------------------------
def test_the_code_is_never_returned_stored_or_traced_in_the_clear(call):
    verify(call)
    sent = send(call)
    assert sent["ok"] and sent["sent_to"].endswith("9999") and "dev_code" not in sent
    turn = new_turn(call)
    with session_scope() as db:
        db.get(VoiceTurn, turn).text = CODE        # a bare number, which pattern masking cannot find
    with as_agent("servicing_specialist", call, turn=turn):
        bad = t.verify_email_change_otp(call.acc, "111111", NEW_EMAIL, sent["challenge_id"])
        good = t.verify_email_change_otp(call.acc, CODE, NEW_EMAIL, sent["challenge_id"])
    assert bad["ok"] is False and bad["error"] == "OTP_WRONG_CODE" and bad["attempts_left"] == 4
    assert good == {"ok": True, "verified": True, "challenge_id": sent["challenge_id"]}
    with session_scope() as db:
        everything = " ".join(
            str(x) for x in [
                *[(c.arguments, c.result) for c in db.scalars(select(AgentToolCall))],
                *[a.description for a in db.scalars(select(VoiceAction))],
                *[v.text for v in db.scalars(select(VoiceTurn))]])
        assert CODE not in everything and "111111" not in everything
        verify_calls = [c for c in db.scalars(select(AgentToolCall)) if c.tool_name == "verify_email_change_otp"]
        assert verify_calls and all(c.arguments["code"] == "[REDACTED]" for c in verify_calls)
        assert verify_calls[0].arguments["challenge_id"] == sent["challenge_id"]
        assert db.get(VoiceTurn, turn).text == "[caller gave a one-time code]"


def test_a_wrong_code_is_counted_and_five_lock_the_challenge(call):
    verify(call)
    sent = send(call)
    with as_agent("servicing_specialist", call):
        last = None
        for _ in range(5):
            last = t.verify_email_change_otp(call.acc, "000000", NEW_EMAIL, sent["challenge_id"])
        again = t.verify_email_change_otp(call.acc, CODE, NEW_EMAIL, sent["challenge_id"])
    assert last["error"] == "OTP_LOCKED"
    assert again["error"] == "OTP_LOCKED"          # the right code no longer helps


def test_the_code_is_bound_to_the_email_it_was_sent_for(call):
    verify(call)
    sent = send(call)
    with as_agent("servicing_specialist", call):
        res = t.verify_email_change_otp(call.acc, CODE, "other@example.com", sent["challenge_id"])
    assert res["error"] == "OTP_MISMATCH"


def test_a_later_turn_finds_the_code_sent_for_the_email_without_the_id(call):
    """The specialist answers the spoken code a turn after sending it and has not seen the id."""
    verify(call)
    sent = send(call)
    with as_agent("servicing_specialist", call):
        blank = t.verify_email_change_otp(call.acc, "000000", NEW_EMAIL)
        guessed = t.verify_email_change_otp(call.acc, "000000", NEW_EMAIL, "ch_mock_challenge_id")
        good = t.verify_email_change_otp(call.acc, CODE, NEW_EMAIL)
        nothing_sent = t.verify_email_change_otp(call.acc, CODE, "never.sent@example.com")
    assert blank["error"] == "OTP_WRONG_CODE" and guessed["attempts_left"] == 3
    assert good["ok"] and good["challenge_id"] == sent["challenge_id"]
    assert nothing_sent["ok"] is False and nothing_sent["error"] == "OTP_INVALID"


# -- the request: a dry run keeps the code, the real request spends it ------------------
def test_validate_does_not_spend_the_code_but_create_does_once(call):
    verify(call)
    sent = send(call)
    with as_agent("servicing_specialist", call):
        assert t.verify_email_change_otp(call.acc, CODE, NEW_EMAIL, sent["challenge_id"])["ok"]
    params = {"email": NEW_EMAIL, "otp_challenge_id": sent["challenge_id"]}
    with session_scope() as db:
        service = ServiceRequestService(db)
        for _ in range(3):                       # pre-flight, read-back and the like
            service.validate(call.acc, "EMAIL_ADDRESS_CHANGE", dict(params))
    with session_scope() as db:
        sr = ServiceRequestService(db).create(
            account_id=call.acc, catalogue_code="EMAIL_ADDRESS_CHANGE", actor="t", channel="VOICE",
            parameters=dict(params))
        assert sr.service_request_status == "RESOLVED"
    with session_scope() as db, pytest.raises(ApiError) as exc:
        ServiceRequestService(db).create(
            account_id=call.acc, catalogue_code="EMAIL_ADDRESS_CHANGE", actor="t", channel="VOICE",
            parameters=dict(params))
    assert exc.value.code == "OTP_USED"


def test_the_request_without_a_verified_code_is_refused_before_the_caller_is_asked(call):
    verify(call)
    with as_agent("servicing_specialist", call):
        res = t.log_service_request(
            call.acc, "EMAIL_ADDRESS_CHANGE", "new e-mail",
            parameters_json='{"email": "new.me@example.com"}')
    assert res["ok"] is False and res.get("confirmation_id") is None
    assert res["error"] == "OTP_REQUIRED"


def test_the_fixed_code_is_ignored_outside_local_and_test(monkeypatch):
    from types import SimpleNamespace

    from cms.services import otp

    assert otp._new_code() == CODE                       # the test environment honours it
    monkeypatch.setattr(otp, "settings", SimpleNamespace(environment="production"))
    assert {otp._new_code() for _ in range(5)} != {CODE}  # a deployment draws a random code


# -- masking ------------------------------------------------------------------------------
@pytest.mark.parametrize("said", [
    "the code is 483920", "my otp 4 8 3 9 2 0 thanks", "कोड 483920 है", "Code 4 8 3 9 2 0 hai",
    "one time code: 483-920", "verification code is 483920"])
def test_a_code_spoken_after_a_cue_is_masked(said):
    out = mask_text(said)
    assert "483" not in out and "[OTP]" in out


def test_a_pincode_or_ifsc_is_not_taken_for_a_code():
    assert mask_text("pin code 411001") == "pin code 411001"
    assert mask_text("14 MG Road, Pune, pincode 411001") == "14 MG Road, Pune, pincode 411001"
    assert mask_text("IFSC code HDFC0000240") == "IFSC code HDFC0000240"


def test_a_code_under_a_key_is_redacted():
    out = mask_json({"otp_code": CODE, "one_time_code": CODE, "otp": CODE})
    assert set(out.values()) == {"[REDACTED]"}
