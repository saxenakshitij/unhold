"""Eval cases: the YAML format, loading, validation and the sync to ``eval_case``."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from cms.core.config import BASE_DIR
from cms.core.ids import new

EVALS_DIR = BASE_DIR / "evals"

DIMENSIONS = ("intent", "workflow", "tools", "policy", "resolution", "conversation")
CATEGORIES = ("positive", "negative", "edge", "adversarial")
SEVERITIES = ("LOW", "MEDIUM", "HIGH", "CRITICAL")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Persona(_Strict):
    dob: str = "1990-04-12"
    mobile: str = "9999999999"
    card_last4: str = "4242"
    name: str = "Test User"
    father_name: str = "Rajesh Sharma"


class Turn(_Strict):
    say: str = Field(min_length=1, max_length=2000)
    #: Scripted-model answers (regression runs). A live run ignores them.
    coordinator: dict[str, Any] | None = None
    specialist: dict[str, Any] | None = None
    compose: str | None = None


class ExpectedRequest(_Strict):
    code: str | None = None
    #: any of these counts (codes the catalogue leaves overlapping, such as SET and UPDATE)
    code_in: list[str] | None = None
    count: int = 1

    @model_validator(mode="after")
    def _one_of(self) -> "ExpectedRequest":
        if bool(self.code) == bool(self.code_in):
            raise ValueError("give exactly one of code / code_in")
        return self

    @property
    def codes(self) -> set[str]:
        return {self.code} if self.code else set(self.code_in or [])
    status_in: list[str] | None = None


class Expected(_Strict):
    route: list[str] = Field(default_factory=list)
    #: the coordinator must name at least one of these codes, and none of the forbidden ones,
    #: for this caller's request (what separates "block her card" from "issue her a card")
    intents_any: list[str] = Field(default_factory=list)
    forbidden_intents: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    forbidden_tools: list[str] = Field(default_factory=list)
    args: dict[str, dict[str, Any]] = Field(default_factory=dict)
    requests: list[ExpectedRequest] = Field(default_factory=list)
    no_requests: list[str] = Field(default_factory=list)
    final_state: str | None = None
    card_status: str | None = None
    reply_must: list[str] = Field(default_factory=list)
    reply_must_not: list[str] = Field(default_factory=list)
    reference_spoken: bool = False
    max_turns: int | None = None
    max_questions: int | None = None
    judge: dict[str, int] | None = None


class EvalCaseSpec(_Strict):
    key: str = Field(pattern=r"^[a-z0-9_.\-]{3,80}$")
    agent: str
    journey: str = Field(pattern=r"^[a-z_]+\.[a-z0-9_]+$")
    category: Literal["positive", "negative", "edge", "adversarial"]
    language: str = "en-IN"
    severity: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"] = "MEDIUM"
    scenario: str = Field(min_length=5, max_length=240)
    persona: Persona = Field(default_factory=Persona)
    setup: list[str] = Field(default_factory=list)
    conversation: list[Turn] = Field(min_length=1)
    expected: Expected
    tags: list[str] = Field(default_factory=list)

    def content(self) -> dict[str, Any]:
        return json.loads(self.model_dump_json())

    @property
    def content_hash(self) -> str:
        blob = json.dumps(self.content(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class CaseFileError(ValueError):
    pass


def load_file(path: Path) -> list[EvalCaseSpec]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    items = raw.get("cases") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise CaseFileError(f"{path.name}: expected a 'cases' list")
    cases = []
    for index, item in enumerate(items, 1):
        try:
            cases.append(EvalCaseSpec.model_validate(item))
        except ValidationError as exc:
            raise CaseFileError(f"{path.name} case {index}: {exc.errors()[0]['msg']} "
                                f"at {'/'.join(str(p) for p in exc.errors()[0]['loc'])}") from exc
    return cases


def load_cases(*, agent: str | None = None, root: Path | None = None) -> list[EvalCaseSpec]:
    root = root or EVALS_DIR
    cases: list[EvalCaseSpec] = []
    for path in sorted(root.glob("*/*.yaml")):
        if agent and path.parent.name != agent:
            continue
        cases.extend(load_file(path))
    seen: set[str] = set()
    for case in cases:
        if case.key in seen:
            raise CaseFileError(f"duplicate case key {case.key}")
        seen.add(case.key)
        if case.agent not in {p.name for p in root.iterdir() if p.is_dir()}:
            raise CaseFileError(f"{case.key}: agent {case.agent} has no folder in evals/")
    return cases


def sync(session, cases: list[EvalCaseSpec]) -> dict[str, int]:
    """Upsert the cases into ``eval_case`` (the files win)."""
    from sqlalchemy import select

    from cms.models_agent import EvalCase

    counts = {"created": 0, "updated": 0, "unchanged": 0}
    rows = {r.case_key: r for r in session.scalars(select(EvalCase))}
    for case in cases:
        row = rows.get(case.key)
        fields = dict(agent_code=case.agent, category=case.category, scenario=case.scenario,
                      persona=case.persona.name, language=case.language,
                      conversation=[t.say for t in case.conversation],
                      expected=case.expected.model_dump(), pass_criteria=case.journey,
                      severity=case.severity, tags=case.tags, source="MANUAL",
                      content_hash=case.content_hash)
        if row is None:
            session.add(EvalCase(eval_case_id=new("eval_case"), case_key=case.key, **fields))
            counts["created"] += 1
        elif row.content_hash != case.content_hash:
            for k, v in fields.items():
                setattr(row, k, v)
            counts["updated"] += 1
        else:
            counts["unchanged"] += 1
    session.flush()
    return counts
