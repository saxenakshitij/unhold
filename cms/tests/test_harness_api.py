"""POST /unhold/chat with mode HARNESS, on a scripted model."""
from __future__ import annotations

from datetime import date

import pytest

from agents.harness import lease
from agents.harness.llm import ScriptedEngine, set_engine
from agents.harness.phrases import say
from cms.seed import seed_voice_platform
from cms.tests.harness_support import (DOB, MOBILE_LAST4, World, block_card_script, coord,
                                       verify_details)

API = "/api/cms/v1/unhold"


@pytest.fixture()
def world(session, account):
    account["customer"].customer_dob = date(1990, 4, 12)
    seed_voice_platform(session)
    session.commit()
    return World(acc=account["account"].account_id, customer=account["customer"].customer_id,
                 card_id=account["card"].card_id)


@pytest.fixture()
def engine():
    scripted = ScriptedEngine()
    set_engine(scripted)
    yield scripted
    set_engine(None)


def chat(client, world, message, **extra):
    body = {"account_id": world.acc, "message": message, "mode": "HARNESS", **extra}
    if world.sid:
        body["session_id"] = world.sid
    response = client.post(f"{API}/chat", json=body)
    if response.status_code == 200:
        world.sid = response.json()["session_id"]
    return response


def test_a_harness_turn_returns_the_legacy_keys_and_the_new_ones(client, world, engine):
    engine.add(coord(intents=["GREETING"], reply="Hello!", tokens=(400, 30)))
    r = chat(client, world, "hello")
    assert r.status_code == 200
    body = r.json()
    assert body["reply"] == "Hello!" and body["mode"] == "HARNESS" and body["engine"].startswith("harness:")
    assert {"session_id", "tool_traces", "logged_actions"} <= set(body)          # the legacy shape
    assert (body["state"], body["agent"], body["language"], body["route"]) == (
        "LISTENING", "coordinator", "en-IN", "self")
    assert body["usage"]["input_tokens"] == 400 and body["usage"]["cost_usd_micros"] > 0
    assert body["confirmation"] is None and body["warnings"] == []


def test_a_conversation_runs_through_the_api_to_a_confirmed_write(client, world, engine):
    engine.add(coord(intents=["CARD_BLOCK"]))
    first = chat(client, world, "I lost my card, it ends 4242").json()
    assert first["reply"] == say("ASK_VERIFY_LOST_CARD", "en-IN") and first["state"] == "VERIFYING"

    engine.add(coord(verification=verify_details()), block_card_script(world))
    second = chat(client, world, f"{DOB} {MOBILE_LAST4}").json()
    assert second["state"] == "CONFIRMING" and second["confirmation"]["confirmation_id"]
    assert second["agent"] == "card_specialist"
    assert any(t["tool"] == "list_cards" for t in second["tool_traces"])

    engine.add(coord(confirmation="yes"))
    third = chat(client, world, "yes").json()
    assert third["reply"].startswith("Done. Card block. Your request number is")
    assert third["state"] == "LISTENING"
    assert any(a["action_type"] == "SERVICE_REQUEST" for a in third["logged_actions"])
    assert all("1990" not in str(t) for t in third["tool_traces"])


def test_a_turn_during_another_turn_is_a_409(client, world, engine):
    engine.add(coord(intents=["GREETING"], reply="Hi"))
    chat(client, world, "hello")
    token, _ = lease.acquire(world.sid, 30)
    r = chat(client, world, "me too")
    assert r.status_code == 409 and r.json()["error"]["code"] == "TURN_IN_PROGRESS"
    lease.release(world.sid, token)
    engine.add(coord(intents=["GREETING"], reply="Hi again"))
    assert chat(client, world, "now").status_code == 200


def test_without_a_model_the_harness_says_so_with_a_503(client, world):
    set_engine(None)                                   # no scripted engine and no GEMINI_API_KEY
    r = chat(client, world, "hello")
    assert r.status_code == 503 and r.json()["error"]["code"] == "NO_MODEL_CONFIGURED"


def test_an_unknown_account_is_a_404_and_a_session_for_another_account_is_refused(client, world, engine):
    r = client.post(f"{API}/chat", json={"account_id": "acc_nope", "message": "hi", "mode": "HARNESS"})
    assert r.status_code == 404
    engine.add(coord(intents=["GREETING"], reply="Hi"))
    chat(client, world, "hello")
    other = client.get("/api/cms/v1/admin/accounts").json()["items"]
    foreign = next((a["account_id"] for a in other if a["account_id"] != world.acc), None)
    if foreign:
        r = client.post(f"{API}/chat", json={"account_id": foreign, "message": "hi",
                                              "mode": "HARNESS", "session_id": world.sid})
        assert r.status_code == 409 and r.json()["error"]["code"] == "ACCOUNT_MISMATCH"


def test_the_outbound_modes_are_unchanged(client, world, engine):
    r = client.post(f"{API}/chat", json={"account_id": world.acc, "mode": "PRE_DUE_REMINDER",
                                         "message": "What is my available limit?"})
    assert r.status_code == 200
    body = r.json()
    assert body["engine"] == "adk_local_policy_router" and "state" not in body
    assert engine.calls == []                                   # the harness engine was never used


def test_the_message_limit_still_applies(client, world, engine):
    r = chat(client, world, "x" * 2001)
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_FAILED"
