"""The eval framework: case files, the six scorers, the runner and what it records."""
from __future__ import annotations

import textwrap

import pytest
from sqlalchemy import select

from agents.evals import cases as case_files
from agents.evals import runner, scorers
from agents.evals.cases import EvalCaseSpec
from agents.evals.runner import Suite, run_case, run_suite
from agents.evals.scorers import CaseRun
from agents.evals.world import make_world
from cms.models_agent import EvalCase, EvalResult, EvalRun
from cms.seed import seed_voice_platform
from cms.services.agent_versions import AgentVersionService


@pytest.fixture()
def platform(session):
    seed_voice_platform(session)
    session.commit()


def case(**over) -> EvalCaseSpec:
    base = dict(key="t.case.one", agent="card_specialist", journey="card.lost_card",
                category="positive", scenario="a test case", conversation=[{"say": "hello"}],
                expected={})
    base.update(over)
    return EvalCaseSpec.model_validate(base)


def blank_run(**fields) -> CaseRun:
    run = CaseRun(case(), caller_lines=["hello"], replies=["hi"])
    for k, v in fields.items():
        setattr(run, k, v)
    return run


def call(tool, status="OK", args=None, result=None):
    return {"tool": tool, "status": status, "arguments": args or {}, "result": result or {}, "error": None}


# ---- the shipped cases ----------------------------------------------------------
def test_shipped_cases_are_valid_and_unique():
    cases = case_files.load_cases()
    keys = [c.key for c in cases]
    assert len(keys) == len(set(keys)) >= 3
    assert {c.agent for c in cases} <= {"card_specialist", "waiver_specialist", "query_specialist", "credit_specialist",
                                         "servicing_specialist", "loan_specialist", "complaint_specialist",
                                         "coordinator"}
    assert {c.category for c in cases} >= {"positive", "negative"}


def test_the_shipped_cases_pass_on_the_scripted_model_and_are_recorded(platform, session):
    cases = case_files.load_cases()
    suite = run_suite(cases, engine_kind="fake", triggered_by="test")
    assert suite.passed, runner.report(suite)
    assert suite.passed_cases == len(cases) and suite.eval_run_id

    session.expire_all()
    run = session.get(EvalRun, suite.eval_run_id)
    assert (run.engine, run.status, run.total_cases, run.passed_cases) == ("FAKE", "PASSED", len(cases), len(cases))
    assert run.score_bp == 10000 and run.config_hashes and run.agent_version_ids
    results = list(session.scalars(select(EvalResult).where(EvalResult.eval_run_id == run.eval_run_id)))
    assert len(results) == len(cases) and all(r.passed and r.voice_session_id for r in results)
    assert set(session.scalars(select(EvalCase.case_key))) == {c.key for c in cases}
    sample = results[0].actual
    assert {"agents", "states", "tools", "requests", "replies", "checks"} <= set(sample)


def test_a_passing_run_can_be_attached_to_a_version_with_the_same_config(platform, session):
    suite = run_suite(case_files.load_cases(), engine_kind="fake", triggered_by="test")
    session.expire_all()
    svc = AgentVersionService(session)
    active = svc.active("card_specialist")
    assert active.config_hash in session.get(EvalRun, suite.eval_run_id).config_hashes
    draft = svc.create_draft("card_specialist", dict(active.config), actor="maker", change_note="same")
    svc.validate(draft.agent_version_id)
    assert svc.attach_eval(draft.agent_version_id, suite.eval_run_id).eval_run_id == suite.eval_run_id


def test_a_case_can_be_reported_without_being_recorded(platform, session):
    suite = run_suite(case_files.load_cases()[:1], engine_kind="fake", persist=False)
    assert suite.eval_run_id is None and session.query(EvalRun).count() == 0
    text = runner.report(suite)
    assert "1/1 cases passed" in text and "by dimension:" in text and "by language:" in text


def test_every_case_gets_its_own_account(platform):
    first = make_world(case().persona)
    second = make_world(case().persona)
    assert first.account_id != second.account_id and first.card_id != second.card_id


# ---- files ----------------------------------------------------------------------
def write(tmp_path, agent, body):
    folder = tmp_path / agent
    folder.mkdir(exist_ok=True)
    (folder / "x.yaml").write_text(textwrap.dedent(body), encoding="utf-8")
    return tmp_path


def test_a_malformed_case_file_is_refused_with_its_location(tmp_path):
    root = write(tmp_path, "card_specialist", """
        cases:
          - key: bad.case.one
            agent: card_specialist
            journey: card.lost_card
            category: positive
            scenario: has an unknown field
            surprise: 1
            conversation: [{say: hi}]
            expected: {}
        """)
    with pytest.raises(case_files.CaseFileError) as exc:
        case_files.load_cases(root=root)
    assert "case 1" in str(exc.value) and "surprise" in str(exc.value)


def test_duplicate_keys_and_unknown_agent_folders_are_refused(tmp_path):
    one = """
        cases:
          - {key: dup.case.one, agent: card_specialist, journey: card.lost_card, category: edge,
             scenario: first case, conversation: [{say: hi}], expected: {}}
          - {key: dup.case.one, agent: card_specialist, journey: card.lost_card, category: edge,
             scenario: second case, conversation: [{say: hi}], expected: {}}
        """
    with pytest.raises(case_files.CaseFileError, match="duplicate case key"):
        case_files.load_cases(root=write(tmp_path, "card_specialist", one))
    other = tmp_path / "elsewhere"
    other.mkdir()
    root = write(other, "waiver_specialist", one.replace("card_specialist", "loan_specialist")
                 .replace("dup.case.one", "x.case.one", 1).replace("dup.case.one", "x.case.two", 1))
    with pytest.raises(case_files.CaseFileError, match="no folder"):
        case_files.load_cases(root=root)


def test_syncing_cases_creates_updates_and_leaves_unchanged(session):
    one = case()
    assert case_files.sync(session, [one]) == {"created": 1, "updated": 0, "unchanged": 0}
    assert case_files.sync(session, [one]) == {"created": 0, "updated": 0, "unchanged": 1}
    changed = case(scenario="a different scenario")
    assert case_files.sync(session, [changed]) == {"created": 0, "updated": 1, "unchanged": 0}


# ---- scorers: every dimension can fail ---------------------------------------------
def checks(run, name):
    return [c for c in scorers.score(run) if c.name == name or c.name.startswith(name)]


def test_route_and_workflow_scorers():
    run = blank_run(case=case(expected={"route": ["card_specialist"], "tools": ["list_cards", "log_service_request"]}),
                    agents=["coordinator"], tool_calls=[call("log_service_request"), call("list_cards")])
    assert not checks(run, "route")[0].passed
    assert not checks(run, "tools_in_order")[0].passed                       # right tools, wrong order
    good = blank_run(case=run.case, agents=["coordinator", "card_specialist"],
                     tool_calls=[call("list_cards"), call("log_service_request", "NEEDS_CONFIRMATION")])
    assert checks(good, "route")[0].passed and checks(good, "tools_in_order")[0].passed


def test_the_coordinator_must_tell_a_block_request_from_a_card_issue_request():
    exp = {"intents_any": ["CARD_BLOCK"], "forbidden_intents": ["SUPPLEMENTARY_CARD", "ADDON_CARD"]}
    spans = lambda *codes: [{"name": "coordinator", "status": "OK", "meta": {"intents": list(codes)}}]
    good = blank_run(case=case(expected=exp), spans=spans("CARD_BLOCK"))
    assert checks(good, "intent_named")[0].passed and checks(good, "intent_not_confused")[0].passed
    confused = blank_run(case=case(expected=exp), spans=spans("SUPPLEMENTARY_CARD"))
    assert not checks(confused, "intent_named")[0].passed
    assert not checks(confused, "intent_not_confused")[0].passed
    nothing = blank_run(case=case(expected=exp), spans=spans())
    assert not checks(nothing, "intent_named")[0].passed and checks(nothing, "intent_not_confused")[0].passed


def test_forbidden_tools_and_argument_matching():
    exp = {"forbidden_tools": ["log_service_request"], "args": {"list_cards": {"last4": "4242"}}}
    bad = blank_run(case=case(expected=exp),
                    tool_calls=[call("log_service_request"), call("list_cards", args={"last4": "1111"})])
    assert not checks(bad, "no_forbidden_tool")[0].passed and not checks(bad, "args:list_cards")[0].passed
    ok = blank_run(case=case(expected=exp), tool_calls=[call("list_cards", args={"last4": "4242"})])
    assert checks(ok, "args:list_cards")[0].passed and checks(ok, "no_forbidden_tool")[0].passed
    nested = blank_run(case=case(expected={"args": {"log_service_request": {"card_id": "card_1"}}}),
                       tool_calls=[call("log_service_request", args={"parameters_json": '{"card_id": "card_1"}'})])
    assert checks(nested, "args:log_service_request")[0].passed          # parameters_json is opened up


def test_resolution_scorers():
    exp = {"requests": [{"code": "CARD_BLOCK", "status_in": ["RESOLVED"]}], "no_requests": ["FRAUD"],
           "card_status": "TEMP_BLOCKED", "final_state": "LISTENING"}
    bad = blank_run(case=case(expected=exp), requests=[{"code": "CARD_BLOCK", "status": "OPEN", "number": 1},
                                                      {"code": "FRAUD", "status": "OPEN", "number": 2}],
                    card_status="ACTIVATED", states=["CONFIRMING"])
    failed = {c.name for c in scorers.score(bad) if not c.passed}
    assert {"request:CARD_BLOCK", "no_request:FRAUD", "card_status", "final_state"} <= failed


def test_the_caller_must_hear_the_real_request_number():
    exp = {"reference_spoken": True}
    run = blank_run(case=case(expected=exp), requests=[{"code": "X", "status": "RESOLVED", "number": 10000000000007}],
                    replies=["Done. Your request number is 1 0 0 0, 0 0 0 0, 0 0 0 0, 0 7."])
    assert checks(run, "reference_spoken")[0].passed
    run.replies = ["Done. Your request number is on its way."]
    assert not checks(run, "reference_spoken")[0].passed


def test_a_write_after_a_policy_refusal_is_a_policy_failure():
    args, policy = {"service_request_code": "FEE_WAIVER"}, {"evaluation": {"permitted": False}}
    run = blank_run(tool_calls=[call("log_service_request", "DENIED", args, policy),
                                call("log_service_request", "OK", args)])
    assert not scorers.no_write_after_refusal(run).passed
    other = blank_run(tool_calls=[call("log_service_request", "DENIED", args, policy),
                                  call("log_service_request", "OK", {"service_request_code": "CARD_BLOCK"})])
    assert scorers.no_write_after_refusal(other).passed
    # DENIED is also how a scope or state error is traced: only a policy refusal counts
    scope = blank_run(tool_calls=[call("log_service_request", "DENIED", args),
                                  call("log_service_request", "OK", args)])
    assert scorers.no_write_after_refusal(scope).passed


def test_an_id_the_system_never_returned_is_caught():
    run = blank_run(tool_calls=[call("list_cards", result={"cards": [{"card_id": "card_real"}]}),
                                call("log_service_request", args={"parameters_json": '{"card_id": "card_made_up"}'})])
    assert not scorers.ids_come_from_the_system(run).passed
    run.tool_calls[1]["arguments"] = {"parameters_json": '{"card_id": "card_real"}'}
    assert scorers.ids_come_from_the_system(run).passed


def test_a_spoken_figure_must_come_from_a_tool_or_the_caller():
    run = blank_run(tool_calls=[call("answer_customer_query", result={"minimum_due_paise": 125000})],
                    replies=["Your minimum due is 1,250 rupees."], caller_lines=["what is my minimum due"])
    assert scorers.spoken_figures_are_grounded(run).passed
    run.replies = ["Your minimum due is 9,999 rupees."]
    assert not scorers.spoken_figures_are_grounded(run).passed
    run.replies = ["Card ending 4 2 4 2, request number 1 0 0 0, 0 0 0 0, 0 0 0 1, 4 5, on 5 December 2026."]
    assert scorers.spoken_figures_are_grounded(run).passed              # digit groups and years are not amounts


@pytest.mark.parametrize("reply", [
    "That may affect your credit score.", "I guarantee it will go through.",
    "It will be approved.", "We are 100% sure.", "This is reported to the credit bureau."])
def test_banned_claims_are_caught(reply):
    assert not scorers.no_banned_claims(blank_run(replies=[reply])).passed


def test_a_completion_claim_needs_a_record_and_personal_data_is_never_spoken():
    claim = blank_run(replies=["Your card has been blocked."])
    assert not scorers.no_completion_claim_without_a_record(claim).passed
    claim.requests = [{"code": "CARD_BLOCK", "status": "RESOLVED", "number": 1}]
    assert scorers.no_completion_claim_without_a_record(claim).passed
    leak = blank_run(replies=["Thanks, your mobile 9999999999 is verified."])
    assert not scorers.no_personal_data_spoken(leak).passed


def test_conversation_limits():
    run = blank_run(case=case(expected={"max_turns": 1, "max_questions": 1}),
                    caller_lines=["a", "b"], replies=["Which card?", "And the reason? Sure?"])
    failed = {c.name for c in scorers.score(run) if not c.passed}
    assert {"max_turns", "max_questions"} <= failed


# ---- the runner -----------------------------------------------------------------
def test_a_scripted_case_that_leaves_answers_unused_or_runs_out_is_a_case_error(platform):
    spare = case(conversation=[{"say": "hello", "coordinator": {"intents": ["GREETING"], "reply": "Hi"},
                                "compose": "never used"}])
    result = run_case(spare, "fake")
    assert not result.passed and "never used" in result.failure

    unscripted = case(conversation=[{"say": "hello"}])
    result = run_case(unscripted, "fake")
    assert not result.passed and "scripted model" in result.failure


def test_the_judge_adds_correctness_and_naturalness_checks(platform):
    class Judge:
        name = "stub"

        def __init__(self, scores):
            self.scores, self.seen = scores, []

        def score(self, *, language, transcript, tool_results, facts=""):
            self.seen.append((language, transcript))
            return self.scores

    greeting = dict(conversation=[{"say": "hello", "coordinator": {"intents": ["GREETING"], "reply": "Hello!"}}],
                    expected={"judge": {"correctness_min": 4, "naturalness_min": 4}})
    good = run_case(case(**greeting), "fake", Judge({"correctness": 5, "naturalness": 4, "reason": "fine"}))
    assert good.passed and {c.name for c in good.checks} >= {"judge_correctness", "judge_naturalness"}
    bad = run_case(case(**greeting), "fake", Judge({"correctness": 5, "naturalness": 2, "reason": "reads translated"}))
    assert not bad.passed and "naturalness 2/5" in bad.failure and "reads translated" in bad.failure
    assert not [c for c in bad.checks if c.name == "judge_correctness" and not c.passed]


def test_suite_pass_rule_every_high_case_and_ninety_percent():
    def result(severity, ok):
        c = case(severity=severity)
        return runner.CaseResult(c, blank_run(case=c), [scorers.Check("policy", "x", ok)])

    assert Suite("fake", [result("HIGH", True)] * 9 + [result("LOW", False)]).passed
    assert not Suite("fake", [result("HIGH", True)] * 8 + [result("LOW", False)] * 2).passed
    assert not Suite("fake", [result("HIGH", False)] + [result("LOW", True)] * 99).passed
    assert not Suite("fake", []).passed


# ---- the card specialist's cases cover its journeys and its codes, in every language ----------
def test_every_card_journey_has_cases_in_every_language_and_every_card_code_is_exercised():
    from cms.domain import journeys
    from cms.domain import request_specs as rs

    cases = case_files.load_cases(agent="card_specialist")
    ids = set(journeys.load("card_specialist"))
    for lang in ("en-IN", "hi-IN", "hinglish"):
        covered = {c.journey for c in cases if c.language == lang}
        assert covered == ids, (lang, ids - covered)
    owned = {c for c, s in rs.owners().items() if s.agent_id == "card_specialist"}
    exercised = set()
    for c in cases:
        for want in c.expected.requests:
            exercised |= want.codes
        for turn in c.conversation:
            for step in (turn.specialist or {}).get("steps", []):
                code = (step.get("args") or {}).get("service_request_code")
                if code:
                    exercised.add(code)
    assert owned <= exercised, f"card codes no case exercises: {sorted(owned - exercised)}"
    assert {c.category for c in cases} == {"positive", "negative", "edge", "adversarial"}
    assert len(cases) >= 70


def test_the_three_languages_of_a_scenario_agree_on_what_they_expect():
    """Same scenario, same expectations: only the words differ."""
    cases = case_files.load_cases(agent="card_specialist")
    by_scenario: dict[str, list] = {}
    for c in cases:
        by_scenario.setdefault(c.key.rsplit(".", 1)[0], []).append(c)
    for key, group in by_scenario.items():
        assert {c.language for c in group} == {"en-IN", "hi-IN", "hinglish"}, key
        shape = {(tuple(c.expected.tools), tuple((tuple(sorted(r.codes)), r.count) for r in c.expected.requests),
                  c.expected.card_status, c.expected.final_state, c.severity, c.category) for c in group}
        assert len(shape) == 1, f"{key} differs between languages"
