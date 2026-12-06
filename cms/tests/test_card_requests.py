"""The card codes: early validation, the read-back of every card spec, and execution fixes."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agents.evals.cases import Persona
from agents.evals.world import make_world
from agents.harness import readback
from cms.core.db import session_scope
from cms.core.errors import ApiError
from cms.domain import request_specs as rs
from cms.models import Card
from cms.services.service_requests import ServiceRequestService

CARD_CODES = sorted(c for c, s in rs.owners().items() if s.agent_id == "card_specialist")


def validate(world, code, params):
    with session_scope() as db:
        return ServiceRequestService(db).validate(world.account_id, code, params)


def test_every_card_code_has_a_spec_a_valid_example_and_a_journey():
    from cms.domain import journeys

    ids = set(journeys.load("card_specialist"))
    served = set()
    for code in CARD_CODES:
        spec = rs.get(code)
        assert spec is not None and spec.get("examples", {}).get("valid"), code
        assert set(spec["journeys"]) <= ids, (code, spec["journeys"])
        served |= set(spec["journeys"])
    assert served == ids, f"journeys no spec serves: {ids - served}"


@pytest.mark.parametrize("code", CARD_CODES)
@pytest.mark.parametrize("lang", ["en-IN", "hi-IN", "hinglish"])
def test_the_read_back_of_every_card_request_is_complete_in_every_language(db_ready, code, lang):
    spec = rs.get(code)
    example = spec["examples"]["valid"][0]
    world = make_world(Persona(), example.get("setup"))
    params = {k: (world.card_id if v == "{card_id}" else v) for k, v in example["parameters"].items()}
    exec_args = {"account_id": world.account_id, "service_request_code": code, "reason": "test",
                 "parameters_json": json.dumps(params)}
    confirmation = SimpleNamespace(exec_args=exec_args, tool_name="log_service_request")
    with session_scope() as db:
        if code in ("SUPPLEMENTARY_CARD", "ADDON_CARD"):
            # the program policy refuses a brand-new account: nobody is asked to agree to it
            with pytest.raises(readback.NoReadBack, match="not allowed"):
                readback.build(db, confirmation, lang)
            return
        text = readback.build(db, confirmation, lang)
    assert text.strip() and "{" not in text and "}" not in text, text
    if "effect" in spec["confirmation"]["args"]:
        assert text.count(".") + text.count("।") >= 2                  # the read-back and its effect
    assert text.rstrip().endswith(("?", "？"))


def test_the_effect_in_the_read_back_follows_the_real_workflow(db_ready):
    def build(code, params, lang="en-IN", setup=None):
        world = make_world(Persona(), setup)
        params = {k: (world.card_id if v == "{card_id}" else v) for k, v in params.items()}
        conf = SimpleNamespace(tool_name="log_service_request", exec_args={
            "account_id": world.account_id, "service_request_code": code, "reason": "t",
            "parameters_json": json.dumps(params)})
        with session_scope() as db:
            return readback.build(db, conf, lang)

    assert "takes effect straight away" in build("CARD_BLOCK", {"card_id": "{card_id}"})
    replacement = build("CARD_REPLACEMENT", {"card_id": "{card_id}"})
    assert "needs approval from our team, usually within 2 days" in replacement
    perm = build("PERM_CARD_BLOCK_UNBLOCK", {"card_id": "{card_id}", "action": "BLOCK"})
    assert "cannot be undone" in perm and "usually within 4 hours" in perm
    assert "2 दिन" in build("CARD_REPLACEMENT", {"card_id": "{card_id}"}, "hi-IN")
    assert "2 din" in build("CARD_REPLACEMENT", {"card_id": "{card_id}"}, "hinglish")
    # a channel toggle never claims an effect: the system reports the real status afterwards
    toggle = build("CHANNEL_LIMIT_TOGGLE", {"channel": "ONLINE", "enabled": False})
    assert "switch online payments off" in toggle and "effect" not in toggle


def test_the_variant_is_chosen_by_what_the_caller_asked_for(db_ready):
    def build(code, params, setup=None):
        world = make_world(Persona(), setup)
        params = {k: (world.card_id if v == "{card_id}" else v) for k, v in params.items()}
        conf = SimpleNamespace(tool_name="log_service_request", exec_args={
            "account_id": world.account_id, "service_request_code": code, "reason": "t",
            "parameters_json": json.dumps(params)})
        with session_scope() as db:
            return readback.build(db, conf, "en-IN")

    assert build("TEMP_CARD_BLOCK_UNBLOCK", {"card_id": "{card_id}", "action": "BLOCK"}).startswith("I will pause")
    assert build("TEMP_CARD_BLOCK_UNBLOCK", {"card_id": "{card_id}", "action": "UNBLOCK"},
                 ["card_blocked"]).startswith("I will turn")
    assert "to the GOLD variant" in build("CARD_UPGRADE", {"card_id": "{card_id}", "target_variant": "GOLD"})
    assert "to the next variant" in build("CARD_UPGRADE", {"card_id": "{card_id}"})
    assert "limit to 25,000 rupees per transaction and 50,000 rupees a day" in build(
        "CHANNEL_LIMIT_SET", {"channel": "ONLINE", "per_transaction_paise": 2500000, "daily_paise": 5000000})
    assert "switch card machines on, with limits of 10,000 rupees per transaction and 20,000 rupees a day" in build(
        "CHANNEL_LIMIT_UPDATE", {"channel": "POS", "enabled": True,
                                 "per_transaction_paise": 1000000, "daily_paise": 2000000})
    assert "on all your usable cards" in build("DOMESTIC_INTL_USAGE", {"scope": "INTERNATIONAL", "enabled": True})


def test_a_read_back_missing_a_value_is_refused_not_guessed(db_ready):
    world = make_world(Persona())
    conf = SimpleNamespace(tool_name="log_service_request", exec_args={
        "account_id": world.account_id, "service_request_code": "CHANNEL_LIMIT_SET", "reason": "t",
        "parameters_json": json.dumps({"channel": "ONLINE", "per_transaction_paise": 100000})})
    with session_scope() as db, pytest.raises(readback.NoReadBack):
        readback.build(db, conf, "en-IN")


# ---- the API keeps its looser shapes; the voice path does not --------------------------------
def test_the_voice_path_refuses_what_could_never_run_but_the_api_route_is_unchanged(db_ready, client):
    world = make_world(Persona())
    with pytest.raises(ApiError) as exc:
        validate(world, "CARD_UNBLOCK", {"card_id": world.card_id})        # nothing to lift
    assert exc.value.code == "NO_ACTIVE_CARD_BLOCK"
    r = client.post(f"/api/cms/v1/accounts/{world.account_id}/service-requests", json={
        "catalogue_code": "CARD_UNBLOCK", "description": "legacy shape",
        "parameters": {"card_id": world.card_id}})
    assert r.status_code == 201                                              # the route is as before


def test_a_card_on_another_account_is_never_acted_on(db_ready):
    mine, other = make_world(Persona()), make_world(Persona())
    for code in ("CARD_BLOCK", "CARD_ACTIVATION", "CARD_PIN_RESET", "CARD_REPLACEMENT"):
        with pytest.raises(ApiError) as exc:
            validate(mine, code, {"card_id": other.card_id})
        assert exc.value.code in ("RESOURCE_NOT_FOUND", "NOT_FOUND", "CARD_NOT_FOUND") or exc.value.status_code == 404


def test_the_channel_limit_ordering_check_does_not_change_anything(db_ready):
    world = make_world(Persona())
    with pytest.raises(ApiError) as exc:
        validate(world, "CHANNEL_LIMIT_SET", {"channel": "POS", "per_transaction_paise": 900, "daily_paise": 100})
    assert exc.value.code == "CHANNEL_LIMIT_ORDERING"
    from cms.services.channel_limits import ChannelLimitService
    with session_scope() as db:
        before = [(r.channel, r.per_transaction_paise, r.daily_paise)
                  for r in ChannelLimitService(db).list(world.account_id)]
    validate(world, "CHANNEL_LIMIT_SET", {"channel": "POS", "per_transaction_paise": 100, "daily_paise": 200})
    with session_scope() as db:
        assert [(r.channel, r.per_transaction_paise, r.daily_paise)
                for r in ChannelLimitService(db).list(world.account_id)] == before


# ---- execution ----------------------------------------------------------------------------------
def test_an_approved_permanent_block_actually_blocks_the_card_for_good(db_ready):
    """The service asked for a block code that was never seeded under that name."""
    from cms.models import User

    world = make_world(Persona())
    with session_scope() as db:
        service = ServiceRequestService(db)
        request = service.create(account_id=world.account_id, catalogue_code="PERM_CARD_BLOCK_UNBLOCK",
                                 actor="maker.one", parameters={"card_id": world.card_id, "action": "BLOCK"})
        checker = db.query(User).filter(User.user_code != "maker.one").first()
        service.resolve(request.service_request_id, resolution="APPROVED",
                        actor_user_id=checker.user_id, reason="customer asked")
    with session_scope() as db:
        assert db.get(Card, world.card_id).card_status == "PERM_BLOCKED"


def test_a_policy_code_passed_as_a_fee_type_does_not_make_another_request_unconfigured(db_ready):
    """A live model passed SR_PERMISSIBLE_CARD_UPGRADE as fee_policy_code; the engine read it as a
    fee type and said no policy was configured."""
    from agents.gateway import DEFAULT_GATEWAY

    world = make_world(Persona())
    plain = DEFAULT_GATEWAY.evaluate_sr_policy(world.account_id, "CARD_UPGRADE")
    odd = DEFAULT_GATEWAY.evaluate_sr_policy(world.account_id, "CARD_UPGRADE",
                                             fee_policy_code="SR_PERMISSIBLE_CARD_UPGRADE")
    assert plain["permitted"] is True and odd["permitted"] is True
    assert odd["reason_code"] == plain["reason_code"]
    with session_scope() as db:
        from cms.services.voice_requests import VoiceRequestService

        pre = VoiceRequestService(db).preflight(
            account_id=world.account_id, code="CARD_UPGRADE", parameters={"card_id": world.card_id},
            fee_policy_code="SR_PERMISSIBLE_CARD_UPGRADE")
        assert pre["evaluation"]["permitted"] is True
