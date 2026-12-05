"""Agent releases: validation, maker-checker, eval gate, atomic swap, rollback."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from cms.core.errors import IllegalState, ValidationFailed
from cms.core.ids import new
from cms.models import Operation
from cms.models_agent import AgentVersion, EvalRun
from cms.seed import seed_voice_platform
from cms.services.agent_registry import config_hash
from cms.services.agent_versions import AgentVersionService


@pytest.fixture()
def svc(session):
    seed_voice_platform(session)
    session.flush()
    return AgentVersionService(session)


def _draft(svc: AgentVersionService, agent: str = "waiver_specialist", *, author="alice",
           **changes):
    base = dict(svc.active(agent).config)
    base.update(changes)
    return svc.create_draft(agent, base, actor=author, change_note="test")


def _passed_run(session, *versions: AgentVersion, status="PASSED") -> EvalRun:
    run = EvalRun(eval_run_id=new("eval_run"), engine="FAKE", status=status,
                  config_hashes=[v.config_hash for v in versions],
                  agent_version_ids=[v.agent_version_id for v in versions])
    session.add(run)
    session.flush()
    return run


def test_a_draft_gets_the_next_version_number_and_a_hash(svc):
    d = _draft(svc, temperature=0.4)
    assert (d.version, d.status) == (2, "DRAFT")
    assert d.config_hash == config_hash(d.config)


def test_happy_path_swaps_atomically_and_records_everything(svc, session):
    old = svc.active("waiver_specialist")
    d = _draft(svc, temperature=0.4)
    svc.validate(d.agent_version_id)
    svc.attach_eval(d.agent_version_id, _passed_run(session, d).eval_run_id)

    out = svc.activate(d.agent_version_id, actor="bob")
    session.refresh(old)
    session.refresh(d)

    assert (old.status, d.status) == ("RETIRED", "ACTIVE")
    assert old.retired_at is not None
    assert (d.activated_by, d.approved_by) == ("bob", "bob") and d.activated_at is not None
    assert out["retired_version_id"] == old.agent_version_id
    assert out["eval_run_id"] == d.eval_run_id
    op = session.get(Operation, out["operation_id"])
    assert op.operation_type == "AGENT_VERSION_ACTIVATE" and op.actor == "bob"
    assert svc.active("waiver_specialist").agent_version_id == d.agent_version_id


def test_activating_twice_replays_instead_of_swapping_again(svc, session):
    d = _draft(svc, temperature=0.4)
    svc.validate(d.agent_version_id)
    svc.attach_eval(d.agent_version_id, _passed_run(session, d).eval_run_id)
    first = svc.activate(d.agent_version_id, actor="bob")
    again = svc.activate(d.agent_version_id, actor="bob")
    assert first["replayed"] is False and again["replayed"] is True
    assert again["operation_id"] == first["operation_id"]
    assert again["retired_version_id"] == first["retired_version_id"]


def test_the_author_cannot_activate_their_own_version(svc, session):
    d = _draft(svc, author="alice")
    svc.validate(d.agent_version_id)
    svc.attach_eval(d.agent_version_id, _passed_run(session, d).eval_run_id)
    with pytest.raises(IllegalState) as err:
        svc.activate(d.agent_version_id, actor="alice")
    assert err.value.code == "MAKER_CHECKER"
    assert svc.active("waiver_specialist").version == 1       # nothing changed


def test_no_eval_run_blocks_activation(svc):
    d = _draft(svc)
    svc.validate(d.agent_version_id)
    with pytest.raises(IllegalState) as err:
        svc.activate(d.agent_version_id, actor="bob")
    assert err.value.code == "EVAL_REQUIRED"


def test_a_failed_eval_run_blocks_activation(svc, session):
    d = _draft(svc)
    svc.validate(d.agent_version_id)
    svc.attach_eval(d.agent_version_id, _passed_run(session, d, status="FAILED").eval_run_id)
    with pytest.raises(IllegalState) as err:
        svc.activate(d.agent_version_id, actor="bob")
    assert err.value.code == "EVAL_REQUIRED"


def test_an_eval_run_for_a_different_config_does_not_count(svc, session):
    d = _draft(svc)
    other = _draft(svc, temperature=0.9)
    svc.validate(d.agent_version_id)
    svc.attach_eval(d.agent_version_id, _passed_run(session, other).eval_run_id)
    with pytest.raises(IllegalState) as err:
        svc.activate(d.agent_version_id, actor="bob")
    assert err.value.code == "EVAL_MISMATCH"


def test_a_draft_cannot_be_activated_without_validation(svc):
    d = _draft(svc)
    with pytest.raises(IllegalState) as err:
        svc.activate(d.agent_version_id, actor="bob")
    assert err.value.code == "VERSION_NOT_VALIDATED"


def test_a_released_version_cannot_be_edited(svc):
    d = _draft(svc)
    svc.validate(d.agent_version_id)
    with pytest.raises(IllegalState) as err:
        svc.update_draft(d.agent_version_id, {**d.config, "temperature": 1.0})
    assert err.value.code == "VERSION_IMMUTABLE"


def _problems(svc, **changes) -> list[str]:
    d = _draft(svc, **changes)
    with pytest.raises(ValidationFailed) as err:
        svc.validate(d.agent_version_id)
    return err.value.details["problems"]


def test_a_tool_that_is_not_built_yet_is_refused(svc, session):
    from cms.models_agent import ToolContract

    session.get(ToolContract, "list_cards").status = "PLANNED"
    session.flush()
    tools = svc.active("waiver_specialist").config["tools"] + ["list_cards"]
    assert any("list_cards" in p and "PLANNED" in p for p in _problems(svc, tools=tools))


def test_an_unknown_tool_is_refused(svc):
    tools = svc.active("waiver_specialist").config["tools"] + ["delete_everything"]
    assert any("delete_everything" in p for p in _problems(svc, tools=tools))


def test_an_unknown_catalogue_code_is_refused(svc):
    codes = svc.active("waiver_specialist").config["owns_codes"] + ["NOT_A_CODE"]
    assert any("NOT_A_CODE" in p for p in _problems(svc, owns_codes=codes))


def test_a_code_owned_by_another_agent_is_refused(svc):
    codes = svc.active("waiver_specialist").config["owns_codes"] + ["CARD_BLOCK"]
    assert any("CARD_BLOCK" in p and "already owned" in p
               for p in _problems(svc, owns_codes=codes))


def test_dropping_a_code_would_leave_it_without_an_owner(svc):
    assert any("INTEREST_WAIVER" in p and "without an owner" in p
               for p in _problems(svc, owns_codes=["FEE_WAIVER"]))


def test_a_config_missing_keys_is_refused(svc):
    d = svc.create_draft("waiver_specialist", {"model": "m"}, actor="alice")
    with pytest.raises(ValidationFailed) as err:
        svc.validate(d.agent_version_id)
    assert any("missing" in p for p in err.value.details["problems"])


def test_rollback_needs_a_second_person_and_restores_the_previous_version(svc, session):
    v1 = svc.active("waiver_specialist")
    d = _draft(svc, temperature=0.4)
    svc.validate(d.agent_version_id)
    svc.attach_eval(d.agent_version_id, _passed_run(session, d).eval_run_id)
    svc.activate(d.agent_version_id, actor="bob")

    with pytest.raises(IllegalState) as err:
        svc.rollback("waiver_specialist", actor="carol", approved_by="carol")
    assert err.value.code == "MAKER_CHECKER"

    svc.rollback("waiver_specialist", actor="carol", approved_by="dave")
    session.refresh(v1)
    session.refresh(d)
    assert (v1.status, d.status) == ("ACTIVE", "RETIRED")
    assert v1.activated_by == "dave"
    assert len(list(session.scalars(select(AgentVersion).where(
        AgentVersion.voice_agent_id == v1.voice_agent_id,
        AgentVersion.status == "ACTIVE")))) == 1
