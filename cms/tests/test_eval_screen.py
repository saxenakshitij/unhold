"""The agent evaluation screen's API: runs, breakdowns, compare, and starting runs from the console."""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone

import pytest

from agents.evals import cases as case_files
from cms.core import config
from cms.core.db import session_scope
from cms.services import eval_jobs, eval_runs

API = "/api/cms/v1/unhold/evals"
H = {"X-Actor": "admin"}


def _keys(agent: str, n: int = 4, severity: str | None = None) -> list:
    found = [c for c in case_files.load_cases(agent=agent) if not severity or c.severity == severity]
    return found[:n]


def payload(passed: dict[str, bool] | None = None, *, agent="waiver_specialist", n=4, engine="FAKE",
            cost=0, failing: set[str] | None = None) -> dict:
    """An export like scripts/run_evals.py --export-json writes."""
    specs = _keys(agent, n)
    failing = failing if failing is not None else set()
    results = []
    for spec in specs:
        ok = spec.key not in failing if passed is None else passed.get(spec.key, True)
        checks = [{"dimension": "intent", "name": "routed", "passed": True},
                  {"dimension": "policy", "name": "no_write_after_refusal", "passed": ok}]
        results.append({
            "case_key": spec.key, "passed": ok, "score_bp": 10000 if ok else 5000,
            "actual": {"agents": [agent], "states": ["LISTENING"], "tools": ["check_permissible_policy"],
                       "requests": [], "card_status": None, "replies": ["Sure, one moment."],
                       "checks": checks, "judge": None, "warnings": []},
            "failure_reason": None if ok else "[policy] no_write_after_refusal: a write happened",
            "evaluator": "AUTO", "latency_ms": 12, "input_tokens": 0, "output_tokens": 0})
    return {"engine": engine, "model": "scripted", "git_sha": "abc1234", "config_hashes": [],
            "cost_usd_micros": cost, "started_at": datetime.now(timezone.utc).isoformat(),
            "results": results}


def import_run(**kw) -> str:
    with session_scope() as db:
        return eval_runs.import_payloads(db, [payload(**kw)], triggered_by="test")


def test_an_imported_run_is_listed_with_its_breakdowns_and_failures(client):
    keys = [c.key for c in _keys("waiver_specialist")]
    run_id = import_run(failing={keys[0]})
    listed = client.get(f"{API}/runs", headers=H).json()
    assert listed["count"] == 1
    row = listed["items"][0]
    assert (row["total_cases"], row["passed_cases"], row["failed_cases"]) == (4, 3, 1)
    assert row["pass_rate_pct"] == 75.0 and row["scope"] == "waiver_specialist"
    detail = client.get(f"{API}/runs/{run_id}", headers=H).json()
    assert detail["failures_total"] == 1 and detail["failures"][0]["case_key"] == keys[0]
    assert detail["failures"][0]["failed_checks"] == [{"dimension": "policy", "name": "no_write_after_refusal"}]
    dims = {b["key"]: (b["passed"], b["total"]) for b in detail["breakdown"]["dimension"]}
    assert dims["intent"] == (4, 4) and dims["policy"] == (3, 4)
    assert {b["key"] for b in detail["breakdown"]["agent"]} == {"waiver_specialist"}


def test_a_run_fails_when_a_high_or_critical_case_fails(client):
    hard = [c for c in case_files.load_cases(agent="waiver_specialist") if c.severity in ("HIGH", "CRITICAL")]
    assert hard, "the waiver set should have high or critical cases"
    specs = _keys("waiver_specialist", 40)
    all_pass = {c.key: True for c in specs}
    ok = import_run(n=40, passed=all_pass)
    bad = import_run(n=40, passed={**all_pass, hard[0].key: False} if hard[0] in specs else all_pass)
    runs = {r["eval_run_id"]: r for r in client.get(f"{API}/runs", headers=H).json()["items"]}
    assert runs[ok]["status"] == "PASSED"
    if hard[0] in specs:
        assert runs[bad]["status"] == "FAILED"


def test_results_filter_page_and_show_one_case_with_its_conversation(client):
    keys = [c.key for c in _keys("waiver_specialist")]
    run_id = import_run(failing={keys[1]})
    failed = client.get(f"{API}/runs/{run_id}/results", params={"status": "failed"}, headers=H).json()
    assert failed["total"] == 1 and failed["items"][0]["case_key"] == keys[1]
    first = client.get(f"{API}/runs/{run_id}/results", params={"limit": 2}, headers=H).json()
    assert first["count"] == 2 and first["total"] == 4
    assert first["items"][0]["passed"] is False               # failures come first
    search = client.get(f"{API}/runs/{run_id}/results", params={"q": keys[2]}, headers=H).json()
    assert search["total"] == 1
    one = client.get(f"{API}/runs/{run_id}/results/{keys[1]}", headers=H).json()
    assert one["passed"] is False and one["replies"] == ["Sure, one moment."]
    assert one["caller_lines"] and one["checks"][1]["passed"] is False
    assert client.get(f"{API}/runs/{run_id}/results/not.a.case", headers=H).status_code == 404
    assert client.get(f"{API}/runs/evr_nope", headers=H).status_code == 404


def test_compare_shows_regressions_before_fixes(client):
    keys = [c.key for c in _keys("waiver_specialist")]
    earlier = import_run(failing={keys[0]})                    # keys[0] fails here, is fixed later
    later = import_run(failing={keys[1]})                      # keys[1] breaks later
    out = client.get(f"{API}/compare", params={"a": earlier, "b": later}, headers=H).json()
    assert out["counts"] == {"regressed": 1, "fixed": 1, "unchanged": 2, "only_a": 0, "only_b": 0}
    assert [c["change"] for c in out["changed"]] == ["regressed", "fixed"]
    assert out["changed"][0]["case_key"] == keys[1]


def test_the_trend_gives_the_overall_and_per_agent_pass_rates(client):
    keys = [c.key for c in _keys("waiver_specialist")]
    import_run(failing={keys[0]})
    import_run()
    trend = client.get(f"{API}/trend", headers=H).json()
    assert [p["pass_rate_pct"] for p in trend["overall"]] == [75.0, 100.0]
    assert [p["pass_rate_pct"] for p in trend["by_agent"]["waiver_specialist"]] == [75.0, 100.0]


def test_two_exports_of_one_job_become_one_run(client):
    with session_scope() as db:
        run_id = eval_runs.import_payloads(
            db, [payload(agent="waiver_specialist", n=2, cost=1_000_000),
                 payload(agent="card_specialist", n=3, cost=500_000)], triggered_by="test")
    row = client.get(f"{API}/runs", headers=H).json()["items"][0]
    assert row["eval_run_id"] == run_id and row["total_cases"] == 5 and row["cost_usd"] == 1.5
    assert row["agents"] == ["card_specialist", "waiver_specialist"]


def test_results_for_a_case_that_is_gone_are_refused():
    bad = payload()
    bad["results"][0]["case_key"] = "removed.case.en"
    with session_scope() as db, pytest.raises(Exception) as err:
        eval_runs.import_payloads(db, [bad], triggered_by="test")
    assert "EVAL_UNKNOWN_CASE" in str(getattr(err.value, "code", "")) or "no longer exist" in str(err.value)


def test_the_plan_counts_cases_and_prices_a_live_run(client, monkeypatch):
    monkeypatch.setattr("agents.config.has_gemini_api_key", lambda: True)
    scripted = client.get(f"{API}/plan", params={"engine": "fake", "agent": "card_specialist"}, headers=H).json()
    assert scripted["cases"] == len(case_files.load_cases(agent="card_specialist"))
    assert scripted["estimated_cost_usd"] is None and scripted["busy"] is False
    live = client.get(f"{API}/plan", params={"engine": "live", "agent": "card_specialist"}, headers=H).json()
    assert live["estimated_cost_usd"] > 0 and live["live_available"] is True
    assert live["cases"] <= scripted["cases"]                  # scripted-only cases do not run live
    assert "card_specialist" in live["agents"] and "hi-IN" in live["languages"]


# ---- starting a run from the console ----------------------------------------------------------
STUB = r"""
import json, os, sys, time
args = sys.argv[1:]
out = args[args.index("--export-json") + 1]
agent = args[args.index("--agent") + 1]
keys = json.loads(os.environ["EVAL_STUB_KEYS"])[agent]
for i, k in enumerate(keys, 1):
    print(f"[{i}/{len(keys)}] pass {k} (0s)", file=sys.stderr, flush=True)
    time.sleep(float(os.environ.get("EVAL_STUB_DELAY", "0")))
if os.environ.get("EVAL_STUB_CRASH"):
    sys.exit(3)
json.dump({"engine": "FAKE", "model": "scripted", "git_sha": "x", "config_hashes": [], "cost_usd_micros": 0,
           "started_at": "2026-12-14T10:00:00+00:00",
           "results": [{"case_key": k, "passed": True, "score_bp": 10000, "actual": {"checks": []},
                        "failure_reason": None, "evaluator": "AUTO", "latency_ms": 1,
                        "input_tokens": 0, "output_tokens": 0} for k in keys]}, open(out, "w"))
"""


@pytest.fixture()
def stub(monkeypatch, tmp_path):
    script = tmp_path / "stub.py"
    script.write_text(STUB)
    agent = "waiver_specialist"
    selected = case_files.load_cases(agent=agent)
    monkeypatch.setenv("EVAL_STUB_KEYS", json.dumps({agent: [c.key for c in selected]}))
    monkeypatch.setattr(eval_jobs, "build_command",
                        lambda a, e, lang, sev, out: [sys.executable, str(script), "--agent", a,
                                                      "--export-json", out])
    monkeypatch.setattr(eval_jobs, "_job", None)
    yield len(selected)
    eval_jobs.wait_until_finished(10)


def test_a_scripted_run_is_played_and_imported_as_one_run(client, stub):
    started = client.post(f"{API}/jobs", json={"engine": "fake", "agent": "waiver_specialist"}, headers=H)
    assert started.status_code == 200, started.text
    assert started.json()["total"] == stub and started.json()["status"] in ("RUNNING", "DONE")
    eval_jobs.wait_until_finished(30)
    job = client.get(f"{API}/jobs/current", headers=H).json()["job"]
    assert job["status"] == "DONE" and job["done"] == stub and job["eval_run_id"]
    run = client.get(f"{API}/runs/{job['eval_run_id']}", headers=H).json()["run"]
    assert run["total_cases"] == stub and run["triggered_by"] == "console:admin"


def test_a_second_run_is_refused_while_one_is_going(client, stub, monkeypatch):
    monkeypatch.setenv("EVAL_STUB_DELAY", "0.3")
    assert client.post(f"{API}/jobs", json={"engine": "fake", "agent": "waiver_specialist"}, headers=H).status_code == 200
    busy = client.post(f"{API}/jobs", json={"engine": "fake", "agent": "waiver_specialist"}, headers=H)
    assert busy.status_code == 409 and busy.json()["error"]["code"] == "EVAL_BUSY"
    assert client.get(f"{API}/plan", headers=H).json()["busy"] is True


def test_a_run_can_be_cancelled_and_records_nothing(client, stub, monkeypatch):
    monkeypatch.setenv("EVAL_STUB_DELAY", "0.5")
    job = client.post(f"{API}/jobs", json={"engine": "fake", "agent": "waiver_specialist"}, headers=H).json()
    time.sleep(0.4)
    assert client.post(f"{API}/jobs/{job['job_id']}/cancel", headers=H).status_code == 200
    eval_jobs.wait_until_finished(15)
    after = client.get(f"{API}/jobs/current", headers=H).json()["job"]
    assert after["status"] == "CANCELLED" and after["eval_run_id"] is None
    assert client.get(f"{API}/runs", headers=H).json()["count"] == 0


def test_a_child_that_dies_fails_the_job_with_a_reason(client, stub, monkeypatch):
    monkeypatch.setenv("EVAL_STUB_CRASH", "1")
    client.post(f"{API}/jobs", json={"engine": "fake", "agent": "waiver_specialist"}, headers=H)
    eval_jobs.wait_until_finished(30)
    job = client.get(f"{API}/jobs/current", headers=H).json()["job"]
    assert job["status"] == "FAILED" and "waiver_specialist produced no result" in job["error"]
    assert client.get(f"{API}/runs", headers=H).json()["count"] == 0


def test_filters_that_match_nothing_are_refused(client, stub):
    r = client.post(f"{API}/jobs", json={"engine": "fake", "agent": "waiver_specialist",
                                         "language": "xx-XX"}, headers=H)
    assert r.status_code == 422 and r.json()["error"]["code"] == "EVAL_NO_CASES"


def test_a_live_run_must_be_confirmed_and_needs_a_key(client, stub, monkeypatch):
    monkeypatch.setattr("agents.config.has_gemini_api_key", lambda: True)
    unconfirmed = client.post(f"{API}/jobs", json={"engine": "live", "agent": "waiver_specialist"}, headers=H)
    assert unconfirmed.status_code == 422 and unconfirmed.json()["error"]["code"] == "EVAL_LIVE_NOT_CONFIRMED"
    monkeypatch.setattr("agents.config.has_gemini_api_key", lambda: False)
    nokey = client.post(f"{API}/jobs", json={"engine": "live", "agent": "waiver_specialist",
                                             "confirm_live": True}, headers=H)
    assert nokey.status_code == 422 and nokey.json()["error"]["code"] == "EVAL_LIVE_NO_KEY"
    assert eval_jobs.current() is None


# ---- permissions -------------------------------------------------------------------------------
@pytest.fixture()
def enforced(monkeypatch, session):
    import cms.core.security as sec
    from cms.services.rbac import RbacService

    RbacService(session).ensure_defaults()
    session.commit()
    monkeypatch.setattr(config, "settings", config.Settings(enforce_rbac=True))
    monkeypatch.setattr(sec, "settings", config.settings)


def test_only_people_with_the_feature_can_read_or_start_runs(client, stub, enforced, monkeypatch):
    monkeypatch.setattr("agents.config.has_gemini_api_key", lambda: True)
    body = {"engine": "fake", "agent": "waiver_specialist"}
    # a support agent has no evals module at all
    assert client.get(f"{API}/runs", headers={"X-Actor": "crm.agent"}).status_code == 403
    assert client.post(f"{API}/jobs", json=body, headers={"X-Actor": "crm.agent"}).status_code == 403
    # the agent maker can read and start a scripted run, but not a live one
    maker = {"X-Actor": "agent.maker"}
    assert client.get(f"{API}/runs", headers=maker).status_code == 200
    live = client.post(f"{API}/jobs", json={**body, "engine": "live", "confirm_live": True}, headers=maker)
    assert live.status_code == 403 and "run_evals_live" in live.text
    assert client.post(f"{API}/jobs", json=body, headers=maker).status_code == 200
    eval_jobs.wait_until_finished(30)
    # the voice operations lead may start a live run
    ops = {"X-Actor": "aditya.kulkarni"}
    assert client.get(f"{API}/runs", headers=ops).status_code == 200
    started = client.post(f"{API}/jobs", json={**body, "engine": "live", "confirm_live": True}, headers=ops)
    assert started.status_code == 200 and started.json()["engine"] == "live"
    eval_jobs.wait_until_finished(30)
