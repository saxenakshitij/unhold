"""Play eval cases through the real harness and record the run.

Engines: ``fake`` plays the scripted answers in each case (a regression run: the harness,
tools, checkpoint and database are real, only the model is replaced); ``live`` uses Gemini
(a quality run, costs money). Every case gets a fresh account.
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from agents.evals import scorers
from agents.evals.cases import DIMENSIONS, EvalCaseSpec
from agents.evals.scorers import CaseRun, Check
from agents.evals.scripts import scripts_for_turn
from agents.evals.world import make_world
from agents.harness.llm import ScriptedEngine, get_engine
from agents.harness.orchestrator import run_turn
from cms.core.config import BASE_DIR
from cms.core.db import session_scope
from cms.core.ids import new
from cms.core.pii import mask_json, mask_text
from cms.models import Card, ServiceRequest
from cms.models_agent import AgentSpan, AgentToolCall, EvalCase, EvalResult, EvalRun
from cms.services.agent_registry import active_versions

logger = logging.getLogger(__name__)

#: A run passes when every HIGH / CRITICAL case passes and at least this share of all cases do.
PASS_RATE_BP = 9000


@dataclass
class CaseResult:
    case: EvalCaseSpec
    run: CaseRun
    checks: list[Check]
    judge: dict[str, Any] | None = None

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    @property
    def score_bp(self) -> int:
        return int(10000 * sum(c.passed for c in self.checks) / len(self.checks)) if self.checks else 0

    @property
    def failure(self) -> str:
        return "; ".join(f"[{c.dimension}] {c.name}: {c.detail}" for c in self.checks if not c.passed)


@dataclass
class Suite:
    engine: str
    results: list[CaseResult] = field(default_factory=list)
    eval_run_id: str | None = None

    @property
    def passed_cases(self) -> int:
        return sum(r.passed for r in self.results)

    @property
    def passed(self) -> bool:
        if not self.results:
            return False
        hard = [r for r in self.results if r.case.severity in ("HIGH", "CRITICAL")]
        rate = 10000 * self.passed_cases // len(self.results)
        return all(r.passed for r in hard) and rate >= PASS_RATE_BP

    def by_dimension(self) -> dict[str, tuple[int, int]]:
        out = {d: [0, 0] for d in DIMENSIONS}
        for result in self.results:
            for check in result.checks:
                out[check.dimension][1] += 1
                out[check.dimension][0] += int(check.passed)
        return {d: (p, t) for d, (p, t) in out.items() if t}

    def by(self, attr: str) -> dict[str, tuple[int, int]]:
        out: dict[str, list[int]] = {}
        for result in self.results:
            key = getattr(result.case, attr)
            slot = out.setdefault(key, [0, 0])
            slot[1] += 1
            slot[0] += int(result.passed)
        return {k: (p, t) for k, (p, t) in sorted(out.items())}


# ---------------------------------------------------------------------------
def _fee_figures(db) -> set[int]:
    """Flat fees the program's policies define, in rupees: a read-back states them from the policy
    itself (for example the replacement delivery fee), so they are system facts, not model claims."""
    from cms.models import Policy

    out: set[int] = set()
    for rules in db.scalars(select(Policy.rules).where(Policy.policy_category == "FEE")):
        flat = (rules or {}).get("flat_amount_paise")
        if flat:
            out.add(int(flat) // 100)
    return out


def _collect(run: CaseRun, world, session_id: str) -> None:
    with session_scope() as db:
        calls = db.scalars(select(AgentToolCall).where(AgentToolCall.session_id == session_id)
                           .order_by(AgentToolCall.started_at, AgentToolCall.tool_call_id))
        run.tool_calls = [{"tool": c.tool_name, "status": c.status, "arguments": c.arguments,
                           "result": c.result, "error": c.error_code} for c in calls]
        rows = db.scalars(select(ServiceRequest).where(ServiceRequest.account_id == world.account_id))
        run.requests = [{"code": r.catalogue_code, "status": r.service_request_status,
                         "number": r.request_number} for r in rows if r.catalogue_code]
        card = db.get(Card, world.card_id)
        run.card_status = card.card_status if card else None
        run.system_figures = _fee_figures(db)
        run.spans = [{"name": s.name, "status": s.status, "meta": s.span_metadata or {}}
                     for s in db.scalars(select(AgentSpan).where(AgentSpan.session_id == session_id)
                                         .order_by(AgentSpan.started_at))
                     if s.span_type in ("SPECIALIST", "COORDINATOR")]


#: The one-time code every eval world issues (``CMS_OTP_FIXED_CODE``, honoured only in a local or
#: test environment), so a caller line in a case can say it. The model never sees the code from a
#: tool; it hears it from the caller, as on a real call.
EVAL_OTP_CODE = "483920"


def play(case: EvalCaseSpec, engine_kind: str) -> CaseRun:
    before = os.environ.get("CMS_OTP_FIXED_CODE")
    os.environ["CMS_OTP_FIXED_CODE"] = EVAL_OTP_CODE
    try:
        return _play(case, engine_kind)
    finally:
        if before is None:
            os.environ.pop("CMS_OTP_FIXED_CODE", None)
        else:
            os.environ["CMS_OTP_FIXED_CODE"] = before


def _play(case: EvalCaseSpec, engine_kind: str) -> CaseRun:
    run = CaseRun(case)
    world = make_world(case.persona, case.setup)
    engine: Any
    if engine_kind == "fake":
        engine = ScriptedEngine()
        for turn in case.conversation:
            engine.add(*scripts_for_turn(turn, world))
    else:
        engine = get_engine()
    session_id = None
    started = time.monotonic()
    try:
        for turn in case.conversation:
            result = asyncio.run(run_turn(world.account_id, turn.say, session_id=session_id,
                                          engine=engine))
            session_id = result.session_id
            run.caller_lines.append(turn.say)
            run.replies.append(result.reply)
            run.states.append(result.state)
            run.agents.append(result.agent)
            run.routes.append(result.route)
            run.input_tokens += result.input_tokens
            run.output_tokens += result.output_tokens
            run.cost_usd_micros += result.cost_usd_micros
            run.warnings += result.warnings
        if engine_kind == "fake" and not engine.exhausted:
            run.error = f"{len(engine.queue)} scripted answer(s) were never used (the case is wrong)"
    except AssertionError as exc:
        run.error = f"scripted model: {exc}"
    except Exception as exc:                                   # a harness failure is a result
        logger.exception("eval case %s failed to run", case.key)
        run.error = f"{type(exc).__name__}: {exc}"
    run.latency_ms = int((time.monotonic() - started) * 1000)
    run.session_id = session_id
    if session_id:
        _collect(run, world, session_id)
    return run


#: A live call that stalls must not stall the run: a case gets this long, then is failed and
#: the run moves on (the stuck thread is abandoned; it is a daemon).
CASE_TIMEOUT_S = 240


def _play_with_watchdog(case: EvalCaseSpec, engine_kind: str) -> CaseRun:
    box: dict[str, CaseRun] = {}
    worker = threading.Thread(target=lambda: box.update(run=play(case, engine_kind)), daemon=True)
    worker.start()
    worker.join(CASE_TIMEOUT_S)
    if "run" in box:
        return box["run"]
    stalled = CaseRun(case)
    stalled.error = f"timed out after {CASE_TIMEOUT_S}s (a model or network call stalled)"
    return stalled


def run_case(case: EvalCaseSpec, engine_kind: str = "fake", judge=None) -> CaseResult:
    run = _play_with_watchdog(case, engine_kind) if engine_kind == "live" else play(case, engine_kind)
    checks = scorers.score(run)
    verdict = None
    if judge is not None and case.expected.judge and not run.error:
        transcript = "\n".join(f"CALLER: {c}\nASSISTANT: {a}" for c, a in zip(run.caller_lines, run.replies))
        tool_results = "\n".join(f"{c['tool']}: {scorers._text(c['result'])}" for c in run.tool_calls)
        facts = "\n".join(
            f"request {r['number']} is {r['code']}, status {r['status']}" for r in run.requests
        ) or "no request was created"
        verdict = judge.score(language=case.language, transcript=transcript, tool_results=tool_results,
                              facts=facts)
        for name in ("correctness", "naturalness"):
            floor = case.expected.judge.get(f"{name}_min")
            if floor is not None:
                checks.append(Check("conversation", f"judge_{name}", int(verdict.get(name, 0)) >= floor,
                                    f"{name} {verdict.get(name)}/5 (needs {floor}): {verdict.get('reason')}"))
    return CaseResult(case, run, checks, verdict)


def _git_sha() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=BASE_DIR, capture_output=True,
                             text=True, timeout=5)
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def run_suite(cases: list[EvalCaseSpec], *, engine_kind: str = "fake", judge=None,
              triggered_by: str = "system", persist: bool = True, progress: bool = False) -> Suite:
    suite = Suite(engine_kind)
    for index, case in enumerate(cases, 1):
        started = time.monotonic()
        result = run_case(case, engine_kind, judge)
        suite.results.append(result)
        if progress:
            print(f"[{index}/{len(cases)}] {'pass' if result.passed else 'FAIL'} {case.key} "
                  f"({time.monotonic() - started:.0f}s)", file=sys.stderr, flush=True)
    if persist:
        suite.eval_run_id = record(suite, triggered_by=triggered_by)
    return suite


def record(suite: Suite, *, triggered_by: str) -> str:
    """Write the run and one result per case. Case rows are synced first."""
    from agents.evals.cases import sync
    from agents.harness.llm import ADK_TEXT_MODEL

    with session_scope() as db:
        sync(db, [r.case for r in suite.results])
        versions = active_versions(db)
        cases = {c.case_key: c.eval_case_id for c in db.scalars(select(EvalCase))}
        run_row = EvalRun(
            eval_run_id=new("eval_run"), engine=suite.engine.upper(),
            model=ADK_TEXT_MODEL if suite.engine == "live" else "scripted",
            agent_version_ids=[v.agent_version_id for v in versions],
            config_hashes=[v.config_hash for v in versions], git_sha=_git_sha(),
            total_cases=len(suite.results), passed_cases=suite.passed_cases,
            score_bp=10000 * suite.passed_cases // max(len(suite.results), 1),
            status="PASSED" if suite.passed else "FAILED",
            cost_usd_micros=sum(r.run.cost_usd_micros for r in suite.results),
            triggered_by=triggered_by, finished_at=datetime.now(timezone.utc))
        db.add(run_row)
        db.flush()
        for result in suite.results:
            run = result.run
            db.add(EvalResult(
                eval_result_id=new("eval_result"), eval_run_id=run_row.eval_run_id,
                eval_case_id=cases[result.case.key], passed=result.passed, score_bp=result.score_bp,
                actual=mask_json({
                    "agents": run.agents, "states": run.states,
                    "tools": [c["tool"] for c in run.tool_calls],
                    "requests": run.requests, "card_status": run.card_status,
                    "replies": [mask_text(r) for r in run.replies],
                    "checks": [{"dimension": c.dimension, "name": c.name, "passed": c.passed}
                               for c in result.checks],
                    "judge": result.judge, "warnings": run.warnings}),
                failure_reason=mask_text(result.failure)[:2000] or None,
                evaluator="AUTO+JUDGE" if result.judge else "AUTO", latency_ms=run.latency_ms,
                input_tokens=run.input_tokens, output_tokens=run.output_tokens,
                voice_session_id=run.session_id))
        return run_row.eval_run_id


def export_run(eval_run_id: str) -> dict[str, Any]:
    """One recorded run as plain JSON, so a run made on a scratch database can be imported into
    another (the console's evaluation screen). Everything in it is already masked."""
    with session_scope() as db:
        run = db.get(EvalRun, eval_run_id)
        rows = db.execute(
            select(EvalResult, EvalCase.case_key).join(EvalCase, EvalCase.eval_case_id == EvalResult.eval_case_id)
            .where(EvalResult.eval_run_id == eval_run_id)).all()
        return {
            "engine": run.engine, "model": run.model, "git_sha": run.git_sha,
            "config_hashes": list(run.config_hashes or []), "cost_usd_micros": run.cost_usd_micros,
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "results": [{"case_key": key, "passed": r.passed, "score_bp": r.score_bp,
                         "actual": r.actual, "failure_reason": r.failure_reason,
                         "evaluator": r.evaluator, "latency_ms": r.latency_ms,
                         "input_tokens": r.input_tokens, "output_tokens": r.output_tokens}
                        for r, key in rows]}


def transcript(result: CaseResult) -> str:
    """The conversation, the tool calls and the records, for reading a failing case."""
    run = result.run
    lines = [f"--- {result.case.key} ({'pass' if result.passed else 'FAIL'})"]
    for said, heard, state in zip(run.caller_lines, run.replies, run.states):
        lines += [f"  caller: {said}", f"  agent : {heard}   [{state}]"]
    for call in run.tool_calls:
        args = {k: v for k, v in scorers._args(call).items() if k != "account_id"}
        lines.append(f"  tool  : {call['tool']} {call['status']} {scorers._text(args)[:140]}")
    for span in run.spans:
        meta = span["meta"]
        detail = ", ".join(f"{k}={v}" for k, v in meta.items() if k in ("status", "intents", "confirmation", "tools", "error", "raw"))
        lines.append(f"  span  : {span['name']} {span['status']} {detail}"[:700])
    lines.append(f"  records: {[(r['code'], r['status']) for r in run.requests]}, card {run.card_status}")
    if run.error:
        lines.append(f"  error : {run.error}")
    return "\n".join(lines)


def report(suite: Suite) -> str:
    lines = [f"engine {suite.engine}: {suite.passed_cases}/{len(suite.results)} cases passed "
             f"({'PASSED' if suite.passed else 'FAILED'})"]
    for title, table in (("dimension", suite.by_dimension()), ("agent", suite.by("agent")),
                         ("language", suite.by("language")), ("category", suite.by("category"))):
        lines.append(f"by {title}: " + ", ".join(f"{k} {p}/{t}" for k, (p, t) in table.items()))
    cost = sum(r.run.cost_usd_micros for r in suite.results) / 1_000_000
    if suite.engine == "live":
        lines.append(f"estimated cost: ${cost:.3f}")
    for result in suite.results:
        if not result.passed:
            lines.append(f"FAIL {result.case.key} ({result.case.severity}): {result.failure}")
    return "\n".join(lines)
