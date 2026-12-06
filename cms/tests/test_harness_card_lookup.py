"""The harness finds the card itself when the caller has said its last four digits.

It goes through the same tool checkpoint the specialist uses, hands the result to the
specialist, asks when it cannot decide, and never picks a card on its own.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from agents.harness import locale
from agents.harness.llm import ScriptedEngine
from agents.harness.phrases import say
from cms.core.db import session_scope
from cms.core.ids import new
from cms.models import AccountFormFactor, Card
from cms.seed import seed_voice_platform
from cms.tests.harness_support import (DOB, MOBILE_LAST4, World, coord, done, run, session_row, spec,
                                       tool_calls, turns, verify_details)


@pytest.fixture()
def world(session, account):
    account["customer"].customer_dob = date(1990, 4, 12)
    seed_voice_platform(session)
    session.commit()
    return World(acc=account["account"].account_id, customer=account["customer"].customer_id,
                 card_id=account["card"].card_id)


def add_card(account_id: str, last4: str, network: str = "MASTERCARD") -> str:
    with session_scope() as db:
        card = Card(card_id=new("card"), account_id=account_id, program_id=db.get(
            Card, db.query(Card.card_id).filter(Card.account_id == account_id).first()[0]).program_id,
            card_network=network, card_category="VIRTUAL", card_status="ACTIVATED",
            card_last_four_digits=last4, card_expiry_date=date(2031, 6, 30), card_customer_name="TEST USER")
        db.add(card)
        db.add(AccountFormFactor(account_form_factor_id=new("form_factor"), account_id=account_id,
                                 account_form_factor_type="CARD", account_form_factor_entity_id=card.card_id))
        return card.card_id


def block_script(world: World, card_id: str | None = None, *, look_first: bool = False):
    steps = []
    if look_first:
        steps.append(("tool", "list_cards", {"account_id": world.acc}))
    steps += [("tool", "log_service_request", {
        "account_id": world.acc, "service_request_code": "CARD_BLOCK", "reason": "lost",
        "parameters_json": json.dumps({"card_id": card_id or world.card_id, "reason_code": "OTHER"})}),
        done("NEEDS_CONFIRMATION", "x")]
    return spec("card_specialist", *steps)


def specialist_inputs(engine: ScriptedEngine) -> list[str]:
    return [r["user"] for r in engine.requests if r["role"] == "specialist"]


def lookups(sid: str):
    return tool_calls(sid, "list_cards")


# ---- the card is found by the system --------------------------------------------------
def test_digits_said_before_verifying_are_looked_up_and_given_to_the_specialist(world):
    engine = ScriptedEngine([coord(intents=["CARD_BLOCK"]), coord(verification=verify_details()),
                             block_script(world)])
    run(world, engine, "I lost my card, it ends 4242")
    res = run(world, engine, f"my date of birth is {DOB} and my mobile ends {MOBILE_LAST4}")
    assert res.state == "CONFIRMING" and res.agent == "card_specialist"
    found = lookups(world.sid)
    assert len(found) == 1 and found[0].status == "OK" and found[0].arguments["last4"] == "4242"
    assert found[0].agent_code == "card_specialist"                # the checkpoint, as the specialist
    text = specialist_inputs(engine)[0]
    assert f"card_id={world.card_id}" in text and "ending 4242" in text
    assert "Do not call list_cards and do not ask which card" in text
    assert DOB not in text and MOBILE_LAST4 not in text and "1990" not in text


def test_a_specialist_that_is_told_the_card_is_not_asked_a_redundant_question(world):
    engine = ScriptedEngine([coord(intents=["CARD_BLOCK"]), coord(verification=verify_details()),
                             block_script(world)])
    run(world, engine, "I lost my card, it ends 4242")
    res = run(world, engine, f"{DOB} {MOBILE_LAST4}")
    assert res.state == "CONFIRMING"
    assert [c.tool_name for c in tool_calls(world.sid)].count("list_cards") == 1   # only the system's
    assert session_row(world.sid).active_task["task"]["card"]["card_id"] == world.card_id


def test_digits_said_in_the_same_sentence_as_the_verification_details_still_count(world):
    engine = ScriptedEngine([coord(intents=["CARD_BLOCK"], verification=verify_details()),
                             block_script(world)])
    res = run(world, engine, f"I lost my card ending 4242, born {DOB}, mobile ends {MOBILE_LAST4}")
    assert res.state == "CONFIRMING" and lookups(world.sid)[0].arguments["last4"] == "4242"
    assert "[caller gave verification details]" in [t.text for t in turns(world.sid)]


def test_digits_spoken_as_verification_are_never_a_lookup_key(world):
    other = add_card(world.acc, MOBILE_LAST4)                        # a card that ends like the mobile
    engine = ScriptedEngine([coord(intents=["CARD_BLOCK"], verification=verify_details()),
                             block_script(world)])
    res = run(world, engine, f"block my card ending 4242, my mobile ends {MOBILE_LAST4}")
    assert [c.arguments["last4"] for c in lookups(world.sid)] == ["4242"]
    assert session_row(world.sid).active_task["task"]["card"]["card_id"] != other and res.state == "CONFIRMING"


def test_digits_said_after_verifying_are_found_and_the_caller_is_asked_for_them_first(world):
    engine = ScriptedEngine([coord(intents=["CARD_BLOCK"]), coord(verification=verify_details()),
                             coord(intents=[]), block_script(world)])
    run(world, engine, "I lost my card")
    asked = run(world, engine, f"{DOB} {MOBILE_LAST4}")
    assert asked.reply == say("VERIFIED", "en-IN") + " " + say("ASK_CARD_DIGITS", "en-IN")
    assert specialist_inputs(engine) == [] and lookups(world.sid) == []     # nothing run, nothing looked up
    res = run(world, engine, "it ends 4242")
    assert res.state == "CONFIRMING" and len(lookups(world.sid)) == 1
    assert f"card_id={world.card_id}" in specialist_inputs(engine)[0]


@pytest.mark.parametrize("lang", ["hi-IN", "hinglish"])
def test_the_question_for_the_digits_is_asked_in_the_callers_language(world, lang):
    engine = ScriptedEngine([coord(lang=lang, intents=["CARD_BLOCK"]),
                             coord(lang=lang, verification=verify_details())])
    run(world, engine, "mera card kho gaya")
    res = run(world, engine, f"{DOB} {MOBILE_LAST4}")
    assert res.reply.endswith(say("ASK_CARD_DIGITS", lang)) and res.state == "SPECIALIST_ACTIVE"


def test_a_caller_who_does_not_know_the_digits_is_asked_once_then_the_specialist_lists_the_cards(world):
    engine = ScriptedEngine([
        coord(intents=["CARD_BLOCK"]), coord(verification=verify_details()), coord(intents=[]),
        spec("card_specialist", ("tool", "list_cards", {"account_id": world.acc}),
             done("NEED_INFO", "Which card is it?"))])
    run(world, engine, "I lost my card")
    run(world, engine, f"{DOB} {MOBILE_LAST4}")
    res = run(world, engine, "I don't remember the digits")
    assert res.reply == "Which card is it?" and res.state == "SPECIALIST_ACTIVE"
    assert "does not know the card's digits" in specialist_inputs(engine)[0]


# ---- no match, several, failure -------------------------------------------------------------
@pytest.mark.parametrize("lang", ["en-IN", "hi-IN", "hinglish"])
def test_no_matching_card_is_said_and_nothing_is_guessed(world, lang):
    engine = ScriptedEngine([coord(lang=lang, intents=["CARD_BLOCK"]),
                             coord(lang=lang, verification=verify_details())])
    run(world, engine, "block my wife's card, it ends 1111")
    res = run(world, engine, f"{DOB} {MOBILE_LAST4}")
    assert res.reply.endswith(say("CARD_NO_MATCH", lang, last4=locale.digits("1111", lang)))
    assert specialist_inputs(engine) == [] and not tool_calls(world.sid, "log_service_request")
    assert session_row(world.sid).active_task["task"].get("card") is None


def test_a_correction_replaces_the_digits_that_matched_nothing(world):
    engine = ScriptedEngine([coord(intents=["CARD_BLOCK"]), coord(verification=verify_details()),
                             coord(intents=[]), block_script(world)])
    run(world, engine, "block my card, it ends 1111")
    run(world, engine, f"{DOB} {MOBILE_LAST4}")
    res = run(world, engine, "sorry, it ends 4242")
    assert res.state == "CONFIRMING" and f"card_id={world.card_id}" in specialist_inputs(engine)[0]


def test_two_cards_with_the_same_digits_are_listed_and_none_is_chosen(world):
    other = add_card(world.acc, "4242")
    engine = ScriptedEngine([coord(intents=["CARD_BLOCK"]), coord(verification=verify_details())])
    run(world, engine, "block my card, it ends 4242")
    res = run(world, engine, f"{DOB} {MOBILE_LAST4}")
    assert res.reply.count("4 2 4 2") == 2 and "Mastercard" in res.reply and " or " in res.reply
    assert "expiring 06/31" in res.reply
    assert specialist_inputs(engine) == []
    assert session_row(world.sid).active_task["task"].get("card") is None
    assert other != world.card_id


def test_devanagari_digits_and_a_year_are_read_correctly(world):
    engine = ScriptedEngine([coord(intents=["CARD_BLOCK"]), coord(verification=verify_details()),
                             block_script(world)])
    run(world, engine, "मेरा कार्ड खो गया, आखिरी चार अंक ४२४२, 2019 में मिला था")
    res = run(world, engine, f"{DOB} {MOBILE_LAST4}")
    assert [c.arguments["last4"] for c in lookups(world.sid)] == ["4242"] and res.state == "CONFIRMING"


def test_a_failed_lookup_falls_back_to_the_specialist_and_is_recorded(world, monkeypatch):
    from agents.gateway import DEFAULT_GATEWAY
    from cms.core.errors import IllegalState

    real = DEFAULT_GATEWAY.list_cards
    calls = {"n": 0}

    def flaky(account_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise IllegalState("database unavailable", code="DB_DOWN")
        return real(account_id)

    monkeypatch.setattr(DEFAULT_GATEWAY, "list_cards", flaky)
    engine = ScriptedEngine([coord(intents=["CARD_BLOCK"]), coord(verification=verify_details()),
                             block_script(world, look_first=True)])
    run(world, engine, "I lost my card, it ends 4242")
    res = run(world, engine, f"{DOB} {MOBILE_LAST4}")
    assert res.state == "CONFIRMING" and any("card lookup failed" in w for w in res.warnings)
    assert "The system's card lookup failed" in specialist_inputs(engine)[0]
    statuses = [c.status for c in lookups(world.sid)]
    assert statuses[0] in ("ERROR", "TIMEOUT") and statuses[-1] == "OK"       # traced, then the specialist's own


# ---- scoping and controls ---------------------------------------------------------------------
def test_a_card_on_another_account_is_never_found(world, session):
    from agents.evals.cases import Persona
    from agents.evals.world import make_world

    session.commit()
    stranger = make_world(Persona(card_last4="7777"))
    engine = ScriptedEngine([coord(intents=["CARD_BLOCK"]), coord(verification=verify_details())])
    run(world, engine, "block my card, it ends 7777")
    res = run(world, engine, f"{DOB} {MOBILE_LAST4}")
    assert res.reply.endswith(say("CARD_NO_MATCH", "en-IN", last4=locale.digits("7777")))
    assert all(stranger.card_id not in json.dumps(c.result) for c in lookups(world.sid))


def test_the_lookup_is_refused_without_verification_and_only_runs_for_a_request_that_needs_a_card(world):
    engine = ScriptedEngine([coord(intents=["CARD_BLOCK"])])
    run(world, engine, "I lost my card, it ends 4242")              # not verified: nothing is looked up
    assert lookups(world.sid) == []
    other = ScriptedEngine([coord(intents=["DOMESTIC_INTL_USAGE"], verification=verify_details()),
                            spec("card_specialist", ("tool", "log_service_request", {
                                "account_id": world.acc, "service_request_code": "DOMESTIC_INTL_USAGE",
                                "reason": "travel", "parameters_json": json.dumps(
                                    {"scope": "INTERNATIONAL", "enabled": True})}),
                                 done("NEEDS_CONFIRMATION", "x"))])
    res = run(world, other, "switch on international use, my card ends 4242", new_session=True)
    assert res.state == "CONFIRMING" and lookups(world.sid) == []        # the card is optional there


def test_a_replacement_offered_after_a_block_keeps_the_card_and_is_not_asked_again(world):
    engine = ScriptedEngine([
        coord(intents=["CARD_BLOCK"]), coord(verification=verify_details()),
        spec("card_specialist", ("tool", "log_service_request", {
            "account_id": world.acc, "service_request_code": "CARD_BLOCK", "reason": "lost",
            "parameters_json": json.dumps({"card_id": world.card_id, "reason_code": "LOST"})}),
             done("NEEDS_CONFIRMATION", "x")),
        coord(confirmation="yes"), coord(confirmation="yes"),
        spec("card_specialist", ("tool", "log_service_request", {
            "account_id": world.acc, "service_request_code": "CARD_REPLACEMENT", "reason": "lost",
            "parameters_json": json.dumps({"card_id": world.card_id})}),
             done("NEEDS_CONFIRMATION", "x"))])
    run(world, engine, "I lost my card, it ends 4242")
    run(world, engine, f"{DOB} {MOBILE_LAST4}")
    offered = run(world, engine, "yes")
    assert "Card replacement" in offered.reply
    res = run(world, engine, "yes please")
    assert res.state == "CONFIRMING" and "card_id=" in specialist_inputs(engine)[1]
    assert len(lookups(world.sid)) == 1                              # looked up once for both


# ---- what live runs showed a model does -----------------------------------------------------------
def test_a_model_that_fills_the_card_digits_into_the_verification_does_not_hide_the_card(world):
    """In a live run the coordinator copied the card's digits from the earlier turn into
    card_last4 while the caller only said their mobile; the card was then 'verification' and
    the caller was asked for the digits again."""
    engine = ScriptedEngine([coord(intents=["CARD_BLOCK"]),
                             coord(verification={"dob": "1990-04-12", "mobile_last4": MOBILE_LAST4,
                                                 "card_last4": "4242"}),
                             block_script(world)])
    run(world, engine, "I lost my card, it ends 4242")
    res = run(world, engine, f"my date of birth is {DOB} and my mobile ends {MOBILE_LAST4}")
    assert res.state == "CONFIRMING" and lookups(world.sid)[0].arguments["last4"] == "4242"


def test_digits_alone_in_a_request_are_not_verification_and_the_card_is_kept(world):
    """Live defect (Hindi): the coordinator labelled "card ending 4242", said with no date of
    birth, as card_last4 verification. The sentence was then redacted, the digits were lost, and the
    caller was asked for them again after verifying. Digits without a date of birth are the card."""
    engine = ScriptedEngine([coord(intents=["CARD_BLOCK"], verification={"card_last4": "4242"}),
                             coord(verification=verify_details()), block_script(world)])
    first = run(world, engine, "I lost my card, it ends 4242")
    assert first.state == "VERIFYING"
    assert "I lost my card, it ends 4242" in [t.text for t in turns(world.sid)]    # not redacted
    res = run(world, engine, f"my date of birth is {DOB} and my mobile ends {MOBILE_LAST4}")
    assert res.state == "CONFIRMING" and lookups(world.sid)[0].arguments["last4"] == "4242"


def _blocked_with_replacement_offered(world):
    engine = ScriptedEngine([
        coord(intents=["CARD_BLOCK"]), coord(verification=verify_details()),
        spec("card_specialist", ("tool", "log_service_request", {
            "account_id": world.acc, "service_request_code": "CARD_BLOCK", "reason": "lost",
            "parameters_json": json.dumps({"card_id": world.card_id, "reason_code": "LOST"})}),
             done("NEEDS_CONFIRMATION", "x")),
        coord(confirmation="yes")])
    run(world, engine, "I lost my card, it ends 4242")
    run(world, engine, f"{DOB} {MOBILE_LAST4}")
    offered = run(world, engine, "yes")
    assert "Card replacement" in offered.reply
    return engine


def test_accepting_an_offer_by_naming_it_keeps_the_card_and_asks_nothing_more(world):
    engine = _blocked_with_replacement_offered(world)
    engine.add(coord(intents=["CARD_REPLACEMENT"], confirmation="yes"),
               spec("card_specialist", ("tool", "log_service_request", {
                   "account_id": world.acc, "service_request_code": "CARD_REPLACEMENT", "reason": "lost",
                   "parameters_json": json.dumps({"card_id": world.card_id})}),
                    done("NEEDS_CONFIRMATION", "x")))
    res = run(world, engine, "yes please")
    assert res.state == "CONFIRMING" and "card_id=" in specialist_inputs(engine)[1]
    assert session_row(world.sid).pending_intents == []


def test_naming_the_offer_while_saying_no_declines_it(world):
    engine = _blocked_with_replacement_offered(world)
    engine.add(coord(intents=["CARD_REPLACEMENT"], confirmation="no"))
    res = run(world, engine, "no, I do not want a replacement")
    assert res.reply == say("OK_ANYTHING_ELSE", "en-IN") and specialist_inputs(engine)[1:] == []


# ---- B: an on/off the caller never said is never invented -----------------------------------------
def _update_call(world, enabled=True):
    return ("tool", "log_service_request", {
        "account_id": world.acc, "service_request_code": "CHANNEL_LIMIT_UPDATE", "reason": "limit",
        "parameters_json": json.dumps({"channel": "ONLINE", "enabled": enabled,
                                       "per_transaction_paise": 2500000, "daily_paise": 5000000})})


def _set_call(world):
    return ("tool", "log_service_request", {
        "account_id": world.acc, "service_request_code": "CHANNEL_LIMIT_SET", "reason": "limit",
        "parameters_json": json.dumps({"channel": "ONLINE", "per_transaction_paise": 2500000,
                                       "daily_paise": 5000000})})


def test_set_my_limit_is_never_turned_into_an_update_with_an_invented_on_off(world):
    """The live failure: 'set my online limit' became CHANNEL_LIMIT_UPDATE with enabled true."""
    engine = ScriptedEngine([
        coord(intents=["CHANNEL_LIMIT_UPDATE"]), coord(verification=verify_details()),
        spec("card_specialist", _update_call(world), _set_call(world), done("NEEDS_CONFIRMATION", "x"))])
    run(world, engine, "Set my online limit to 25,000 per transaction and 50,000 a day")
    res = run(world, engine, f"{DOB} {MOBILE_LAST4}")
    calls = tool_calls(world.sid, "log_service_request")
    assert [c.status for c in calls] == ["ERROR", "NEEDS_CONFIRMATION"]
    assert calls[0].error_code == "NOT_STATED"
    assert "use CHANNEL_LIMIT_SET" in json.dumps(calls[0].result)           # told what to do instead
    assert res.state == "CONFIRMING" and "limit" in res.reply.lower()
    assert "switch" not in res.reply.lower()                                 # no on/off in the read-back


def test_an_update_that_the_caller_did_ask_to_switch_goes_through(world):
    engine = ScriptedEngine([
        coord(intents=["CHANNEL_LIMIT_UPDATE"]), coord(verification=verify_details()),
        spec("card_specialist", _update_call(world), done("NEEDS_CONFIRMATION", "x"))])
    run(world, engine, "Switch online payments on and limit them to 25,000 per transaction and 50,000 a day")
    res = run(world, engine, f"{DOB} {MOBILE_LAST4}")
    assert [c.status for c in tool_calls(world.sid, "log_service_request")] == ["NEEDS_CONFIRMATION"]
    assert res.state == "CONFIRMING" and "switch online payments on" in res.reply


@pytest.mark.parametrize("code,intent,params,said", [
    ("CHANNEL_LIMIT_TOGGLE", "CHANNEL_LIMIT_TOGGLE", {"channel": "ONLINE", "enabled": False},
     "I have a problem with my online payments"),
    ("UPI_HANDLE_TOGGLE", "UPI_HANDLE_TOGGLE", {"enabled": True}, "UPI is giving me trouble")])
def test_a_toggle_the_caller_never_asked_for_is_refused_and_the_specialist_asks(world, code, intent, params, said):
    engine = ScriptedEngine([
        coord(intents=[intent]), coord(verification=verify_details()),
        spec("card_specialist", ("tool", "log_service_request", {
            "account_id": world.acc, "service_request_code": code, "reason": "x",
            "parameters_json": json.dumps(params)}),
             done("NEED_INFO", "Do you want it switched on or off?"))])
    run(world, engine, said)
    res = run(world, engine, f"{DOB} {MOBILE_LAST4}")
    calls = tool_calls(world.sid, "log_service_request")
    assert calls[0].error_code == "NOT_STATED" and res.reply.endswith("switched on or off?")
    assert world_requests(world) == 0


def world_requests(world) -> int:
    from cms.models import ServiceRequest

    with session_scope() as db:
        return db.query(ServiceRequest).filter(ServiceRequest.account_id == world.acc).count()
