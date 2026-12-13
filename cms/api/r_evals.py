"""Agent evaluations: the runs, their results, and starting a new run from the console.

Reading needs ``evals.view_evals``. Starting a scripted run needs ``evals.run_evals``; a live run
(the real model, which costs money) needs ``evals.run_evals_live`` and an explicit confirmation.
A run is played on a scratch database by a child process (see ``cms.services.eval_jobs``), so it
never touches the demo data, and only its results are copied in here.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from cms.api.deps import actor, db
from cms.core import security
from cms.core.security import Forbidden, permissions_for
from cms.services import eval_jobs, eval_runs

router = APIRouter(prefix="/unhold/evals", tags=["Unhold"])


class JobStart(BaseModel):
    engine: str = "fake"
    agent: str | None = None
    language: str | None = None
    severity: str | None = None
    confirm_live: bool = False


def _need(session: Session, who: str, feature: str) -> None:
    """A feature check inside the route (the route rule only knows 'either run feature')."""
    if not security.settings.enforce_rbac:        # read at call time, like the other guards
        return
    module = permissions_for(session, who).get("evals", {})
    if not (module.get("enabled") and (module.get("features") or {}).get(feature)):
        raise Forbidden(f"{who} does not have evals.{feature}",
                        details={"module": "evals", "feature": feature, "actor": who})


@router.get("/plan", summary="What a run with these filters would play, and what it would cost")
def plan(engine: str = "fake", agent: str | None = None, language: str | None = None,
         severity: str | None = None, session: Session = Depends(db)):
    return eval_runs.plan(session, engine=engine, agent=agent or None, language=language or None,
                          severity=severity or None, concurrency=eval_jobs.CONCURRENCY)


@router.get("/runs", summary="Evaluation runs, newest first")
def runs(engine: str | None = None, agent: str | None = None, limit: int = Query(50, le=200),
         session: Session = Depends(db)):
    items = eval_runs.list_runs(session, engine=engine, agent=agent, limit=limit)
    return {"items": items, "count": len(items)}


@router.get("/runs/{run_id}", summary="One run: its breakdowns and its failures")
def run_detail(run_id: str, session: Session = Depends(db)):
    return eval_runs.run_detail(session, run_id)


@router.get("/runs/{run_id}/results", summary="The cases of a run, filterable")
def run_results(run_id: str, status: str = "all", agent: str | None = None,
                language: str | None = None, severity: str | None = None, q: str | None = None,
                limit: int = Query(50, le=200), offset: int = Query(0, ge=0),
                session: Session = Depends(db)):
    return eval_runs.run_results(session, run_id, status=status, agent=agent or None,
                                 language=language or None, severity=severity or None, q=q,
                                 limit=limit, offset=offset)


@router.get("/runs/{run_id}/results/{case_key}", summary="One case of a run, with its conversation")
def case_detail(run_id: str, case_key: str, session: Session = Depends(db)):
    return eval_runs.case_detail(session, run_id, case_key)


@router.get("/compare", summary="What changed between two runs (a = baseline, b = later)")
def compare(a: str, b: str, session: Session = Depends(db)):
    return eval_runs.compare(session, a, b)


@router.get("/trend", summary="Pass rate over time, overall and per agent")
def trend(engine: str | None = None, limit: int = Query(30, le=200), session: Session = Depends(db)):
    return eval_runs.trend(session, engine=engine, limit=limit)


@router.get("/jobs/current", summary="The latest evaluation job, running or finished")
def job_current():
    return {"job": eval_jobs.current()}


@router.post("/jobs", summary="Start an evaluation run (live runs cost money and need confirmation)")
def job_start(payload: JobStart, session: Session = Depends(db), who: str = Depends(actor)):
    live = payload.engine == "live"
    _need(session, who, "run_evals_live" if live else "run_evals")
    return eval_jobs.start(engine=payload.engine, agent=payload.agent or None,
                           language=payload.language or None, severity=payload.severity or None,
                           confirm_live=payload.confirm_live, actor=who)


@router.post("/jobs/{job_id}/cancel", summary="Stop the running evaluation")
def job_cancel(job_id: str, session: Session = Depends(db), who: str = Depends(actor)):
    _need(session, who, "run_evals")
    return eval_jobs.cancel(job_id)
