"""Start an evaluation from the console and follow it.

A run is never played inside the server: the eval cases create accounts, cards and requests, and
they must not touch the demo data. So a job starts ``scripts/run_evals.py`` as a child process
for each agent (each on its own scratch database, a few at a time), follows the progress lines
they print, and when all have finished imports the exports as ONE run into this database
(``cms.services.eval_runs.import_payloads``).

One job at a time. The job lives in memory: restarting the server while a run is going loses the
progress (the child processes are stopped with the server and nothing is recorded).
Live runs cost real money, so the API refuses one that is not explicitly confirmed.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cms.core.config import BASE_DIR
from cms.core.db import session_scope
from cms.core.errors import Conflict, ValidationFailed
from cms.core.ids import new

logger = logging.getLogger(__name__)

#: how many agents' cases are played at the same time
CONCURRENCY = 4
_REPORT_LINES = ("engine ", "by dimension", "by agent", "by language", "by category", "recorded as",
                 "estimated cost", "FAIL ")
_PROGRESS = re.compile(r"^\[(\d+)/(\d+)\]\s+(pass|FAIL)\s+(\S+)")

_lock = threading.Lock()
_job: "Job | None" = None


class Job:
    def __init__(self, engine: str, scope: str, total: int, partitions: list[str], actor: str,
                 filters: dict[str, str | None]):
        self.job_id = new("eval_job")
        self.engine = engine
        self.scope = scope
        self.total = total
        self.partitions = partitions
        self.actor = actor
        self.filters = filters
        self.status = "RUNNING"
        self.done = 0
        self.current_case = ""
        self.started_at = datetime.now(timezone.utc)
        self.finished_at: datetime | None = None
        self.eval_run_id: str | None = None
        self.error: str | None = None
        self.log: deque[str] = deque(maxlen=40)
        self.stop = threading.Event()           # set to end the run early (cancel or a failure)
        self.user_cancelled = False
        self.procs: dict[str, subprocess.Popen] = {}
        self.partition_done: dict[str, int] = {}

    def as_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id, "engine": self.engine, "scope": self.scope,
            "status": self.status, "done": self.done, "total": self.total,
            "current_case": self.current_case, "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "eval_run_id": self.eval_run_id, "error": self.error, "log_tail": list(self.log),
            "triggered_by": self.actor}


def is_busy() -> bool:
    with _lock:
        return _job is not None and _job.status == "RUNNING"


def current() -> dict[str, Any] | None:
    with _lock:
        return _job.as_dict() if _job else None


def get(job_id: str) -> dict[str, Any] | None:
    with _lock:
        return _job.as_dict() if _job and _job.job_id == job_id else None


def build_command(agent: str, engine: str, language: str | None, severity: str | None,
                  out_path: str) -> list[str]:
    """The child process for one agent. A seam: the tests replace it with a tiny stub."""
    cmd = [sys.executable, str(Path(BASE_DIR) / "scripts" / "run_evals.py"), "--engine", engine,
           "--agent", agent, "--export-json", out_path]
    if language:
        cmd += ["--language", language]
    if severity:
        cmd += ["--severity", severity]
    return cmd


def start(*, engine: str, agent: str | None, language: str | None, severity: str | None,
          confirm_live: bool, actor: str) -> dict[str, Any]:
    from agents.config import has_gemini_api_key
    from cms.services.eval_runs import select_cases

    global _job
    engine = "live" if engine == "live" else "fake"
    if engine == "live":
        if not confirm_live:
            raise ValidationFailed("a live run costs money: it has to be confirmed",
                                   code="EVAL_LIVE_NOT_CONFIRMED")
        if not has_gemini_api_key():
            raise ValidationFailed("a live run needs GEMINI_API_KEY on the server",
                                   code="EVAL_LIVE_NO_KEY")
    cases = select_cases(agent=agent, language=language, severity=severity, engine=engine)
    if not cases:
        raise ValidationFailed("no evaluation cases match those filters", code="EVAL_NO_CASES")
    partitions = sorted({c.agent for c in cases})
    with _lock:
        if _job is not None and _job.status == "RUNNING":
            raise Conflict("an evaluation is already running", code="EVAL_BUSY",
                           details={"job_id": _job.job_id})
        scope = agent or "all agents"
        job = Job(engine, scope, len(cases), partitions, actor,
                  {"agent": agent, "language": language, "severity": severity})
        _job = job
    threading.Thread(target=_drive, args=(job,), name=f"eval-{job.job_id}", daemon=True).start()
    return job.as_dict()


def cancel(job_id: str) -> dict[str, Any]:
    with _lock:
        job = _job
    if job is None or job.job_id != job_id:
        raise Conflict("that evaluation is not the current one", code="EVAL_JOB_UNKNOWN")
    if job.status == "RUNNING":
        job.user_cancelled = True
        job.stop.set()
        _stop_children(job)
    return job.as_dict()


# ---------------------------------------------------------------------------- the run itself
def _read(job: Job, partition: str, proc: subprocess.Popen) -> None:
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.rstrip()
        if not line:
            continue
        match = _PROGRESS.match(line)
        if match:
            job.partition_done[partition] = int(match.group(1))
            job.done = sum(job.partition_done.values())
            job.current_case = match.group(4)
            if match.group(3) == "FAIL":
                job.log.append(f"FAIL {match.group(4)}")
        elif not line.startswith(_REPORT_LINES):      # the run's own summary is shown by the screen
            job.log.append(f"{partition}: {line}"[:300])


def _stop_children(job: Job) -> None:
    for proc in list(job.procs.values()):
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass


def _play(job: Job, partition: str, workdir: str) -> dict[str, Any] | None:
    if job.stop.is_set():
        return None
    out = str(Path(workdir) / f"{partition}.json")
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    cmd = build_command(partition, job.engine, job.filters["language"], job.filters["severity"], out)
    proc = subprocess.Popen(cmd, cwd=str(BASE_DIR), env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1)
    job.procs[partition] = proc
    _read(job, partition, proc)
    proc.wait()
    if job.stop.is_set():
        return None
    path = Path(out)
    if not path.exists():
        raise RuntimeError(f"{partition} produced no result (exit code {proc.returncode}); "
                           f"last lines: {' | '.join(list(job.log)[-3:])}")
    return json.loads(path.read_text(encoding="utf-8"))


def _drive(job: Job) -> None:
    from cms.services.eval_runs import import_payloads

    failure: Exception | None = None
    try:
        with tempfile.TemporaryDirectory(prefix="evals_") as workdir:
            payloads: list[dict[str, Any]] = []
            with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
                futures = [pool.submit(_play, job, p, workdir) for p in job.partitions]
                for future in futures:
                    try:
                        payload = future.result()
                    except Exception as exc:          # noqa: BLE001 - reported on the job
                        failure = failure or exc
                        job.stop.set()                 # the run cannot complete: stop the others
                        _stop_children(job)
                        continue
                    if payload:
                        payloads.append(payload)
            if failure is not None:
                raise failure
            if job.user_cancelled:
                job.status = "CANCELLED"
            else:
                with session_scope() as session:
                    job.eval_run_id = import_payloads(
                        session, payloads, triggered_by=f"console:{job.actor}")
                job.done = job.total
                job.status = "DONE"
    except Exception as exc:                          # noqa: BLE001
        logger.exception("evaluation job %s failed", job.job_id)
        job.error = str(exc)[:600]
        job.status = "FAILED"
    finally:
        job.finished_at = datetime.now(timezone.utc)
        job.current_case = ""
        _stop_children(job)


def wait_until_finished(timeout: float = 60.0) -> None:
    """For tests: block until the current job is no longer running."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not is_busy():
            return
        time.sleep(0.05)
