"""Evaluation runs for the console: reading them, comparing them and importing new ones.

The eval runner plays its cases on a scratch database (never the demo data) and writes the run
there. ``import_payloads`` copies such a run, or the several runs of one job (one per agent),
into this database as ONE run, so the evaluation screen and the activation gate read the same
rows. Everything in a payload is already masked by the runner.

A run passes by the runner's own rule (``PASS_RATE_BP``): every HIGH / CRITICAL case passes and
at least 90% of all cases do.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.core.errors import NotFound, ValidationFailed
from cms.core.ids import new
from cms.models_agent import AgentVersion, EvalCase, EvalResult, EvalRun

SEVERITY_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}
DIMENSIONS = ("intent", "workflow", "tools", "policy", "resolution", "conversation")
#: a live case costs about this much (model calls plus the judge), until real runs say otherwise
DEFAULT_LIVE_COST_PER_CASE_USD = 0.0025


def pct(passed: int, total: int) -> float:
    return round(100.0 * passed / total, 1) if total else 0.0


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


# ---------------------------------------------------------------------------- reading
def _scopes(session: Session, run_ids: list[str]) -> dict[str, list[str]]:
    if not run_ids:
        return {}
    rows = session.execute(
        select(EvalResult.eval_run_id, EvalCase.agent_code)
        .join(EvalCase, EvalCase.eval_case_id == EvalResult.eval_case_id)
        .where(EvalResult.eval_run_id.in_(run_ids)).distinct()).all()
    out: dict[str, set[str]] = defaultdict(set)
    for run_id, agent in rows:
        out[run_id].add(agent)
    return {k: sorted(v) for k, v in out.items()}


def run_dict(run: EvalRun, agents: list[str] | None = None) -> dict[str, Any]:
    agents = agents or []
    if not agents:
        scope = "no cases"
    elif len(agents) == 1:
        scope = agents[0]
    elif len(agents) >= 8:
        scope = "all agents"
    else:
        scope = ", ".join(agents)
    return {
        "eval_run_id": run.eval_run_id, "engine": run.engine, "model": run.model,
        "status": run.status, "total_cases": run.total_cases, "passed_cases": run.passed_cases,
        "failed_cases": max(run.total_cases - run.passed_cases, 0),
        "pass_rate_pct": pct(run.passed_cases, run.total_cases),
        "cost_usd": round((run.cost_usd_micros or 0) / 1_000_000, 4),
        "started_at": _iso(run.started_at), "finished_at": _iso(run.finished_at),
        "triggered_by": run.triggered_by, "git_sha": run.git_sha,
        "agents": agents, "scope": scope,
    }


def list_runs(session: Session, *, engine: str | None = None, agent: str | None = None,
              limit: int = 50) -> list[dict[str, Any]]:
    stmt = select(EvalRun).order_by(EvalRun.started_at.desc()).limit(max(1, min(limit, 200)))
    if engine:
        stmt = stmt.where(EvalRun.engine == engine.upper())
    runs = list(session.scalars(stmt))
    scopes = _scopes(session, [r.eval_run_id for r in runs])
    out = [run_dict(r, scopes.get(r.eval_run_id)) for r in runs]
    if agent:
        out = [r for r in out if agent in r["agents"]]
    return out


def get_run(session: Session, run_id: str) -> EvalRun:
    run = session.get(EvalRun, run_id)
    if run is None:
        raise NotFound("evaluation run not found", details={"eval_run_id": run_id})
    return run


def _rows(session: Session, run_id: str):
    return session.execute(
        select(EvalResult, EvalCase)
        .join(EvalCase, EvalCase.eval_case_id == EvalResult.eval_case_id)
        .where(EvalResult.eval_run_id == run_id)).all()


def _failed_checks(result: EvalResult) -> list[dict[str, str]]:
    checks = (result.actual or {}).get("checks") or []
    return [{"dimension": c.get("dimension"), "name": c.get("name")} for c in checks
            if not c.get("passed")]


def _bucket(counter: dict[str, list[int]]) -> list[dict[str, Any]]:
    return [{"key": k, "passed": p, "total": t, "pass_rate_pct": pct(p, t)}
            for k, (p, t) in sorted(counter.items())]


def run_detail(session: Session, run_id: str, *, failure_limit: int = 200) -> dict[str, Any]:
    run = get_run(session, run_id)
    rows = _rows(session, run_id)
    dim: dict[str, list[int]] = {d: [0, 0] for d in DIMENSIONS}
    by: dict[str, dict[str, list[int]]] = {k: defaultdict(lambda: [0, 0])
                                           for k in ("agent", "language", "category", "severity")}
    failures: list[dict[str, Any]] = []
    for result, case in rows:
        for check in (result.actual or {}).get("checks") or []:
            slot = dim.setdefault(check.get("dimension") or "other", [0, 0])
            slot[1] += 1
            slot[0] += int(bool(check.get("passed")))
        for key, value in (("agent", case.agent_code), ("language", case.language),
                           ("category", case.category), ("severity", case.severity)):
            by[key][value][1] += 1
            by[key][value][0] += int(result.passed)
        if not result.passed:
            failures.append({
                "case_key": case.case_key, "agent": case.agent_code, "language": case.language,
                "category": case.category, "severity": case.severity, "scenario": case.scenario,
                "failure_reason": result.failure_reason, "failed_checks": _failed_checks(result)})
    failures.sort(key=lambda f: (SEVERITY_ORDER.get(f["severity"], 9), f["agent"], f["case_key"]))
    severity = _bucket(by["severity"])
    severity.sort(key=lambda b: SEVERITY_ORDER.get(b["key"], 9))
    scopes = _scopes(session, [run_id])
    return {
        "run": run_dict(run, scopes.get(run_id)),
        "breakdown": {"dimension": _bucket({k: v for k, v in dim.items() if v[1]}),
                      "agent": _bucket(by["agent"]), "language": _bucket(by["language"]),
                      "category": _bucket(by["category"]), "severity": severity},
        "failures": failures[:failure_limit], "failures_total": len(failures)}


def run_results(session: Session, run_id: str, *, status: str = "all", agent: str | None = None,
                language: str | None = None, severity: str | None = None, q: str | None = None,
                limit: int = 50, offset: int = 0) -> dict[str, Any]:
    get_run(session, run_id)
    needle = (q or "").strip().lower()
    items = []
    for result, case in _rows(session, run_id):
        if status == "failed" and result.passed:
            continue
        if status == "passed" and not result.passed:
            continue
        if agent and case.agent_code != agent:
            continue
        if language and case.language != language:
            continue
        if severity and case.severity != severity.upper():
            continue
        if needle and needle not in f"{case.case_key} {case.scenario}".lower():
            continue
        items.append({
            "case_key": case.case_key, "agent": case.agent_code, "language": case.language,
            "category": case.category, "severity": case.severity, "scenario": case.scenario,
            "passed": bool(result.passed), "score_pct": round((result.score_bp or 0) / 100, 1),
            "failure_reason": result.failure_reason, "latency_ms": result.latency_ms,
            "evaluator": result.evaluator})
    # failures first, serious first, then by key: what the operator reads first
    items.sort(key=lambda i: (i["passed"], SEVERITY_ORDER.get(i["severity"], 9), i["case_key"]))
    total = len(items)
    limit = max(1, min(limit, 200))
    return {"items": items[offset:offset + limit], "count": len(items[offset:offset + limit]),
            "total": total}


def case_detail(session: Session, run_id: str, case_key: str) -> dict[str, Any]:
    get_run(session, run_id)
    row = session.execute(
        select(EvalResult, EvalCase)
        .join(EvalCase, EvalCase.eval_case_id == EvalResult.eval_case_id)
        .where(EvalResult.eval_run_id == run_id, EvalCase.case_key == case_key)).first()
    if row is None:
        raise NotFound("that case was not part of this run",
                       details={"eval_run_id": run_id, "case_key": case_key})
    result, case = row
    actual = result.actual or {}
    return {
        "case_key": case.case_key, "agent": case.agent_code, "language": case.language,
        "category": case.category, "severity": case.severity, "scenario": case.scenario,
        "passed": bool(result.passed), "failure_reason": result.failure_reason,
        "caller_lines": list(case.conversation or []), "replies": actual.get("replies") or [],
        "states": actual.get("states") or [], "agents": actual.get("agents") or [],
        "tools": actual.get("tools") or [], "requests": actual.get("requests") or [],
        "card_status": actual.get("card_status"), "checks": actual.get("checks") or [],
        "judge": actual.get("judge"), "warnings": actual.get("warnings") or []}


def compare(session: Session, a_id: str, b_id: str) -> dict[str, Any]:
    a, b = get_run(session, a_id), get_run(session, b_id)
    by_run = {}
    for run_id in (a_id, b_id):
        by_run[run_id] = {case.case_key: (res.passed, case) for res, case in _rows(session, run_id)}
    ra, rb = by_run[a_id], by_run[b_id]
    counts = {"regressed": 0, "fixed": 0, "unchanged": 0, "only_a": len(set(ra) - set(rb)),
              "only_b": len(set(rb) - set(ra))}
    changed = []
    for key in sorted(set(ra) & set(rb)):
        was, case = ra[key]
        now, _ = rb[key]
        if was == now:
            counts["unchanged"] += 1
            continue
        change = "fixed" if now else "regressed"
        counts[change] += 1
        changed.append({"case_key": key, "agent": case.agent_code, "language": case.language,
                        "severity": case.severity, "scenario": case.scenario,
                        "a_passed": bool(was), "b_passed": bool(now), "change": change})
    changed.sort(key=lambda c: (c["change"] != "regressed", SEVERITY_ORDER.get(c["severity"], 9),
                                c["case_key"]))
    scopes = _scopes(session, [a_id, b_id])
    return {"a": run_dict(a, scopes.get(a_id)), "b": run_dict(b, scopes.get(b_id)),
            "counts": counts, "changed": changed}


def trend(session: Session, *, engine: str | None = None, limit: int = 30) -> dict[str, Any]:
    stmt = select(EvalRun).order_by(EvalRun.started_at.desc()).limit(max(1, min(limit, 200)))
    if engine:
        stmt = stmt.where(EvalRun.engine == engine.upper())
    runs = list(reversed(list(session.scalars(stmt))))
    overall = [{"eval_run_id": r.eval_run_id, "engine": r.engine, "started_at": _iso(r.started_at),
                "passed": r.passed_cases, "total": r.total_cases,
                "pass_rate_pct": pct(r.passed_cases, r.total_cases)} for r in runs]
    by_agent: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if runs:
        ids = [r.eval_run_id for r in runs]
        counts: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
        for run_id, agent, passed in session.execute(
                select(EvalResult.eval_run_id, EvalCase.agent_code, EvalResult.passed)
                .join(EvalCase, EvalCase.eval_case_id == EvalResult.eval_case_id)
                .where(EvalResult.eval_run_id.in_(ids))):
            slot = counts[(run_id, agent)]
            slot[1] += 1
            slot[0] += int(bool(passed))
        for r in runs:
            for agent in sorted({a for (rid, a) in counts if rid == r.eval_run_id}):
                p, t = counts[(r.eval_run_id, agent)]
                by_agent[agent].append({"eval_run_id": r.eval_run_id, "engine": r.engine,
                                        "started_at": _iso(r.started_at), "passed": p, "total": t,
                                        "pass_rate_pct": pct(p, t)})
    return {"overall": overall, "by_agent": dict(by_agent)}


# ---------------------------------------------------------------------------- planning
def select_cases(*, agent: str | None = None, language: str | None = None,
                 severity: str | None = None, engine: str = "fake"):
    """The cases a run with these filters would play (the same selection as the CLI)."""
    from agents.evals import cases as case_files

    cases = case_files.load_cases(agent=agent or None)
    if language:
        cases = [c for c in cases if c.language == language]
    if severity:
        cases = [c for c in cases if c.severity == severity.upper()]
    if engine == "live":                       # failure injection only exists on the scripted model
        cases = [c for c in cases if "scripted_only" not in c.tags]
    return cases


def live_cost_per_case(session: Session) -> float:
    row = session.execute(
        select(EvalRun.cost_usd_micros, EvalRun.total_cases)
        .where(EvalRun.engine == "LIVE", EvalRun.total_cases > 0, EvalRun.cost_usd_micros > 0)
        .order_by(EvalRun.started_at.desc()).limit(5)).all()
    micros = sum(r[0] for r in row)
    cases = sum(r[1] for r in row)
    return (micros / 1_000_000 / cases) if cases else DEFAULT_LIVE_COST_PER_CASE_USD


def plan(session: Session, *, engine: str, agent: str | None, language: str | None,
         severity: str | None, concurrency: int) -> dict[str, Any]:
    from agents.config import has_gemini_api_key
    from agents.evals import cases as case_files
    from cms.services import eval_jobs

    engine = "live" if engine == "live" else "fake"
    cases = select_cases(agent=agent, language=language, severity=severity, engine=engine)
    every = case_files.load_cases()
    by_agent: dict[str, int] = defaultdict(int)
    by_language: dict[str, int] = defaultdict(int)
    for c in cases:
        by_agent[c.agent] += 1
        by_language[c.language] += 1
    workers = max(1, min(concurrency, len(by_agent) or 1))
    if engine == "live":
        # the slowest agent's share decides how long a parallel run takes
        slowest = max(by_agent.values()) if by_agent else 0
        minutes = max(1, round(slowest * 12 / 60)) if cases else 0
        cost = round(len(cases) * live_cost_per_case(session), 2)
        note = ("A live run calls the real Gemini model for every case, and a second model call "
                "judges the answer. It costs money; the figure is an estimate.")
    else:
        minutes = 1 if cases else 0
        cost = None
        note = "A scripted run uses a fake, scripted model: free and about a minute."
    return {
        "engine": engine, "cases": len(cases), "by_agent": dict(sorted(by_agent.items())),
        "by_language": dict(sorted(by_language.items())), "estimated_cost_usd": cost,
        "estimated_minutes": minutes, "workers": workers,
        "live_available": has_gemini_api_key(), "busy": eval_jobs.is_busy(),
        "agents": sorted({c.agent for c in every}),
        "languages": sorted({c.language for c in every}),
        "severities": ["CRITICAL", "HIGH", "MEDIUM", "LOW"], "note": note}


# ---------------------------------------------------------------------------- importing
def _combine_status(rows: list[tuple[bool, str]]) -> str:
    from agents.evals.runner import PASS_RATE_BP

    if not rows:
        return "FAILED"
    hard_ok = all(passed for passed, severity in rows if severity in ("HIGH", "CRITICAL"))
    rate = 10000 * sum(passed for passed, _ in rows) // len(rows)
    return "PASSED" if hard_ok and rate >= PASS_RATE_BP else "FAILED"


def import_payloads(session: Session, payloads: list[dict[str, Any]], *,
                    triggered_by: str) -> str:
    """Write one run from the exports of one job (or of a single CLI run). Returns its id."""
    from agents.evals import cases as case_files

    results = [r for p in payloads for r in p.get("results", [])]
    if not results:
        raise ValidationFailed("the evaluation produced no results", code="EVAL_EMPTY")
    specs = {c.key: c for c in case_files.load_cases()}
    unknown = sorted({r["case_key"] for r in results} - set(specs))
    if unknown:
        raise ValidationFailed("results for cases that no longer exist in evals/",
                               code="EVAL_UNKNOWN_CASE", details={"case_keys": unknown[:10]})
    case_files.sync(session, [specs[k] for k in sorted({r["case_key"] for r in results})])
    session.flush()
    case_ids = {c.case_key: c.eval_case_id for c in session.scalars(select(EvalCase))}
    hashes = sorted({h for p in payloads for h in p.get("config_hashes", [])})
    versions = ([v.agent_version_id for v in session.scalars(
        select(AgentVersion).where(AgentVersion.status == "ACTIVE",
                                   AgentVersion.config_hash.in_(hashes)))] if hashes else [])
    starts = [p["started_at"] for p in payloads if p.get("started_at")]
    engine = (payloads[0].get("engine") or "FAKE").upper()
    run = EvalRun(
        eval_run_id=new("eval_run"), engine=engine, model=payloads[0].get("model"),
        agent_version_ids=versions, config_hashes=hashes, git_sha=payloads[0].get("git_sha"),
        total_cases=len(results), passed_cases=sum(bool(r["passed"]) for r in results),
        score_bp=10000 * sum(bool(r["passed"]) for r in results) // len(results),
        status=_combine_status([(bool(r["passed"]), specs[r["case_key"]].severity) for r in results]),
        cost_usd_micros=sum(int(p.get("cost_usd_micros") or 0) for p in payloads),
        triggered_by=triggered_by[:80],
        started_at=datetime.fromisoformat(min(starts)) if starts else datetime.now(timezone.utc),
        finished_at=datetime.now(timezone.utc))
    session.add(run)
    session.flush()
    for r in results:
        session.add(EvalResult(
            eval_result_id=new("eval_result"), eval_run_id=run.eval_run_id,
            eval_case_id=case_ids[r["case_key"]], passed=bool(r["passed"]),
            score_bp=int(r.get("score_bp") or 0), actual=r.get("actual"),
            failure_reason=r.get("failure_reason"), evaluator=r.get("evaluator") or "AUTO",
            latency_ms=r.get("latency_ms"), input_tokens=int(r.get("input_tokens") or 0),
            output_tokens=int(r.get("output_tokens") or 0)))
    session.flush()
    return run.eval_run_id
