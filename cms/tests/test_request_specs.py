"""Request specifications: schema, agreement with the code they describe, publishing, pinning."""
from __future__ import annotations

import copy
import json

import pytest
import yaml
from sqlalchemy import select

from cms.domain import request_specs as rs
from cms.domain.catalogue import BY_CODE
from cms.models_agent import RequestSpec
from cms.seed import seed_voice_platform
from cms.services.agent_registry import drift_problems, sync_request_specs
from cms.services.agent_versions import AgentVersionService
from cms.services.prompt_manager import assemble


@pytest.fixture()
def specs_dir(tmp_path, monkeypatch):
    copy_dir = tmp_path / "requests"
    copy_dir.mkdir()
    for path in rs.SPECS_DIR.glob("*.yaml"):
        (copy_dir / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(rs, "SPECS_DIR", copy_dir)
    rs.reload()
    yield copy_dir
    monkeypatch.undo()
    rs.reload()


REAL_BLOCK = yaml.safe_load((rs.SPECS_DIR / "CARD_BLOCK.yaml").read_text(encoding="utf-8"))


def block_spec() -> dict:
    """The shipped CARD_BLOCK spec, whatever a test has done to its working copy."""
    return copy.deepcopy(REAL_BLOCK)


# ---- schema ------------------------------------------------------------------
def test_every_shipped_spec_is_valid_and_agrees_with_the_code():
    assert rs.problems() == []
    assert set(rs.load_all()) <= set(BY_CODE)


def test_the_schema_is_itself_valid_json_schema():
    from jsonschema import Draft202012Validator

    Draft202012Validator.check_schema(json.loads(rs.SCHEMA_PATH.read_text(encoding="utf-8")))


@pytest.mark.parametrize("mutate,expected", [
    (lambda d: d.pop("workflow"), "workflow"),
    (lambda d: d.update(kind="request", confirmation=None) or d.pop("confirmation"), "confirmation"),
    (lambda d: d["required"][0].update(source="somewhere"), "source"),
    (lambda d: d["required"][0].update(type="enum"), "values"),
    (lambda d: d["decision_rules"][0].update(then="shrug"), "then"),
    (lambda d: d.update(surprise=1), "surprise"),
    (lambda d: d["workflow"][0].update(step="Bad Step"), "step"),
])
def test_the_schema_rejects_malformed_specs(mutate, expected):
    data = block_spec()
    mutate(data)
    assert any(expected in e for e in rs.schema_errors(data)), rs.schema_errors(data)


# ---- agreement with the code ----------------------------------------------------
def problems_for(specs_dir, mutate) -> list[str]:
    data = block_spec()
    mutate(data)
    (specs_dir / "CARD_BLOCK.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    rs.reload()
    return rs.problems()


def test_a_spec_that_drops_a_catalogue_parameter_is_reported(specs_dir):
    found = problems_for(specs_dir, lambda d: d["required"].pop(0))
    assert any("catalogue parameter card_id is not in required" in p for p in found)


def test_a_spec_cannot_rely_on_a_tool_its_agent_may_not_use(specs_dir):
    found = problems_for(specs_dir, lambda d: d["workflow"][0].update(tool="answer_customer_query"))
    assert any("may not use" in p for p in found)
    found = problems_for(specs_dir, lambda d: d["required"][0].update(source="tool:no_such_tool"))
    assert any("unknown tool no_such_tool" in p for p in found)


def test_unknown_policy_checks_outcomes_and_readbacks_are_reported(specs_dir):
    found = problems_for(specs_dir, lambda d: d["preconditions"].update(policy_checks=["made_up"]))
    assert any("unknown policy check made_up" in p for p in found)
    found = problems_for(specs_dir, lambda d: d["outcomes"].update(success="NO_SUCH_PHRASE"))
    assert any("unknown phrase NO_SUCH_PHRASE" in p for p in found)
    found = problems_for(specs_dir, lambda d: d["confirmation"].update(template="NO_SUCH_READBACK"))
    assert any("read-back NO_SUCH_READBACK missing in hi-IN" in p for p in found)
    found = problems_for(specs_dir, lambda d: d["confirmation"]["args"].update(extra={"field": "reason", "render": "text"}))
    assert any("uses ['card', 'effect'], spec gives ['card', 'effect', 'extra']" in p for p in found)


def test_a_spec_may_only_serve_journeys_that_exist(specs_dir):
    found = problems_for(specs_dir, lambda d: d.update(journeys=["card.invented_journey"]))
    assert any("journey card.invented_journey is not in specs/journeys/card_specialist.yaml" in p for p in found)


def test_a_file_must_be_named_for_its_code_and_match_the_catalogue_kind(specs_dir):
    found = problems_for(specs_dir, lambda d: d.update(kind="complaint"))
    assert any("catalogue says REQUEST" in p for p in found)
    (specs_dir / "CARD_UNBLOCK.yaml").write_text((specs_dir / "CARD_BLOCK.yaml").read_text(), encoding="utf-8")
    rs.reload()
    assert any("does not match the file name" in p for p in rs.problems())


def test_every_example_passes_or_fails_the_real_validation_as_stated(db_ready):
    """The spec guides; the service decides. If they ever disagree, the spec is the defect."""
    from agents.evals.cases import Persona
    from agents.evals.world import make_world
    from cms.core.db import session_scope
    from cms.core.errors import ApiError
    from cms.services.service_requests import ServiceRequestService

    def fill(params, world):
        known = {"card_id": world.card_id, **world.ids}
        return {k: (known.get(v[1:-1], v) if isinstance(v, str) and v.startswith("{") and v.endswith("}")
                    else v) for k, v in params.items()}

    def check(spec, example, expect_error):
        world = make_world(Persona(), example.get("setup"))
        with session_scope() as db:
            service = ServiceRequestService(db)
            params = fill(example["parameters"], world)
            if expect_error is None:
                service.validate(world.account_id, spec.code, params)
                return
            with pytest.raises(ApiError) as exc:
                service.validate(world.account_id, spec.code, params)
            assert exc.value.code == expect_error, (spec.code, exc.value.code, example)

    checked = 0
    for spec in rs.load_all().values():
        if spec.kind == "query":                 # a read: nothing to validate before it is raised
            continue
        examples = spec.get("examples") or {}
        assert examples.get("valid"), f"{spec.code} has no valid example"
        for example in examples["valid"]:
            check(spec, example, None)
            checked += 1
        for example in examples.get("invalid", []):
            check(spec, example, example["error"])
            checked += 1
    assert checked >= 30


# ---- publishing and pinning -----------------------------------------------------
def test_specs_are_published_once_per_content_hash(session, specs_dir):
    seed_voice_platform(session)
    rows = list(session.query(RequestSpec).all())
    assert len(rows) == len(rs.load_all()) and {r.status for r in rows} == {"ACTIVE"}
    assert sync_request_specs(session) == {"created": 0, "unchanged": len(rows), "retired": 0}

    data = block_spec()
    data["version"] = 2
    data["intent"] = "Stop a card from being used right away because it was lost or stolen."
    (specs_dir / "CARD_BLOCK.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    rs.reload()
    assert sync_request_specs(session) == {"created": 1, "unchanged": len(rows) - 1, "retired": 1}
    block = [r.status for r in session.query(RequestSpec).filter_by(code="CARD_BLOCK").all()]
    assert sorted(block) == ["ACTIVE", "RETIRED"]


def test_a_published_spec_cannot_be_edited(session):
    from cms.core.errors import IllegalState

    seed_voice_platform(session)
    row = session.query(RequestSpec).first()
    row.content = {"code": "CARD_BLOCK"}
    with pytest.raises(IllegalState) as exc:
        session.flush()
    assert exc.value.code == "SPEC_IMMUTABLE"
    session.rollback()


def test_a_version_pins_the_specs_of_the_codes_it_owns(session):
    seed_voice_platform(session)
    svc = AgentVersionService(session)
    card = svc.active("card_specialist")
    assert set(card.config["specs"]) == set(card.config["owns_codes"])           # every card code has a spec
    assert card.config["specs"]["CARD_BLOCK"] == rs.get("CARD_BLOCK").hash
    waiver = svc.active("waiver_specialist")
    assert set(waiver.config["specs"]) == set(waiver.config["owns_codes"]) == {"FEE_WAIVER", "INTEREST_WAIVER"}
    assert drift_problems(session) == []


def test_a_changed_or_unpinned_or_foreign_spec_blocks_a_version(session, specs_dir):
    seed_voice_platform(session)
    svc = AgentVersionService(session)
    config = dict(svc.active("card_specialist").config)

    unpinned = svc.create_draft("card_specialist", {**config, "specs": {}}, actor="maker", change_note="x")
    assert any("specification for CARD_BLOCK is not pinned" in p for p in svc.problems(unpinned))

    foreign = svc.create_draft("card_specialist", {**config, "specs": {**config["specs"], "FEE_WAIVER": "0" * 64}},
                               actor="maker", change_note="y")
    assert any("pinned but the agent does not own it" in p for p in svc.problems(foreign))

    data = block_spec()
    data["version"] = 2
    data["follow_up"] = "Changed after the version pinned it."
    (specs_dir / "CARD_BLOCK.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    rs.reload()
    stale = svc.create_draft("card_specialist", dict(config), actor="maker", change_note="z")
    assert any("changed since this version pinned it" in p for p in svc.problems(stale))
    assert any("request specs differ" in p for p in drift_problems(session))

    sync_request_specs(session)
    from cms.services import prompt_components as pc
    adopted = pc.draft_version_with_latest_components(session, "card_specialist", actor="maker",
                                                      change_note="adopt")
    assert adopted.config["specs"]["CARD_BLOCK"] == rs.get("CARD_BLOCK").hash
    assert svc.problems(adopted) == []


# ---- what the agent reads ---------------------------------------------------------
def test_a_specialist_sees_an_index_and_the_full_spec_of_the_request_in_hand(session, account):
    seed_voice_platform(session)
    session.commit()
    acc = account["account"].account_id
    plain = assemble(session, agent_code="card_specialist", account_id=acc)
    sections = dict(plain.sections)
    assert "CARD_BLOCK: Stop a card" in sections["YOUR REQUEST CODES"]
    assert "CARD_UNBLOCK: Lift a block" in sections["YOUR REQUEST CODES"]
    assert "FEE_WAIVER" not in sections["YOUR REQUEST CODES"]
    assert "THE REQUEST YOU ARE WORKING ON" not in sections

    focused = assemble(session, agent_code="card_specialist", account_id=acc, task_ref="CARD_BLOCK")
    body = dict(focused.sections)["THE REQUEST YOU ARE WORKING ON"]
    assert "Never ask for the full card number" in body and "reason_code" in body
    assert "Not your job" in body and "Your steps:" in body
    assert focused.manifest["specs"]["CARD_BLOCK"] == rs.get("CARD_BLOCK").hash
    assert focused.token_estimate <= focused.budget_tokens and focused.warnings == []
    assert focused.prompt_hash != plain.prompt_hash


def test_the_prompt_reads_the_pinned_spec_even_after_the_file_changes(session, account, specs_dir):
    seed_voice_platform(session)
    session.commit()
    before = assemble(session, agent_code="card_specialist", account_id=account["account"].account_id,
                      task_ref="CARD_BLOCK")
    data = block_spec()
    data["version"] = 2
    data["intent"] = "A completely different intent that has not been released yet."
    (specs_dir / "CARD_BLOCK.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    rs.reload()
    sync_request_specs(session)
    after = assemble(session, agent_code="card_specialist", account_id=account["account"].account_id,
                     task_ref="CARD_BLOCK")
    assert after.text == before.text and "completely different" not in after.text


def test_the_coverage_report_lists_codes_still_without_a_spec():
    missing = rs.coverage()
    assert "CARD_BLOCK" not in missing and "FEE_WAIVER" not in missing
    assert len(missing) == len(BY_CODE) - len(rs.load_all())


def test_route_hints_are_short_and_the_coordinator_keeps_headroom(session, account):
    """Hints go only on codes that could be confused with a neighbour. When the coordinator
    nears its budget, raise the budget on purpose (cms/services/prompt_components.py) instead
    of letting hints crowd the prompt."""
    for spec in rs.load_all().values():
        hint = spec.get("route_hint")
        assert hint is None or len(hint) <= 110, (spec.code, len(hint))
    seed_voice_platform(session)
    session.commit()
    out = assemble(session, agent_code="coordinator", account_id=account["account"].account_id)
    assert out.warnings == []
    assert out.token_estimate <= out.budget_tokens * 0.92, (out.token_estimate, out.budget_tokens)


# ---- route groups and the exact retry ---------------------------------------------------
def test_a_route_group_is_one_line_for_the_coordinator_and_all_members_for_the_specialist(session, account):
    from cms.models import VoiceAgent
    from cms.services import prompt_manager as pm

    seed_voice_platform(session)
    session.commit()
    assert set(rs.group_of("CHANNEL_LIMIT_SET")) == {"CHANNEL_LIMIT_SET", "CHANNEL_LIMIT_TOGGLE",
                                                     "CHANNEL_LIMIT_UPDATE"}
    assert rs.group_followers() == {"CHANNEL_LIMIT_SET", "CHANNEL_LIMIT_TOGGLE"}
    assert rs.group_of("CARD_BLOCK") == ["CARD_BLOCK"]
    direction = session.scalar(select(VoiceAgent.direction).where(VoiceAgent.agent_code == "coordinator"))
    card = pm.routing_table(session, direction, "coordinator")["card_specialist"]
    assert "CHANNEL_LIMIT_UPDATE" in card
    assert "CHANNEL_LIMIT_SET" not in card and "CHANNEL_LIMIT_TOGGLE" not in card
    out = pm.assemble(session, agent_code="card_specialist", account_id=account["account"].account_id,
                      task_ref="CHANNEL_LIMIT_UPDATE")
    for code in ("CHANNEL_LIMIT_SET", "CHANNEL_LIMIT_TOGGLE", "CHANNEL_LIMIT_UPDATE"):
        assert f"{code}" in out.text
    assert "choose the one the caller asked for" in out.text


def test_a_value_the_caller_never_said_comes_back_with_the_exact_retry():
    params = {"channel": "ONLINE", "per_transaction_paise": 2500000, "daily_paise": 5000000, "enabled": True}
    out = rs.stated_problem("CHANNEL_LIMIT_UPDATE", params, "set my online limit to 25000 and 50000")
    assert out["retry_with"] == {"service_request_code": "CHANNEL_LIMIT_SET", "parameters": {
        "channel": "ONLINE", "per_transaction_paise": 2500000, "daily_paise": 5000000}}
    short = rs.stated_problem("CHANNEL_LIMIT_UPDATE", {"channel": "ONLINE", "enabled": True}, "my limit please")
    assert "retry_with" not in short                      # nothing to retry with: the specialist asks
    assert rs.stated_problem("CHANNEL_LIMIT_UPDATE", params, "turn it on and set the limits") is None
