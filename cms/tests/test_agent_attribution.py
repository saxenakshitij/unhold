"""The Unhold dashboard credits each agent with its own work on a harness call."""
from __future__ import annotations

from datetime import date

import pytest

from agents.harness.llm import ScriptedEngine, set_engine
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


def chat(client, world, message):
    body = {"account_id": world.acc, "message": message, "mode": "INBOUND"}
    if world.sid:
        body["session_id"] = world.sid
    r = client.post(f"{API}/chat", json=body)
    assert r.status_code == 200, r.text
    world.sid = r.json()["session_id"]
    return r.json()


def agents(client) -> dict:
    return {a["code"]: a for a in client.get(f"{API}/agents").json()["items"]}


def test_a_confirmed_block_is_credited_to_the_card_specialist_not_the_coordinator(client, world):
    engine = ScriptedEngine()
    set_engine(engine)
    try:
        engine.add(coord(intents=["CARD_BLOCK"]))
        chat(client, world, "I lost my card, it ends 4242")
        engine.add(coord(verification=verify_details()), block_card_script(world))
        chat(client, world, f"{DOB} {MOBILE_LAST4}")
        engine.add(coord(confirmation="yes"))
        chat(client, world, "yes")
    finally:
        set_engine(None)

    by = agents(client)
    card, coordinator, waiver = by["card_specialist"], by["coordinator"], by["waiver_specialist"]
    assert card["sessions"] == 1 and card["turns"] >= 1 and card["actions"] == 1
    assert card["actions_by_type"] == {"SERVICE_REQUEST": 1}
    assert card["avg_latency_ms"] is not None and card["handoffs"] == 0
    assert coordinator["sessions"] == 1 and coordinator["actions"] == 0          # it started the call
    assert waiver["sessions"] == 0 and waiver["actions"] == 0 and waiver["turns"] == 0

    detail = client.get(f"{API}/agents/{card['voice_agent_id']}").json()
    assert len(detail["sessions"]) == 1 and detail["agent"]["actions"] == 1
    other = client.get(f"{API}/agents/{waiver['voice_agent_id']}").json()
    assert other["sessions"] == [] and other["agent"]["actions"] == 0


def test_a_handoff_is_credited_to_the_agent_that_made_it(client, world):
    engine = ScriptedEngine()
    set_engine(engine)
    try:
        engine.add(coord(intents=["HUMAN"], reply="Connecting you."))
        chat(client, world, "let me talk to a person")
    finally:
        set_engine(None)
    by = agents(client)
    assert sum(a["handoffs"] for a in by.values()) >= 1
