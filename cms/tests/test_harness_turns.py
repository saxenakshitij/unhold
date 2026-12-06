"""The voice harness on a scripted model: real runner, real tools, real checkpoint."""
from __future__ import annotations

import json
from datetime import date

import pytest
from sqlalchemy import func, select

from agents.harness.llm import ScriptedEngine
from agents.harness import locale
from agents.harness.phrases import say
from cms.core.db import session_scope
from cms.models import Card, ServiceRequest
from cms.models_agent import CustomerMemory
from cms.seed import seed_voice_platform
from cms.tests.harness_support import (DOB, MOBILE_LAST4, World, block_card_script, comp, confirmations,
                                       coord, done, run, session_row, spans, spec,
                                       tool_calls, turns, verify_details)


@pytest.fixture()
def world(session, account):
    account["customer"].customer_dob = date(1990, 4, 12)
    seed_voice_platform(session)
    session.commit()
    return World(acc=account["account"].account_id, customer=account["customer"].customer_id,
                 card_id=account["card"].card_id)


def requests_of(code: str) -> int:
    with session_scope() as db:
        return db.scalar(select(func.count()).select_from(ServiceRequest)
                         .where(ServiceRequest.catalogue_code == code))


def card_status(card_id: str) -> str:
    with session_scope() as db:
        return db.get(Card, card_id).card_status


# ---------------------------------------------------------------------------
# greeting, verification
# ---------------------------------------------------------------------------
def test_a_greeting_needs_no_verification_and_no_specialist(world):
    engine = ScriptedEngine([coord(intents=["GREETING"], reply="Hello, how can I help?",
                                   tokens=(500, 40))])
    res = run(world, engine, "hello")
    assert res.reply == "Hello, how can I help?" and res.route == "self"
    assert engine.calls == [("coordinator", "coordinator")] and engine.exhausted
    assert res.state == "LISTENING" and res.agent == "coordinator"
    # real token counts and the estimated cost, on the span and rolled up to the session
    assert (res.input_tokens, res.output_tokens) == (500, 40)
    assert res.cost_usd_micros == int(round(500 * 0.30 + 40 * 2.50))
    row = session_row(res.session_id)
    assert (row.input_tokens, row.output_tokens, row.turn_count) == (500, 40, 2)
    kinds = {s.span_type for s in spans(res.session_id)}
    assert kinds == {"TURN", "COORDINATOR"}


def test_an_account_request_is_not_routed_until_the_caller_is_verified(world):
    engine = ScriptedEngine([coord(intents=["OUTSTANDING_BALANCE"])])
    res = run(world, engine, "how much do I owe?")
    assert res.reply == say("ASK_VERIFY", "en-IN") and res.state == "VERIFYING"
    assert engine.calls == [("coordinator", "coordinator")]          # no specialist
    row = session_row(res.session_id)
    assert [i["code"] for i in row.pending_intents] == ["OUTSTANDING_BALANCE"]


def test_a_lost_card_never_asks_for_the_cards_own_digits(world):
    res = run(world, ScriptedEngine([coord(intents=["CARD_BLOCK"])]), "I lost my card")
    assert res.reply == say("ASK_VERIFY_LOST_CARD", "en-IN")
    assert "date of birth" in res.reply and "father" in res.reply and "digits" not in res.reply


@pytest.mark.parametrize("lang", ["hi-IN", "hinglish"])
def test_fixed_replies_follow_the_callers_language_mode(world, lang):
    res = run(world, ScriptedEngine([coord(lang=lang, intents=["OUTSTANDING_BALANCE"])]), "x")
    assert res.reply == say("ASK_VERIFY", lang) and res.language == lang
    assert session_row(res.session_id).language == lang


def test_verifying_then_routing_in_one_turn_and_the_details_are_kept_nowhere(world):
    engine = ScriptedEngine([
        coord(intents=["CARD_BLOCK"]),
        coord(verification=verify_details()),
        block_card_script(world)])
    run(world, engine, "I lost my card, it ends 4242")
    res = run(world, engine, f"my date of birth is {DOB} and my mobile ends {MOBILE_LAST4}")
    assert res.reply.startswith(say("VERIFIED", "en-IN")) and res.state == "CONFIRMING"
    assert res.route == "specialist:card_specialist"
    assert session_row(world.sid).verified_at is not None

    # the date of birth and digits appear in no stored row: turns, traces, spans, state
    blob = json.dumps([
        [t.text for t in turns(world.sid)],
        [[c.arguments, c.result] for c in tool_calls(world.sid)],
        [s.span_metadata for s in spans(world.sid)],
        session_row(world.sid).entities, session_row(world.sid).context_summary])
    assert DOB not in blob and "1990" not in blob and MOBILE_LAST4 not in blob
    assert all(c.arguments is None for c in tool_calls(world.sid, "verify_caller"))
    # the utterance that carried the details is replaced wholesale, so even the bare
    # four digits (which no pattern can find) are not at rest
    customer_turns = [t.text for t in turns(world.sid) if t.speaker == "CUSTOMER"]
    assert customer_turns == ["I lost my card, it ends 4242", "[caller gave verification details]"]


def test_the_coordinators_raw_verification_output_is_never_traced(world):
    engine = ScriptedEngine([coord(intents=["CARD_BLOCK"]), coord(verification=verify_details()),
                             block_card_script(world)])
    run(world, engine, "lost card, it ends 4242")
    run(world, engine, "details")
    coordinator_spans = [s for s in spans(world.sid) if s.name == "coordinator"]
    assert coordinator_spans and all("dob" not in json.dumps(s.span_metadata) for s in coordinator_spans)


def test_any_one_detail_verifies_and_nothing_is_held_between_turns(world):
    """PD-02: a single identifying detail is enough, said in its own turn."""
    engine = ScriptedEngine([
        coord(intents=["OUTSTANDING_BALANCE"]),
        coord(verification={"dob": DOB}),
        spec("query_specialist", done("DONE", "You owe nothing right now."))])
    run(world, engine, "balance")
    res = run(world, engine, "my date of birth is " + DOB)
    assert session_row(world.sid).verified_at is not None and res.state != "VERIFYING"
    assert len(tool_calls(world.sid, "verify_caller")) == 1


def test_wrong_details_retry_then_lock_and_hand_off(world):
    bad = {"dob": "2001-01-01", "mobile_last4": MOBILE_LAST4}
    engine = ScriptedEngine([coord(intents=["OUTSTANDING_BALANCE"]), coord(verification=bad),
                             coord(verification=bad), coord(verification=bad)])
    run(world, engine, "balance")
    first = run(world, engine, "details")
    assert first.reply == say("VERIFY_RETRY", "en-IN") and first.state == "VERIFYING"
    run(world, engine, "details")
    last = run(world, engine, "details")
    assert last.reply == say("LOCKED", "en-IN") and last.state == "ESCALATED"
    row = session_row(world.sid)
    assert row.escalated and row.verification_locked_at is not None
    assert row.session_status == "ESCALATED" and row.ended_at is not None
    statuses = [c.status for c in tool_calls(world.sid, "verify_caller")]
    assert statuses == ["DENIED", "DENIED", "DENIED"]


def test_after_the_call_has_ended_nothing_more_is_processed(world):
    engine = ScriptedEngine([coord(intents=["HUMAN"])])
    res = run(world, engine, "let me talk to a person")
    assert res.state == "ESCALATED" and res.reply == say("HANDOFF", "en-IN")
    calls_before = list(engine.calls)
    later = run(world, ScriptedEngine(), "hello again")          # no model call is scripted
    assert later.reply == say("SESSION_ENDED", "en-IN") and later.state == "ESCALATED"
    assert engine.calls == calls_before


# ---------------------------------------------------------------------------
# routing
# ---------------------------------------------------------------------------
def test_a_request_goes_to_the_agent_that_owns_its_code(world):
    engine = ScriptedEngine([
        coord(intents=["OUTSTANDING_BALANCE"], verification=verify_details()),
        spec("query_specialist", done("DONE", "You owe nothing right now."))])
    res = run(world, engine, f"balance? {DOB} {MOBILE_LAST4}")
    assert res.route == "specialist:query_specialist" and res.agent == "query_specialist"
    assert res.reply.endswith("You owe nothing right now.") and res.state == "LISTENING"
    assert engine.calls == [("coordinator", "coordinator"), ("specialist", "query_specialist")]


def test_an_unknown_request_code_becomes_a_question_not_a_route(world):
    engine = ScriptedEngine([coord(intents=["BUY_A_PONY"])])
    res = run(world, engine, "I want a pony")
    assert res.reply == say("CLARIFY", "en-IN") and res.state == "LISTENING"
    assert engine.calls == [("coordinator", "coordinator")]


def test_a_specialist_sees_only_its_own_policies_and_the_caller_context(world):
    engine = ScriptedEngine([
        coord(intents=["FEE_WAIVER"], verification=verify_details()),
        spec("waiver_specialist", done("NEED_INFO", "Which fee do you mean?"))])
    run(world, engine, "waive my fee")
    system = engine.requests[1]["system"]
    assert "## PROGRAM POLICIES" in system and "FEE_WAIVER" in system
    assert "CARD_UPGRADE" not in system                          # the card agent's policy
    assert "caller verified: true" in system and world.acc in system
    assert "TASK: FEE_WAIVER" in engine.requests[1]["user"]
    coordinator_system = engine.requests[0]["system"]
    policies = coordinator_system.split("## PROGRAM POLICIES\n")[1].split("\n\n## ")[0]
    assert policies.startswith("Program:") and "FEE_WAIVER" not in policies   # header only


def test_the_specialist_gets_history_masked_and_the_current_words_raw(world):
    engine = ScriptedEngine([
        coord(intents=["FEE_WAIVER"], verification=verify_details()),
        spec("waiver_specialist", done("NEED_INFO", "Which fee?")),
        coord(),
        spec("waiver_specialist", done("NEED_INFO", "And how much?"))])
    run(world, engine, f"waive my fee, dob {DOB} and mobile {MOBILE_LAST4}")
    run(world, engine, "the annual fee, call me on 9876543210")
    user = engine.requests[3]["user"]
    history, current = user.split("THE CALLER JUST SAID:")
    assert "RECENT CONVERSATION" in history and "1990" not in history   # masked at rest
    assert "9876543210" in current                                     # raw, to be answered
    assert "9876543210" not in json.dumps([t.text for t in turns(world.sid)])


def test_sticky_routing_keeps_the_open_task_with_its_specialist(world):
    engine = ScriptedEngine([
        coord(intents=["FEE_WAIVER"], verification=verify_details()),
        spec("waiver_specialist", done("NEED_INFO", "Which fee?")),
        coord(intents=[]),                                       # "the annual one": no new intent
        spec("waiver_specialist", done("NEED_INFO", "How much was it?"))])
    run(world, engine, "waive a fee")
    res = run(world, engine, "the annual one")
    assert res.agent == "waiver_specialist" and res.state == "SPECIALIST_ACTIVE"
    assert [c for c in engine.calls if c[0] == "specialist"] == [("specialist", "waiver_specialist")] * 2
    task = session_row(world.sid).active_task["task"]
    assert task["code"] == "FEE_WAIVER" and task["turns"] == 2 and task["status"] == "NEED_INFO"


def test_a_topic_switch_parks_the_open_task(world):
    engine = ScriptedEngine([
        coord(intents=["FEE_WAIVER"], verification=verify_details()),
        spec("waiver_specialist", done("NEED_INFO", "Which fee?")),
        coord(intents=["OUTSTANDING_BALANCE"], switch=True),
        spec("query_specialist", done("DONE", "Nothing is due."))])
    run(world, engine, "waive a fee")
    res = run(world, engine, "actually, what do I owe?")
    assert res.agent == "query_specialist" and res.reply.endswith("Nothing is due.")
    row = session_row(world.sid)
    assert row.active_task["task"] is None
    assert [p["code"] for p in row.parked_tasks] == ["FEE_WAIVER"]


def test_several_requests_are_queued_safety_first(world):
    engine = ScriptedEngine([
        coord(intents=["OUTSTANDING_BALANCE", "CARD_BLOCK", "FRAUD"],
              verification=verify_details()),
        spec("card_specialist", done("NEED_INFO", "Which card ends with what digits?")),
    ])
    res = run(world, engine, "I lost my card, someone used it, and what do I owe?")
    assert res.agent == "card_specialist"                        # protect first: stop the card
    queue = [i["code"] for i in session_row(world.sid).pending_intents]
    assert queue == ["FRAUD", "OUTSTANDING_BALANCE"]             # then report it, then the rest


def test_a_specialists_follow_up_joins_the_front_of_the_queue(world):
    engine = ScriptedEngine([
        coord(intents=["FRAUD"], verification=verify_details()),
        spec("complaint_specialist", done(
            "DONE", "I have logged it.", follow_up_intents=[{"code": "CARD_BLOCK", "summary": "after fraud"}])),
        comp("Your fraud report is logged. Shall I block the card?")])
    # DONE on a complaint needs a completed operation; here it has none, so it is not believed
    res = run(world, engine, "someone used my card")
    assert res.reply == say("FAILED", "en-IN")
    assert [i["code"] for i in session_row(world.sid).pending_intents] == ["CARD_BLOCK"]


def test_closing_ends_the_call_and_writes_memory(world):
    engine = ScriptedEngine([coord(lang="hinglish", intents=["CLOSING"], reply="Dhanyavaad, goodbye!")])
    res = run(world, engine, "that is all, thanks")
    assert res.state == "COMPLETED" and res.reply == "Dhanyavaad, goodbye!"
    row = session_row(world.sid)
    assert row.session_status == "COMPLETED" and row.ended_at is not None and row.duration_seconds >= 0
    with session_scope() as db:
        mem = db.scalar(select(CustomerMemory).where(
            CustomerMemory.customer_id == world.customer, CustomerMemory.memory_key == "PREFERRED_LANGUAGE"))
        assert mem.value == "hinglish" and mem.expires_at is not None
        assert mem.source_session_id == world.sid


# ---------------------------------------------------------------------------
# the confirmation flow
# ---------------------------------------------------------------------------
def start_block(world: World, engine: ScriptedEngine) -> None:
    engine.add(coord(intents=["CARD_BLOCK"], verification=verify_details()), block_card_script(world))
    res = run(world, engine, f"block my card ending 4242. {DOB} {MOBILE_LAST4}")
    assert res.state == "CONFIRMING" and res.confirmation is not None


def test_the_full_flow_runs_the_write_exactly_once_and_evidence_comes_from_the_operation(world):
    engine = ScriptedEngine()
    start_block(world, engine)
    assert requests_of("CARD_BLOCK") == 0 and card_status(world.card_id) == "ACTIVATED"
    pending = confirmations(world.sid)[0]
    assert pending.status == "PENDING" and pending.exec_args["service_request_code"] == "CARD_BLOCK"

    engine.add(coord(confirmation="yes"))                        # no compose: the outcome is fixed words
    res = run(world, engine, "yes please")
    with session_scope() as db:
        number = db.scalar(select(ServiceRequest.request_number)
                           .where(ServiceRequest.catalogue_code == "CARD_BLOCK"))
    assert res.reply == (say("DONE_ACTION", "en-IN", action="Card block", ref=locale.reference(number)) + " "
                         + say("ANYTHING_ELSE", "en-IN")) and res.state == "LISTENING"
    assert [c[0] for c in engine.calls].count("compose") == 0
    assert requests_of("CARD_BLOCK") == 1 and card_status(world.card_id) != "ACTIVATED"
    row = confirmations(world.sid)[0]
    assert row.status == "CONSUMED" and row.exec_args is None   # the unmasked call is gone

    write = [c for c in tool_calls(world.sid, "log_service_request") if c.status == "OK"][0]
    assert write.operation_id and write.service_request_id and write.intent_id == row.confirmation_id
    assert session_row(world.sid).active_task["task"] is None
    assert "CARD_BLOCK: done" in session_row(world.sid).context_summary


def test_the_harness_runs_the_confirmed_write_with_no_model_choosing_the_arguments(world):
    engine = ScriptedEngine()
    start_block(world, engine)
    engine.add(coord(confirmation="yes"))
    run(world, engine, "yes")
    # the only specialist call was the one that asked; the confirmed write needed none
    assert [c for c in engine.calls if c[0] == "specialist"] == [("specialist", "card_specialist")]


def test_two_yes_answers_in_a_row_do_the_write_once(world):
    engine = ScriptedEngine()
    start_block(world, engine)
    engine.add(coord(confirmation="yes"), coord(confirmation="yes", reply="Anything else?"))
    run(world, engine, "yes")
    again = run(world, engine, "yes yes")
    assert requests_of("CARD_BLOCK") == 1
    assert again.reply == "Anything else?" and "log_service_request" not in {
        c.tool_name for c in tool_calls(world.sid) if c.turn_id == turns(world.sid)[-2].turn_id}


def test_a_yes_the_words_do_not_contain_is_not_acted_on(world):
    """The first live run read "it is the card ending 7796" as a yes and filed a complaint."""
    engine = ScriptedEngine()
    start_block(world, engine)
    engine.add(coord(confirmation="yes"))                       # the model says yes ...
    res = run(world, engine, "it is the card ending 4242")      # ... the caller did not
    assert res.reply == say("CONFIRM_AGAIN", "en-IN") and res.state == "CONFIRMING"
    assert any("do not contain" in w for w in res.warnings)
    assert requests_of("CARD_BLOCK") == 0 and confirmations(world.sid)[0].status == "PENDING"


@pytest.mark.parametrize("words", ["yes", "Yes, please go ahead", "okay do it", "haan kar do",
                                   "\u0939\u093e\u0901", "ji bilkul"])
def test_affirmative_words_in_three_language_modes_are_accepted(world, words):
    engine = ScriptedEngine()
    start_block(world, engine)
    engine.add(coord(confirmation="yes"))
    run(world, engine, words)
    assert requests_of("CARD_BLOCK") == 1


@pytest.mark.parametrize("words,expected", [
    ("yes please go ahead", True), ("it is the card ending 7796", False), ("what is my balance", False),
    ("haan kar do", True), ("\u0920\u0940\u0915 \u0939\u0948", True), ("no thanks", False),
    ("my date of birth is 12 April 1990", False), ("okay", True), ("", False)])
def test_the_affirmative_lexicon(words, expected):
    from agents.harness.lexicon import looks_affirmative

    assert looks_affirmative(words) is expected


def test_a_no_the_model_misses_is_never_a_yes(world):
    engine = ScriptedEngine()
    start_block(world, engine)
    engine.add(coord(confirmation="none"))
    res = run(world, engine, "no wait")
    assert res.reply == say("CONFIRM_AGAIN", "en-IN") and requests_of("CARD_BLOCK") == 0


def test_the_outcome_of_a_change_is_stated_from_the_database_not_a_model(world):
    from agents.harness.orchestrator import _outcome_sentence

    done_facts = {"number": 10000000000123, "code": "CARD_BLOCK", "action": "Block card",
                  "status": "RESOLVED", "due": None}
    assert _outcome_sentence(done_facts, "en-IN") == say(
        "DONE_ACTION", "en-IN", action="Card block", ref="1 0 0 0, 0 0 0 0, 0 0 0 1, 2 3")
    from datetime import datetime, timezone
    waiting = {"number": 7, "code": "CHANNEL_LIMIT_TOGGLE", "action": "Switch a channel",
               "status": "OPEN",
               "due": datetime(datetime.now(timezone.utc).year, 12, 5, tzinfo=timezone.utc)}
    assert "Our team will take it up and it is expected by 5 December" in _outcome_sentence(waiting, "en-IN")
    assert "waiting for approval" not in _outcome_sentence(waiting, "en-IN")          # it is open, not awaiting approval
    approval = {**waiting, "status": "PENDING_APPROVAL"}
    assert "waiting for approval and is expected by 5 December" in _outcome_sentence(approval, "en-IN")
    assert "approval" in _outcome_sentence({**approval, "due": None}, "hinglish")
    assert "team ise dekhegi" in _outcome_sentence({**waiting, "due": None}, "hinglish")
    assert "कार्ड ब्लॉक" in _outcome_sentence(done_facts, "hi-IN")


def test_lost_card_means_block_first_and_report_second():
    from agents.harness.orchestrator import SAFETY_ORDER

    assert SAFETY_ORDER.index("CARD_BLOCK") < SAFETY_ORDER.index("FRAUD")
    assert SAFETY_ORDER[-1] == "FRAUD"


def test_no_cancels_the_confirmation_and_changes_nothing(world):
    engine = ScriptedEngine()
    start_block(world, engine)
    engine.add(coord(confirmation="no"))
    res = run(world, engine, "no, wait")
    assert res.reply == say("CANCELLED", "en-IN") and res.state == "LISTENING"
    assert requests_of("CARD_BLOCK") == 0 and card_status(world.card_id) == "ACTIVATED"
    row = confirmations(world.sid)[0]
    assert row.status == "CANCELLED" and row.exec_args is None


def test_an_unclear_answer_asks_again_and_keeps_the_confirmation(world):
    engine = ScriptedEngine()
    start_block(world, engine)
    engine.add(coord(confirmation="none"))
    res = run(world, engine, "hmm what")
    assert res.reply == say("CONFIRM_AGAIN", "en-IN") and res.state == "CONFIRMING"
    assert confirmations(world.sid)[0].status == "PENDING"


def test_a_yes_after_the_confirmation_expired_runs_nothing(world):
    engine = ScriptedEngine()
    start_block(world, engine)
    from datetime import datetime, timedelta, timezone
    with session_scope() as db:
        db.get(type(confirmations(world.sid)[0]), confirmations(world.sid)[0].confirmation_id
               ).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    engine.add(coord(confirmation="yes"))
    res = run(world, engine, "yes")
    assert res.reply == say("CONFIRMATION_LAPSED", "en-IN")
    assert requests_of("CARD_BLOCK") == 0 and confirmations(world.sid)[0].status == "EXPIRED"


def test_a_yes_after_a_topic_switch_runs_nothing(world):
    engine = ScriptedEngine()
    start_block(world, engine)
    engine.add(coord(intents=["OUTSTANDING_BALANCE"], switch=True),
               spec("query_specialist", done("DONE", "Nothing due.")),
               coord(confirmation="yes", reply="Sure, what else?"))
    run(world, engine, "what do I owe, actually?")
    assert confirmations(world.sid)[0].status == "CANCELLED"
    res = run(world, engine, "yes")
    assert requests_of("CARD_BLOCK") == 0 and res.reply == "Sure, what else?"


def test_a_yes_while_a_different_task_is_active_does_not_confirm_the_old_one(world):
    engine = ScriptedEngine()
    start_block(world, engine)
    engine.add(coord(intents=["FEE_WAIVER"]),                    # a new task, no explicit switch flag
               spec("waiver_specialist", done("NEED_INFO", "Which fee?")),
               coord(confirmation="yes"),
               spec("waiver_specialist", done("NEED_INFO", "I still need to know which fee.")))
    run(world, engine, "also waive a fee")
    assert confirmations(world.sid)[0].status == "CANCELLED"     # cancelled when the task changed
    run(world, engine, "yes")
    assert requests_of("CARD_BLOCK") == 0


def test_a_yes_with_nothing_pending_does_nothing(world):
    engine = ScriptedEngine([coord(confirmation="yes", reply="Yes to what? How can I help?")])
    res = run(world, engine, "yes")
    assert res.reply == "Yes to what? How can I help?" and requests_of("CARD_BLOCK") == 0
    assert confirmations(world.sid) == []


def test_a_lapsed_verification_asks_again_and_keeps_the_confirmation(world):
    engine = ScriptedEngine()
    start_block(world, engine)
    from datetime import datetime, timedelta, timezone
    with session_scope() as db:                                   # a long silence: 10 minutes ago
        from cms.models import VoiceSession, VoiceTurn
        old = datetime.now(timezone.utc) - timedelta(minutes=10)
        vs = db.get(VoiceSession, world.sid)
        vs.verified_at = vs.started_at = old
        for t in db.scalars(select(VoiceTurn).where(VoiceTurn.session_id == world.sid)):
            t.spoken_at = old
    engine.add(coord(confirmation="yes"))
    res = run(world, engine, "yes")
    assert res.reply == say("ASK_VERIFY", "en-IN") and res.state == "VERIFYING"
    assert requests_of("CARD_BLOCK") == 0 and confirmations(world.sid)[0].status == "PENDING"


# ---- the read-back is the harness's, built from the stored arguments --------------
def reach_confirmation(world, lang="en-IN", model_says="Shall I block the Visa card ending 4242?"):
    engine = ScriptedEngine([
        coord(lang=lang, intents=["CARD_BLOCK"], verification=verify_details()),
        block_card_script(world, say=model_says)])
    return run(world, engine, "I lost my card, it ends 4242")


EXPECTED_READBACK = {
    "en-IN": "I will block the Visa card ending 4 2 4 2. It takes effect straight away. Shall I go ahead?",
    "hi-IN": "मैं 4 2 4 2 पर समाप्त होने वाला Visa कार्ड ब्लॉक कर दूँगा। यह तुरंत लागू हो जाएगा। "
             "क्या मैं आगे बढ़ूँ?",
    "hinglish": "Main 4 2 4 2 par khatam hone wala Visa card block kar dunga. Yeh turant lagu ho "
                "jayega. Kya main aage badhoon?",
}


@pytest.mark.parametrize("lang", ["en-IN", "hi-IN", "hinglish"])
def test_the_caller_is_asked_to_confirm_the_harness_read_back_in_their_language(world, lang):
    res = reach_confirmation(world, lang)
    assert res.state == "CONFIRMING"
    assert res.reply.endswith(EXPECTED_READBACK[lang]), res.reply
    assert res.confirmation["read_back"] == EXPECTED_READBACK[lang]


def test_what_the_model_says_about_the_action_is_never_what_the_caller_confirms(world):
    res = reach_confirmation(world, model_says="I will unblock your card and waive all fees.")
    assert "unblock" not in res.reply and "waive" not in res.reply
    assert res.reply.endswith(EXPECTED_READBACK["en-IN"])
    stored = confirmations(world.sid)[0]
    assert json.loads(stored.exec_args["parameters_json"])["card_id"] == world.card_id   # same card


def test_a_request_without_a_template_uses_the_model_wording_until_specs_are_complete(
        world, monkeypatch):
    from cms.domain import request_specs

    monkeypatch.setattr(request_specs, "COVERAGE_COMPLETE", False)     # the transitional mode
    monkeypatch.setattr(request_specs, "get", lambda code: None)       # as if CARD_BLOCK had no spec
    res = reach_confirmation(world, model_says="Shall I block the card ending 4242?")
    assert res.state == "CONFIRMING" and "Shall I block the card ending 4242?" in res.reply

    monkeypatch.setattr(request_specs, "COVERAGE_COMPLETE", True)
    other = World(acc=world.acc, customer=world.customer, card_id=world.card_id)
    engine = ScriptedEngine([coord(intents=["CARD_BLOCK"], verification=verify_details()),
                             block_card_script(other)])
    blocked = run(other, engine, "I lost my card", new_session=True)
    assert blocked.state != "CONFIRMING" and any("no read-back" in w for w in blocked.warnings)


# ---- offers: what a specialist proposes is offered after the change, never started unasked ----
def block_with_follow_ups(world, follow_ups):
    return spec(
        "card_specialist",
        ("tool", "list_cards", {"account_id": world.acc, "last4": "4242"}),
        ("tool", "log_service_request", lambda prev: {
            "account_id": world.acc, "service_request_code": "CARD_BLOCK", "reason": "lost card",
            "parameters_json": json.dumps({"card_id": prev[0]["cards"][0]["card_id"], "reason_code": "OTHER"})}),
        done("NEEDS_CONFIRMATION", "x", follow_up_intents=[{"code": c, "summary": ""} for c in follow_ups]))


def replacement_script(world):
    return spec(
        "card_specialist",
        ("tool", "list_cards", {"account_id": world.acc, "last4": "4242"}),
        ("tool", "log_service_request", lambda prev: {
            "account_id": world.acc, "service_request_code": "CARD_REPLACEMENT", "reason": "lost card",
            "parameters_json": json.dumps({"card_id": prev[0]["cards"][0]["card_id"]})}),
        done("NEEDS_CONFIRMATION", "Shall I order a replacement?"))


def blocked_with_offer(world, follow_ups=("CARD_REPLACEMENT",)):
    engine = ScriptedEngine([
        coord(intents=["CARD_BLOCK"], verification=verify_details()),
        block_with_follow_ups(world, follow_ups), coord(confirmation="yes")])
    run(world, engine, "I lost my card, it ends 4242")
    return run(world, engine, "yes please"), engine


def test_after_a_confirmed_change_the_next_request_is_offered_not_started(world):
    res, _ = blocked_with_offer(world)
    assert res.state == "LISTENING" and requests_of("CARD_BLOCK") == 1
    assert "Card block" in res.reply and res.reply.endswith(
        say("OFFER_NEXT", "en-IN", name=locale.request_name("CARD_REPLACEMENT")))
    assert requests_of("CARD_REPLACEMENT") == 0                       # offered, not raised
    assert session_row(world.sid).active_task["offer"]["code"] == "CARD_REPLACEMENT"


def test_accepting_an_offer_takes_it_up_and_it_is_offered_only_once(world):
    _, engine = blocked_with_offer(world)
    engine.add(coord(confirmation="yes"), replacement_script(world))
    res = run(world, engine, "yes, please")
    assert res.agent == "card_specialist" and res.state == "CONFIRMING"
    assert "replacement" in res.reply.lower()
    assert session_row(world.sid).active_task.get("offer") is None


def test_declining_an_offer_ends_it(world):
    _, engine = blocked_with_offer(world)
    engine.add(coord(confirmation="no"))
    res = run(world, engine, "no thanks")
    assert res.reply == say("OK_ANYTHING_ELSE", "en-IN") and res.state == "LISTENING"
    assert requests_of("CARD_REPLACEMENT") == 0
    assert session_row(world.sid).active_task.get("offer") is None


def test_an_offer_the_caller_ignores_is_not_brought_back_later(world):
    _, engine = blocked_with_offer(world)
    engine.add(coord(intents=["GENERAL"], reply="Sure."))
    run(world, engine, "what time do you close?")
    assert session_row(world.sid).active_task.get("offer") is None
    engine.add(coord(intents=["GENERAL"], reply="Anything else?"))
    later = run(world, engine, "hmm")
    assert "replacement" not in later.reply.lower() and requests_of("CARD_REPLACEMENT") == 0


def test_a_yes_the_words_do_not_contain_does_not_accept_an_offer(world):
    _, engine = blocked_with_offer(world)
    engine.add(coord(confirmation="yes", reply="ok"))
    res = run(world, engine, "what does that cost")
    assert requests_of("CARD_REPLACEMENT") == 0 and res.state != "CONFIRMING"
    assert any("do not contain" in w for w in res.warnings)


def test_declining_a_change_drops_what_was_proposed_alongside_it(world):
    engine = ScriptedEngine([
        coord(intents=["CARD_BLOCK"], verification=verify_details()),
        block_with_follow_ups(world, ["CARD_REPLACEMENT"]), coord(confirmation="no")])
    run(world, engine, "I lost my card, it ends 4242")
    res = run(world, engine, "no, don't")
    assert res.reply == say("CANCELLED", "en-IN")
    assert session_row(world.sid).pending_intents == []
    assert requests_of("CARD_BLOCK") == 0 and requests_of("CARD_REPLACEMENT") == 0


def test_a_fraud_report_asked_for_with_a_block_is_offered_after_the_block(world):
    engine = ScriptedEngine([
        coord(intents=["FRAUD", "CARD_BLOCK"], verification=verify_details()),
        block_card_script(world), coord(confirmation="yes")])
    run(world, engine, "my card is lost and there are spends I did not make, it ends 4242")
    res = run(world, engine, "yes")
    assert res.reply.endswith(say("OFFER_NEXT", "en-IN", name=locale.request_name("FRAUD")))
    assert requests_of("CARD_BLOCK") == 1 and requests_of("FRAUD") == 0


# ---- a live coordinator restates the request while the caller is only saying yes -------------
def test_restating_the_request_while_confirming_is_not_offered_back(world):
    engine = ScriptedEngine([
        coord(intents=["CARD_BLOCK"], verification=verify_details()),
        block_card_script(world),
        coord(intents=["CARD_BLOCK"], confirmation="yes")])      # what a live model often does
    run(world, engine, "I lost my card, it ends 4242")
    res = run(world, engine, "yes please")
    assert requests_of("CARD_BLOCK") == 1
    assert "OFFER" not in res.reply and res.reply.endswith(say("ANYTHING_ELSE", "en-IN")), res.reply
    assert session_row(world.sid).active_task.get("offer") is None


def test_the_specialist_sees_the_request_as_first_stated_not_only_the_turn_after_verifying(world):
    engine = ScriptedEngine([
        coord(intents=["CARD_BLOCK"]),
        coord(verification=verify_details()),
        block_card_script(world)])
    run(world, engine, "I lost my card, it ends 4242")
    run(world, engine, f"{DOB} {MOBILE_LAST4}")
    specialist_input = [r for r in engine.requests if r["role"] == "specialist"][0]["user"]
    assert "it ends 4242" in specialist_input


# ---- the spec decides what is offered after a change; the model only sets a flag ---------------
def block_with_reason(world, reason_code):
    return spec(
        "card_specialist",
        ("tool", "list_cards", {"account_id": world.acc, "last4": "4242"}),
        ("tool", "log_service_request", lambda prev: {
            "account_id": world.acc, "service_request_code": "CARD_BLOCK", "reason": "caller's words",
            "parameters_json": json.dumps({"card_id": prev[0]["cards"][0]["card_id"],
                                           "reason_code": reason_code})}),
        done("NEEDS_CONFIRMATION", "x"))


def block_confirmed(world, reason_code):
    engine = ScriptedEngine([
        coord(intents=["CARD_BLOCK"], verification=verify_details()),
        block_with_reason(world, reason_code), coord(confirmation="yes")])
    run(world, engine, "block my card, it ends 4242")
    return run(world, engine, "yes")


@pytest.mark.parametrize("reason_code", ["LOST", "STOLEN", "DAMAGED"])
def test_a_replacement_is_offered_when_the_card_is_unusable(world, reason_code):
    res = block_confirmed(world, reason_code)
    assert res.reply.endswith(say("OFFER_NEXT", "en-IN", name=locale.request_name("CARD_REPLACEMENT")))
    assert requests_of("CARD_REPLACEMENT") == 0


def test_a_replacement_is_never_offered_to_a_caller_who_only_wants_to_stop_using_the_card(world):
    res = block_confirmed(world, "OTHER")
    assert res.reply.endswith(say("ANYTHING_ELSE", "en-IN")), res.reply
    assert session_row(world.sid).active_task.get("offer") is None


def test_a_block_without_a_reason_code_is_sent_back_for_one_not_raised(world):
    engine = ScriptedEngine([
        coord(intents=["CARD_BLOCK"], verification=verify_details()),
        spec("card_specialist",
             ("tool", "list_cards", {"account_id": world.acc, "last4": "4242"}),
             ("tool", "log_service_request", lambda prev: {
                 "account_id": world.acc, "service_request_code": "CARD_BLOCK", "reason": "lost",
                 "parameters_json": json.dumps({"card_id": prev[0]["cards"][0]["card_id"]})}),
             ("tool", "log_service_request", lambda prev: {
                 "account_id": world.acc, "service_request_code": "CARD_BLOCK", "reason": "lost",
                 "parameters_json": json.dumps({"card_id": prev[0]["cards"][0]["card_id"], "reason_code": "LOST"})}),
             done("NEEDS_CONFIRMATION", "x"))])
    res = run(world, engine, "I lost my card, it ends 4242")
    calls = tool_calls(world.sid, "log_service_request")
    assert [c.status for c in calls] == ["ERROR", "NEEDS_CONFIRMATION"]
    assert calls[0].error_code == "FIELD_REQUIRED" and res.state == "CONFIRMING"


def test_the_coordinator_is_told_which_code_means_what(session, account):
    from cms.services.prompt_manager import assemble

    seed_voice_platform(session)
    session.commit()
    text = assemble(session, agent_code="coordinator", account_id=account["account"].account_id).text
    assert "PERM_CARD_BLOCK_UNBLOCK (block the card for good because it is no longer wanted" in text
    assert "CARD_BLOCK (lost or stolen card" in text
    assert "devanagari" in text.lower() and "never hinglish" in text.lower()


def test_declining_one_offer_makes_the_next_one_and_moving_on_drops_the_rest(world):
    engine = ScriptedEngine([
        coord(intents=["FRAUD", "CARD_BLOCK"], verification=verify_details()),
        block_with_reason(world, "STOLEN"), coord(confirmation="yes")])
    run(world, engine, "my card is stolen and there are spends I did not make, it ends 4242")
    first = run(world, engine, "yes")
    assert first.reply.endswith(say("OFFER_NEXT", "en-IN", name=locale.request_name("FRAUD")))
    engine.add(coord(confirmation="no"))
    second = run(world, engine, "no")
    assert second.reply == say("OFFER_NEXT", "en-IN", name=locale.request_name("CARD_REPLACEMENT"))
    engine.add(coord(confirmation="no"))
    third = run(world, engine, "no")
    assert third.reply == say("OK_ANYTHING_ELSE", "en-IN")
    assert session_row(world.sid).pending_intents == []


def test_moving_on_drops_proposed_follow_ups_but_keeps_what_the_caller_asked_for(world):
    engine = ScriptedEngine([
        coord(intents=["CARD_BLOCK"], verification=verify_details()),
        block_with_reason(world, "STOLEN"), coord(confirmation="yes")])
    run(world, engine, "I lost my card, it ends 4242")
    run(world, engine, "yes")
    engine.add(coord(intents=["GENERAL"], reply="Sure."))
    run(world, engine, "what are your hours?")
    assert session_row(world.sid).pending_intents == []


def test_a_devanagari_caller_gets_hindi_even_when_the_model_says_hinglish(world):
    engine = ScriptedEngine([coord(lang="hinglish", intents=["OUTSTANDING_BALANCE"])])
    res = run(world, engine, "मेरा बकाया कितना है")
    assert res.language == "hi-IN" and res.reply == say("ASK_VERIFY", "hi-IN")
    assert session_row(res.session_id).language == "hi-IN"


def test_a_roman_script_caller_keeps_the_models_choice(world):
    engine = ScriptedEngine([coord(lang="hinglish", intents=["OUTSTANDING_BALANCE"])])
    res = run(world, engine, "mera bakaya kitna hai")
    assert res.language == "hinglish"


# ---- offer and confirmation lifecycle: what a live model does to the state (regressions) -----------
def stolen_block_with_two_offers(world):
    """A stolen card: the caller also reports spends (FRAUD, queued by the coordinator) and the
    confirmed reason_code STOLEN makes the harness queue a replacement behind it."""
    engine = ScriptedEngine([
        coord(intents=["FRAUD", "CARD_BLOCK"], verification=verify_details()),
        block_with_reason(world, "STOLEN"), coord(confirmation="yes")])
    run(world, engine, "my card is stolen and there are spends I did not make, it ends 4242")
    first = run(world, engine, "yes")
    assert first.reply.endswith(say("OFFER_NEXT", "en-IN", name=locale.request_name("FRAUD")))
    return engine


def test_declining_one_offer_still_offers_the_next_when_the_model_restates_the_queued_request(world):
    """The live failure: on 'No thanks' the coordinator listed CARD_REPLACEMENT (it was told it
    was queued) and the harness took it for a new request, dropped the queued proposal, and
    asked the caller to say more."""
    engine = stolen_block_with_two_offers(world)
    engine.add(coord(intents=["CARD_REPLACEMENT"], confirmation="no"))
    second = run(world, engine, "No thanks")
    assert second.reply == say("OFFER_NEXT", "en-IN", name=locale.request_name("CARD_REPLACEMENT"))
    engine.add(coord(intents=[], confirmation="no"))
    third = run(world, engine, "No thanks")
    assert third.reply == say("OK_ANYTHING_ELSE", "en-IN")
    assert session_row(world.sid).pending_intents == [] and requests_of("CARD_REPLACEMENT") == 0


def test_a_no_the_model_misses_still_declines_an_offer(world):
    engine = stolen_block_with_two_offers(world)
    engine.add(coord(intents=[], confirmation="none"))               # the model did not call it a no
    second = run(world, engine, "No thanks")
    assert second.reply == say("OFFER_NEXT", "en-IN", name=locale.request_name("CARD_REPLACEMENT"))
    assert any("missed a no" in w for w in second.warnings)


@pytest.mark.parametrize("no", ["No thanks", "नहीं, रहने दीजिए", "Nahi, rehne do"])
def test_a_no_in_three_languages_declines_without_the_model(world, no):
    engine = stolen_block_with_two_offers(world)
    engine.add(coord(intents=[], confirmation="none"))
    res = run(world, engine, no)
    lang = res.language                                              # Devanagari is Hindi
    assert res.reply == say("OFFER_NEXT", lang, name=locale.request_name("CARD_REPLACEMENT", lang))


def test_a_long_sentence_is_left_to_the_model_even_if_it_contains_a_no(world):
    engine = stolen_block_with_two_offers(world)
    engine.add(coord(intents=["GENERAL"], reply="It depends on the plan."))
    res = run(world, engine, "no wait, first tell me what that report would involve for me please")
    assert res.reply == "It depends on the plan."
    assert not any("missed a no" in w for w in res.warnings)


def test_restating_a_queued_request_while_saying_yes_does_not_cancel_the_confirmation(world):
    engine = ScriptedEngine([
        coord(intents=["FRAUD", "CARD_BLOCK"], verification=verify_details()),
        block_with_reason(world, "OTHER"),
        coord(intents=["FRAUD"], confirmation="yes")])               # FRAUD is queued, not new
    run(world, engine, "my card is stolen and there are spends I did not make, it ends 4242")
    res = run(world, engine, "yes")
    assert requests_of("CARD_BLOCK") == 1 and res.reply.startswith("Done.")


def test_restating_a_queued_request_does_not_pull_it_ahead_of_the_open_task(world):
    engine = ScriptedEngine([
        coord(intents=["FRAUD", "CARD_BLOCK"], verification=verify_details()),
        spec("card_specialist", done("NEED_INFO", "Which card is it?")),
        coord(intents=["FRAUD"])])                                   # a restated, queued request
    run(world, engine, "my card is stolen and there are spends I did not make, it ends 4242")
    engine.add(spec("card_specialist", ("tool", "list_cards", {"account_id": world.acc}),
                    done("NEED_INFO", "Still the card?")))
    res = run(world, engine, "the Visa one")
    assert res.agent == "card_specialist" and res.reply == "Still the card?"


def test_a_genuinely_new_request_while_an_offer_waits_moves_on(world):
    engine = stolen_block_with_two_offers(world)
    engine.add(coord(intents=["OUTSTANDING_BALANCE"]), spec("query_specialist", done("DONE", "You owe nothing.")))
    res = run(world, engine, "what do I owe this month")
    assert session_row(world.sid).active_task.get("offer") is None
    assert "Card replacement" not in res.reply and "Fraud" not in res.reply


# ---- fail closed: a code without a pinned spec never reaches a specialist ------------------
def test_a_code_without_a_pinned_spec_is_refused_and_no_specialist_runs(world, monkeypatch):
    from agents.harness import orchestrator

    real = orchestrator.supported_codes
    monkeypatch.setattr(orchestrator, "supported_codes",
                        lambda s, agent: set() if agent == "credit_specialist" else real(s, agent))
    engine = ScriptedEngine([coord(intents=["LIMIT_INCREASE"], verification=verify_details())])
    res = run(world, engine, f"raise my limit, born {DOB}, mobile ends {MOBILE_LAST4}")
    assert res.reply == say("NOT_YET", "en-IN") and res.state == "LISTENING"
    assert not [r for r in engine.requests if r["role"] == "specialist"]
    assert tool_calls(world.sid, "log_service_request") == []


def test_the_coordinator_is_not_offered_codes_that_have_no_pinned_spec(world, monkeypatch, session):
    from sqlalchemy import select as _select

    from cms.models import VoiceAgent
    from cms.services import prompt_manager as pm

    real = pm.supported_codes
    monkeypatch.setattr(pm, "supported_codes",
                        lambda s, agent: set() if agent == "credit_specialist" else real(s, agent))
    direction = session.scalar(_select(VoiceAgent.direction).where(VoiceAgent.agent_code == "coordinator"))
    table = pm.routing_table(session, direction, "coordinator")
    assert "credit_specialist" not in table and "CARD_BLOCK" in table["card_specialist"]


def test_card_digits_never_verify_a_caller_reporting_a_lost_card(world):
    """PD-02 lets the card's last four digits identify a caller, but whoever finds a lost card can
    read them out: for a lost or stolen card they verify no one (date of birth or father's name do)."""
    engine = ScriptedEngine([coord(intents=["CARD_BLOCK"], verification={"card_last4": "4242"})])
    res = run(world, engine, "I lost my card, it ends 4242")
    assert res.state == "VERIFYING" and session_row(world.sid).verified_at is None
    assert tool_calls(world.sid, "verify_caller") == [] and tool_calls(world.sid, "list_cards") == []


def test_a_yes_that_names_the_group_lead_is_not_a_new_request(world):
    """The coordinator names a route group's lead (CHANNEL_LIMIT_UPDATE) while the specialist raised
    the member (CHANNEL_LIMIT_SET); a yes that restates the lead must confirm, not start over."""
    engine = ScriptedEngine([
        coord(intents=["CHANNEL_LIMIT_UPDATE"], verification=verify_details()),
        spec("card_specialist",
             ("tool", "log_service_request", {
                 "account_id": world.acc, "service_request_code": "CHANNEL_LIMIT_SET", "reason": "limits",
                 "parameters_json": json.dumps({"channel": "ONLINE", "per_transaction_paise": 2500000,
                                                "daily_paise": 5000000})}),
             done("NEEDS_CONFIRMATION", "x")),
        coord(intents=["CHANNEL_LIMIT_UPDATE"], confirmation="yes")])
    run(world, engine, "set my online limit to 25000 and 50000")
    res = run(world, engine, "yes")
    assert "Channel limit" in res.reply and res.state == "LISTENING"
    assert [c for c in engine.calls if c[0] == "specialist"] == [("specialist", "card_specialist")]
