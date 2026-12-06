"""Prompt components, pinning and assembly."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from cms.core.errors import ApiError, Conflict, IllegalState, ValidationFailed
from cms.core.ids import new
from cms.models import Policy, Program, VoiceAgent, VoiceSession
from cms.models_agent import (COMPONENT_TYPES, AgentVersion, CustomerMemory, EvalRun,
                              PromptComponent, ToolConfirmation)
from cms.seed import PROGRAM_CL, seed_voice_platform
from cms.services import prompt_components as pc
from cms.services.agent_versions import AgentVersionService
from cms.services.prompt_manager import SECTION_ORDER, assemble, language_mode

NOW = datetime(2026, 12, 5, 10, 30, tzinfo=timezone.utc)


@pytest.fixture()
def world(session, account):
    seed_voice_platform(session)
    session.flush()
    return {"acc": account["account"].account_id, "program": account["account"].program_id,
            "customer": account["customer"].customer_id, "svc": AgentVersionService(session)}


def prompt(session, world, agent="waiver_specialist", **kw):
    kw.setdefault("now", NOW)
    return assemble(session, agent_code=agent, account_id=world["acc"], **kw)


def agent_id(session, code) -> str:
    return session.scalar(select(VoiceAgent.voice_agent_id).where(VoiceAgent.agent_code == code))


def publish_component(session, agent, ctype, text, lang="*", actor="alice"):
    draft = pc.create_draft(session, agent, ctype, lang, text, actor=actor, change_note="test")
    return pc.publish(session, draft.prompt_component_id)


def passed_run(session, *versions) -> str:
    run = EvalRun(eval_run_id=new("eval_run"), engine="FAKE", status="PASSED",
                  config_hashes=[v.config_hash for v in versions])
    session.add(run)
    session.flush()
    return run.eval_run_id


def release(session, world, agent, *, author="alice", approver="bob", **overrides):
    """Draft a version with the latest components, validate, evaluate, activate."""
    svc = world["svc"]
    draft = pc.draft_version_with_latest_components(session, agent, actor=author,
                                                    change_note="test", overrides=overrides)
    svc.validate(draft.agent_version_id)
    svc.attach_eval(draft.agent_version_id, passed_run(session, draft))
    svc.activate(draft.agent_version_id, approver)
    return draft


def add_policy(session, world, code, marker, *, status="ACTIVE", program=None,
               sr_code="FEE_WAIVER", effective_to=None):
    row = Policy(
        policy_id=new("policy"), program_id=program or world["program"],
        policy_category="SERVICE_REQUEST", policy_code=code, policy_name=f"Test {code}",
        policy_version=1, policy_status=status, effective_from=date(2020, 1, 1),
        effective_to=effective_to, created_by="maker",
        rules={"service_request_code": sr_code, "default_action": "AUTO_RESOLVE",
               "agent_instructions": marker})
    session.add(row)
    session.flush()
    return row


# ---------------------------------------------------------------------------
# bootstrap and assembly
# ---------------------------------------------------------------------------
def test_every_agent_version_pins_all_ten_types_with_a_star_entry(session, world):
    for version in session.scalars(select(AgentVersion).where(AgentVersion.status == "ACTIVE")):
        pins = version.config["prompt_components"]
        assert set(pins) == set(COMPONENT_TYPES), version.config["sheet"]
        assert all("*" in langs for langs in pins.values())


def test_every_bootstrap_version_fits_its_budget_with_margin(session, world):
    for version in session.scalars(select(AgentVersion).where(AgentVersion.status == "ACTIVE")):
        agent = session.get(VoiceAgent, version.voice_agent_id)
        fixed = pc.fixed_prompt_tokens(session, version.config["prompt_components"])
        assert fixed <= pc.budget_for(agent.kind) * pc.FIXED_PROMPT_MARGIN, agent.agent_code


def test_assembly_order_and_own_components_win_over_shared(session, world):
    out = prompt(session, world)
    assert [n for n, _ in out.sections] == [s.upper() for s in SECTION_ORDER] + [
        "YOUR REQUEST CODES", "PROGRAM POLICIES", "LIVE CONTEXT"]
    system = dict(out.sections)["SYSTEM"]
    assert "waive a fee or charge" in system                       # the agent's own
    assert "specialist assistant on the Unstop helpline" not in system   # shared fallback
    assert "voice of Unstop's credit card" in dict(out.sections)["PERSONA"]   # shared


def test_the_shared_library_is_not_an_agent(session, world, client):
    assert "_shared" not in {a["agent_code"] for a in
                             client.get("/api/cms/v1/unhold/agents").json()["items"]}
    with pytest.raises(ApiError):
        assemble(session, agent_code="_shared", account_id=world["acc"])


# ---------------------------------------------------------------------------
# pinning: a shared change reaches an agent only through its own release
# ---------------------------------------------------------------------------
def test_a_new_shared_component_changes_no_live_agent_until_it_adopts(session, world):
    before = {a: prompt(session, world, a) for a in ("card_specialist", "waiver_specialist")}

    publish_component(session, "_shared", "guardrails", "SHARED-GUARDRAILS-V2: be careful.")
    after = {a: prompt(session, world, a) for a in before}
    for agent in before:
        assert after[agent].text == before[agent].text
        assert after[agent].prompt_hash == before[agent].prompt_hash
        assert "SHARED-GUARDRAILS-V2" not in after[agent].text

    report = {r["agent_code"]: r for r in pc.adoption_report(session)}
    for agent in before:
        behind = report[agent]["behind"]
        assert [(b["type"], b["shared"]) for b in behind] == [("guardrails", True)]
    assert report["query_specialist"]["up_to_date"] is False       # every agent is behind

    release(session, world, "card_specialist")
    card = prompt(session, world, "card_specialist")
    assert "SHARED-GUARDRAILS-V2" in card.text and card.prompt_hash != before["card_specialist"].prompt_hash
    assert prompt(session, world, "waiver_specialist").text == before["waiver_specialist"].text

    live = {r["agent_code"]: r["up_to_date"] for r in pc.adoption_report(session)}
    assert live["card_specialist"] is True and live["waiver_specialist"] is False


def test_rolling_back_restores_the_exact_previous_components(session, world):
    before = prompt(session, world, "card_specialist")
    publish_component(session, "_shared", "guardrails", "SHARED-GUARDRAILS-V2")
    release(session, world, "card_specialist")
    assert "SHARED-GUARDRAILS-V2" in prompt(session, world, "card_specialist").text

    world["svc"].rollback("card_specialist", "carol", "dave")
    restored = prompt(session, world, "card_specialist")
    assert restored.text == before.text and restored.prompt_hash == before.prompt_hash


def test_a_variant_published_after_a_version_is_not_picked_up_by_it(session, world):
    publish_component(session, "card_specialist", "persona", "HINGLISH-PERSONA", lang="hinglish")
    out = prompt(session, world, "card_specialist", language="hinglish")
    assert "HINGLISH-PERSONA" not in out.text                     # the newer variant is not pinned
    assert out.manifest["language_mode"] == "hinglish"
    languages = {c["type"]: c["language"] for c in out.manifest["components"]}
    assert languages.pop("persona") == "hinglish"                 # the shared variant it pinned
    assert set(languages.values()) == {"*"}


def test_a_pinned_language_variant_is_chosen_for_that_mode_only(session, world):
    publish_component(session, "card_specialist", "persona", "HINGLISH-PERSONA", lang="hinglish")
    release(session, world, "card_specialist")
    hinglish = prompt(session, world, "card_specialist", language="hinglish")
    english = prompt(session, world, "card_specialist", language="en-IN")
    assert "HINGLISH-PERSONA" in hinglish.text and "HINGLISH-PERSONA" not in english.text
    assert any(c["type"] == "persona" and c["language"] == "hinglish"
               for c in hinglish.manifest["components"])


def test_an_agents_own_text_always_beats_a_shared_variant(session, world):
    publish_component(session, "_shared", "closing", "SHARED-HINGLISH-CLOSING", lang="hinglish")
    # no text of its own yet: the shared Hinglish variant applies
    assert set(pc.resolve_pins(session, "card_specialist")["closing"]) == {"*", "hinglish"}
    publish_component(session, "card_specialist", "closing", "CARD-CLOSING")
    pins = pc.resolve_pins(session, "card_specialist")["closing"]
    assert set(pins) == {"*"}                       # its own `*` hides the shared variant
    own = session.get(PromptComponent, pins["*"])
    assert own.content == "CARD-CLOSING"


def test_an_agent_can_add_just_a_variant_on_top_of_a_shared_base(session, world):
    publish_component(session, "card_specialist", "persona", "HINGLISH-ONLY", lang="hinglish")
    pins = pc.resolve_pins(session, "card_specialist")["persona"]
    assert set(pins) == {"*", "hi-IN", "hinglish"}                # hi-IN stays the shared variant
    assert session.get(PromptComponent, pins["hinglish"]).content == "HINGLISH-ONLY"
    shared = session.get(PromptComponent, pins["*"])
    assert shared.voice_agent_id == agent_id(session, "_shared")


def test_validation_rejects_missing_foreign_and_draft_pins(session, world):
    svc = world["svc"]
    active = svc.active("waiver_specialist").config

    def problems(pins):
        d = svc.create_draft("waiver_specialist", {**active, "prompt_components": pins},
                             actor="alice")
        with pytest.raises(ValidationFailed) as err:
            svc.validate(d.agent_version_id)
        return err.value.details["problems"]

    missing = dict(active["prompt_components"])
    del missing["guardrails"]
    assert any("guardrails" in p and "not pinned" in p for p in problems(missing))

    foreign = {**active["prompt_components"],
               "system": {"*": svc.active("card_specialist").config["prompt_components"]
                          ["system"]["*"]}}
    assert any("belongs to another agent" in p for p in problems(foreign))

    draft = pc.create_draft(session, "waiver_specialist", "system", "*", "draft text", actor="a")
    pinned_draft = {**active["prompt_components"], "system": {"*": draft.prompt_component_id}}
    assert any("still a DRAFT" in p for p in problems(pinned_draft))


def test_a_version_over_the_token_margin_is_refused(session, world):
    publish_component(session, "waiver_specialist", "guidelines", "word " * 5000)
    draft = pc.draft_version_with_latest_components(session, "waiver_specialist", actor="alice")
    with pytest.raises(ValidationFailed) as err:
        world["svc"].validate(draft.agent_version_id)
    assert any("fixed prompt" in p for p in err.value.details["problems"])


# ---------------------------------------------------------------------------
# component versioning
# ---------------------------------------------------------------------------
def test_component_lifecycle_draft_publish_supersede_diff(session, world):
    live = pc.latest_published(session, agent_id(session, "waiver_specialist"), "closing", "*")
    assert live is None or live.version >= 1
    first = publish_component(session, "waiver_specialist", "closing", "Line one.\nLine two.")
    second = pc.create_draft(session, "waiver_specialist", "closing", "*",
                             "Line one.\nLine 2 changed.", actor="alice")
    assert (second.version, second.supersedes_id) == (first.version + 1, first.prompt_component_id)
    with pytest.raises(Conflict) as err:                          # one open draft at a time
        pc.create_draft(session, "waiver_specialist", "closing", "*", "x", actor="alice")
    assert err.value.code == "DRAFT_EXISTS"
    pc.update_draft(session, second.prompt_component_id, "Line one.\nLine two, edited.")

    pc.publish(session, second.prompt_component_id)
    session.refresh(first)
    assert (first.status, second.status) == ("RETIRED", "ACTIVE")
    with pytest.raises(IllegalState) as frozen:
        pc.update_draft(session, second.prompt_component_id, "too late")
    assert frozen.value.code == "VERSION_IMMUTABLE"

    out = pc.diff(session, first.prompt_component_id, second.prompt_component_id)
    assert out["same"] is False and "-Line two." in out["unified"] and "+Line two, edited." in out["unified"]


def test_a_published_component_cannot_be_edited_in_place(session, world):
    row = publish_component(session, "waiver_specialist", "closing", "fixed text")
    row.content = "sneaky edit"
    with pytest.raises(IllegalState) as err:
        session.flush()
    assert err.value.code == "VERSION_IMMUTABLE"
    session.rollback()


# ---------------------------------------------------------------------------
# policies: fresh every turn, scoped, explained
# ---------------------------------------------------------------------------
def test_a_policy_activated_mid_call_appears_next_turn_and_leaves_when_deactivated(session, world):
    assert "MARKER-ONE" not in prompt(session, world).text
    version_before = world["svc"].active("waiver_specialist").agent_version_id

    policy = add_policy(session, world, "SR_TEST_ONE", "MARKER-ONE", status="DRAFT")
    assert "MARKER-ONE" not in prompt(session, world).text        # a draft never shows

    policy.policy_status = "ACTIVE"
    session.flush()
    on = prompt(session, world)
    assert "MARKER-ONE" in on.text and policy.policy_id in on.policy_ids

    policy.policy_status = "SUPERSEDED"                           # deactivated
    session.flush()
    assert "MARKER-ONE" not in prompt(session, world).text
    assert world["svc"].active("waiver_specialist").agent_version_id == version_before


def test_an_expired_policy_disappears(session, world):
    add_policy(session, world, "SR_TEST_EXP", "MARKER-EXPIRED", effective_to=date(2021, 1, 1))
    assert "MARKER-EXPIRED" not in prompt(session, world).text


def test_a_policy_from_another_program_never_appears(session, world):
    other = session.scalar(select(Program.program_id).where(Program.program_id == PROGRAM_CL))
    assert other and other != world["program"]
    add_policy(session, world, "SR_TEST_OTHER", "MARKER-OTHER-PROGRAM", program=other)
    assert "MARKER-OTHER-PROGRAM" not in prompt(session, world).text


def test_each_agent_gets_only_the_policies_for_the_codes_it_owns(session, world):
    add_policy(session, world, "SR_TEST_FEE", "MARKER-FEE", sr_code="FEE_WAIVER")
    add_policy(session, world, "SR_TEST_UPG", "MARKER-UPGRADE", sr_code="CARD_UPGRADE")
    waiver = prompt(session, world, "waiver_specialist")
    card = prompt(session, world, "card_specialist")
    assert "MARKER-FEE" in waiver.text and "MARKER-UPGRADE" not in waiver.text
    assert "MARKER-UPGRADE" in card.text and "MARKER-FEE" not in card.text
    for out in (waiver, card):
        assert out.manifest["policies"]
        assert all(p["reason"] and p["rules_hash"] and p["version"] for p in out.manifest["policies"])
    assert prompt(session, world, "coordinator").manifest["policies"] == []


def test_the_coordinator_is_told_every_code_and_who_owns_it(session, world):
    from cms.domain.catalogue import BY_CODE

    out = prompt(session, world, "coordinator")
    table = dict(out.sections)["REQUEST CODES"]
    assert [n for n, _ in out.sections][-2:] == ["REQUEST CODES", "LIVE CONTEXT"]
    from cms.domain import request_specs

    for code in BY_CODE:
        if code in request_specs.group_followers() or request_specs.retired(code):
            continue                                     # a group is one line (its lead); a retired code is not offered
        assert code in table, code                       # the whole vocabulary, nothing missing
    assert "waiver_specialist: FEE_WAIVER (" in table and "INTEREST_WAIVER" in table   # hints on the codes
    assert "coordinator:" not in table                   # it does not route to itself
    assert out.manifest["routing"]["card_specialist"] == sorted(out.manifest["routing"]["card_specialist"])
    assert set(out.manifest["routing"]) == {"card_specialist", "complaint_specialist",
                                            "credit_specialist", "loan_specialist",
                                            "query_specialist", "servicing_specialist",
                                            "waiver_specialist"}


def test_each_specialist_is_told_its_exact_codes_and_only_those(session, world):
    waiver = prompt(session, world, "waiver_specialist")
    codes = dict(waiver.sections)["YOUR REQUEST CODES"]
    assert "FEE_WAIVER:" in codes and "INTEREST_WAIVER:" in codes and "CARD_BLOCK" not in codes
    assert waiver.manifest["owned_codes"] == ["FEE_WAIVER", "INTEREST_WAIVER"]
    query = dict(prompt(session, world, "query_specialist").sections)["YOUR REQUEST CODES"]
    assert "MINIMUM_DUE" in query and "BILL_MINIMUM_DUE" not in query     # the first live run's slip
    assert "YOUR REQUEST CODES" not in [n for n, _ in prompt(session, world, "coordinator").sections]


def test_specialists_get_no_routing_table(session, world):
    out = prompt(session, world, "waiver_specialist")
    assert "REQUEST CODES" not in [n for n, _ in out.sections] and out.manifest["routing"] == {}


def test_the_coordinator_prompt_fits_its_budget_with_the_table_and_live_context(session, world):
    out = prompt(session, world, "coordinator")
    assert out.token_estimate <= out.budget_tokens == 4400 and not out.warnings


def test_the_coordinator_prompt_states_the_real_output_contract(session, world):
    """The first live run found the prompt describing a different JSON shape than the code
    parses; keep the two from drifting apart again."""
    from agents.harness.contracts import CoordinatorOut

    guidelines = dict(prompt(session, world, "coordinator").sections)["GUIDELINES"]
    for field in CoordinatorOut.model_fields:
        assert f'"{field}"' in guidelines or f"{field}:" in guidelines, field
    assert "route" not in guidelines.split("\n")[1]       # the old, wrong shape is gone


def test_a_code_that_changes_owner_moves_in_the_coordinators_table_with_no_prompt_edit(session, world):
    from sqlalchemy import update

    def table(out):
        return dict(out.sections)["REQUEST CODES"]

    before = prompt(session, world, "coordinator")
    assert "query_specialist:" in table(before) and "TICKET_STATUS" in table(before).split(
        "query_specialist:")[1].split("\n")[0]

    # Ownership moves (Core UPDATE: released configs are frozen against ORM edits, and this
    # test is only about what the coordinator is told, not about the release process).
    pin = world["svc"].active("query_specialist").config["specs"]["TICKET_STATUS"]
    for agent, change in (("query_specialist", lambda c: c - {"TICKET_STATUS"}),
                          ("servicing_specialist", lambda c: c | {"TICKET_STATUS"})):
        version = world["svc"].active(agent)
        owns = sorted(change(set(version.config["owns_codes"])))
        specs = dict(version.config.get("specs") or {})
        if agent == "servicing_specialist":              # the new owner pins the spec (fail closed otherwise)
            specs["TICKET_STATUS"] = pin
        session.execute(update(AgentVersion).where(
            AgentVersion.agent_version_id == version.agent_version_id)
            .values(config={**version.config, "owns_codes": owns, "specs": specs}))
    session.expire_all()

    after = prompt(session, world, "coordinator")
    rows = {line.split(":")[0]: line for line in table(after).splitlines() if ":" in line}
    assert "TICKET_STATUS" not in rows["query_specialist"]
    assert "TICKET_STATUS" in rows["servicing_specialist"]
    assert after.manifest["routing"]["servicing_specialist"].count("TICKET_STATUS") == 1
    assert after.prompt_hash != before.prompt_hash


def test_the_coordinator_gets_the_program_header_only(session, world):
    out = prompt(session, world, "coordinator")
    policies = dict(out.sections)["PROGRAM POLICIES"]
    assert policies.startswith("Program:") and "\n" not in policies.strip()
    assert out.policy_ids == []


def test_a_support_policy_needs_its_tagged_policy_active(session, world):
    det = add_policy(session, world, "SR_TAGGED", "MARKER-DET", status="DRAFT")
    support = Policy(
        policy_id=new("policy"), program_id=world["program"], policy_category="SUPPORT",
        policy_code="SUPPORT_TEST", policy_name="Support test", policy_version=1,
        policy_status="ACTIVE", effective_from=date(2020, 1, 1), created_by="maker",
        rules={"applies_to_category": "REQUEST", "catalogue_code": "FEE_WAIVER",
               "tagged_deterministic_policy_code": "SR_TAGGED",
               "agent_instructions": "SUPPORT-MARKER"})
    session.add(support)
    session.flush()
    assert "SUPPORT-MARKER" not in prompt(session, world).text
    det.policy_status = "ACTIVE"
    session.flush()
    out = prompt(session, world)
    assert "SUPPORT-MARKER" in out.text
    assert any(p["policy_code"] == "SUPPORT_TEST" and "support policy" in p["reason"]
               for p in out.manifest["policies"])


def test_with_no_active_task_nothing_is_dropped_even_over_budget(session, world, monkeypatch):
    for i in range(4):
        add_policy(session, world, f"SR_BIG_{i}", f"MARKER-BIG-{i} " + "pad " * 400)
    monkeypatch.setitem(pc.PROMPT_BUDGET_TOKENS, "specialist", 500)
    out = prompt(session, world)                                  # task unknown
    assert all(f"MARKER-BIG-{i}" in out.text for i in range(4))
    assert out.manifest["dropped"] == [] and any("over the" in w for w in out.warnings)


def test_over_budget_drops_in_a_fixed_order_and_only_with_a_known_task(session, world, monkeypatch):
    add_policy(session, world, "SR_KEEP", "MARKER-KEEP", sr_code="FEE_WAIVER")
    add_policy(session, world, "SR_UNRELATED", "MARKER-UNRELATED " + "pad " * 600,
               sr_code="INTEREST_WAIVER")
    session.add(CustomerMemory(
        memory_id=new("customer_memory"), customer_id=world["customer"],
        memory_key="PREFERRED_LANGUAGE", value="hi-IN"))
    session.flush()
    monkeypatch.setitem(pc.PROMPT_BUDGET_TOKENS, "specialist", 1500)

    out = prompt(session, world, task_ref="FEE_WAIVER")
    assert "MARKER-KEEP" in out.text and "MARKER-UNRELATED" not in out.text
    assert out.manifest["dropped"][0].endswith("memory hint(s)")      # memory goes first
    assert any("unrelated to FEE_WAIVER" in d for d in out.manifest["dropped"])


# ---------------------------------------------------------------------------
# manifest and hash
# ---------------------------------------------------------------------------
def test_the_hash_is_stable_for_identical_inputs_and_moves_when_anything_changes(session, world):
    base = prompt(session, world)
    assert prompt(session, world).prompt_hash == base.prompt_hash

    add_policy(session, world, "SR_HASH", "MARKER-HASH")
    with_policy = prompt(session, world)
    assert with_policy.prompt_hash != base.prompt_hash

    later = prompt(session, world, now=NOW + timedelta(minutes=5))
    assert later.prompt_hash != with_policy.prompt_hash           # context times are in the text

    publish_component(session, "waiver_specialist", "closing", "A different closing.")
    release(session, world, "waiver_specialist")
    assert prompt(session, world).prompt_hash != with_policy.prompt_hash

    m = base.manifest
    assert m["agent_version_id"] and m["config_hash"]
    assert all({"type", "language", "id", "content_hash"} <= set(c) for c in m["components"])
    assert base.component_ids == [c["id"] for c in m["components"]]


# ---------------------------------------------------------------------------
# language
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("raw,mode", [(None, "en-IN"), ("en", "en-IN"), ("hi", "hi-IN"),
                                      ("HINGLISH", "hinglish"), ("hi-Latn", "hinglish"),
                                      ("fr", "en-IN")])
def test_language_mode_normalisation(raw, mode):
    assert language_mode(raw) == mode


def test_hinglish_is_an_explicit_mode_in_the_prompt(session, world):
    out = prompt(session, world, language="hinglish")
    assert "reply language mode: hinglish" in out.text
    sections = dict(out.sections)
    assert "speaking Hinglish" in sections["PERSONA"] and "Roman script" in sections["PERSONA"]
    assert "shikayat" in sections["PREFERRED TERMS"]
    assert "credit limit" not in sections["PREFERRED TERMS"]          # same as English: not listed
    assert out.manifest["locale_pack"]
    assert "PREFERRED TERMS" not in dict(prompt(session, world, language="en-IN").sections)
    hindi = dict(prompt(session, world, language="hi-IN").sections)
    assert "क्रेडिट लिमिट" in hindi["PREFERRED TERMS"] and "Devanagari" in hindi["PERSONA"]


# ---------------------------------------------------------------------------
# live context: provenance, confirmation, masking
# ---------------------------------------------------------------------------
def make_call(session, world, **fields) -> VoiceSession:
    agent = session.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == "coordinator"))
    vs = VoiceSession(voice_session_id=new("voice_session"), agent_id=agent.voice_agent_id,
                      account_id=world["acc"], customer_id=world["customer"],
                      started_at=NOW, session_status="ACTIVE", **fields)
    session.add(vs)
    session.flush()
    return vs


def test_every_context_line_says_source_time_and_trust(session, world):
    vs = make_call(session, world, verified_at=NOW, verified_account_id=world["acc"],
                   verification_method="DOB+MOBILE_LAST4",
                   entities={"amount": "750",
                             "limit": {"value": "300000", "source": "CMS",
                                       "observed_at": NOW.isoformat(), "authoritative": True}})
    session.add(CustomerMemory(memory_id=new("customer_memory"), customer_id=world["customer"],
                               memory_key="PREFERRED_LANGUAGE", value="hi-IN", observed_at=NOW))
    session.flush()
    live = dict(prompt(session, world, session_id=vs.voice_session_id).sections)["LIVE CONTEXT"]
    lines = live.splitlines()
    assert all(l.startswith("[") and "·" in l for l in lines)
    assert any("[SESSION" in l and "caller verified: true" in l and "not authoritative" not in l
               for l in lines)
    assert any("[CONVERSATION" in l and "caller said: amount: 750" in l and "not authoritative" in l
               for l in lines)
    assert any("[CMS" in l and "caller said: limit" in l and "· authoritative]" in l for l in lines)
    memory = [l for l in lines if l.startswith("[MEMORY")]
    assert memory and "not authoritative" in memory[0]


def test_an_unverified_or_locked_call_says_so(session, world):
    assert "caller verified: false" in prompt(session, world).text
    vs = make_call(session, world, verification_locked_at=NOW)
    assert "locked: hand the call to a human" in prompt(
        session, world, session_id=vs.voice_session_id).text


def test_a_pending_confirmation_is_shown_and_an_expired_one_is_not(session, world):
    vs = make_call(session, world)

    def row(expires):
        r = ToolConfirmation(
            confirmation_id=new("confirmation"), session_id=vs.voice_session_id,
            agent_code="card_specialist", tool_name="log_service_request",
            canonical_args={}, args_hash="h", read_back="block card ending 4242",
            status="PENDING", expires_at=expires)
        session.add(r)
        session.flush()
        return r

    live = row(NOW + timedelta(seconds=60))
    out = prompt(session, world, session_id=vs.voice_session_id)
    assert "block card ending 4242" in out.text and live.confirmation_id in out.text
    live.expires_at = NOW - timedelta(seconds=1)
    session.flush()
    assert "waiting for the caller's yes" not in prompt(
        session, world, session_id=vs.voice_session_id).text


def test_nested_personal_data_never_reaches_the_prompt(session, world):
    vs = make_call(session, world, entities={
        "dob": "1990-04-12", "account_number": "123456789012",
        "note": {"phone": "9876543210", "card": "4111 1111 1111 1111",
                 "list": ["call 9876543210", "mail priya.sharma@gmail.com"]},
        "free": "my dob is 12/04/1990 and card 4111111111111111"})
    session.add(CustomerMemory(memory_id=new("customer_memory"), customer_id=world["customer"],
                               memory_key="CONTACT_PREFERENCE", value="ring 9876543210"))
    vs.context_summary = "caller gave 9876543210 earlier"
    session.flush()
    out = prompt(session, world, session_id=vs.voice_session_id)
    for secret in ("1990-04-12", "12/04/1990", "123456789012", "9876543210",
                   "4111 1111", "4111111111111111", "priya.sharma@gmail.com"):
        assert secret not in out.text, secret
    assert world["acc"] in out.text                  # the opaque id the tools need is intact
    live = out.text.split("## LIVE CONTEXT")[1]
    assert "[DOB]" in live and "****3210" in live and "****1111" in live
    import re
    assert re.findall(r"(?<![A-Za-z0-9_])\d{9,}(?![A-Za-z0-9_])", live) == []   # no long digit runs


def test_the_account_id_is_never_altered_by_masking(session, world):
    out = prompt(session, world)
    assert f"account_id: {world['acc']}" in out.text


def test_a_call_about_another_account_is_refused(session, world):
    vs = make_call(session, world)
    vs.account_id = "acc_other"
    session.flush()
    with pytest.raises(IllegalState) as err:
        prompt(session, world, session_id=vs.voice_session_id)
    assert err.value.code == "ACCOUNT_MISMATCH"


# ---------------------------------------------------------------------------
# bootstrap files
# ---------------------------------------------------------------------------
def test_files_and_database_agree_after_seeding_and_drift_is_reported_as_warnings(session, world):
    assert pc.drift_vs_files(session) == []
    assert pc.load_bootstrap(session) == {"created": 0, "skipped": len(pc.bootstrap_files())}

    publish_component(session, "waiver_specialist", "objective", "edited in the database")
    warnings = pc.drift_vs_files(session)
    assert len(warnings) == 1 and "waiver_specialist/objective" in warnings[0]
    # a component with no file at all (database-only) is not drift
    publish_component(session, "waiver_specialist", "closing", "database-only text")
    assert len(pc.drift_vs_files(session)) == 1


def test_bootstrap_files_cover_every_agent_and_all_ten_types(session, world):
    files = pc.bootstrap_files()
    shared = {t for a, t, lang in files if a == "_shared" and lang == "*"}
    assert shared == set(COMPONENT_TYPES)                    # a fallback for every type
    for agent in ("coordinator", "query_specialist", "waiver_specialist", "card_specialist",
                  "credit_specialist", "loan_specialist", "servicing_specialist",
                  "complaint_specialist"):
        assert {t for a, t, lang in files if a == agent} >= {"system", "objective",
                                                              "guidelines", "tools"}


# ---------------------------------------------------------------------------
# read-only
# ---------------------------------------------------------------------------
def test_assembly_writes_nothing(session, world):
    from cms.core.db import Base

    def counts():
        return {t.name: session.scalar(select(func.count()).select_from(t))
                for t in Base.metadata.sorted_tables}

    vs = make_call(session, world, entities={"amount": "750"})
    before = counts()
    for agent in ("coordinator", "card_specialist", "waiver_specialist"):
        prompt(session, world, agent, session_id=vs.voice_session_id)
    assert counts() == before
    assert not session.dirty and not session.new
