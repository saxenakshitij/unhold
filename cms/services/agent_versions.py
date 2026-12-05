"""Agent releases: draft, validate, activate, roll back.

``agent_version`` is the release unit. Activation is one transaction:

1. validate the candidate (config schema, tools, pinned prompts, owned codes);
2. require a PASSED evaluation run that covers this exact config hash;
3. require a different person from the author (maker-checker);
4. retire the current ACTIVE version and activate the new one together;
5. record who, when, and which evaluation run approved it, in an ``operation``.

The partial unique index on ``agent_version`` makes a concurrent double activation
fail in the database, not just in this service. The service only flushes: the caller
owns the commit, so a failed activation leaves the previous version in place.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agents.harness import locale
from agents.tool_contracts import BY_NAME
from cms.core.errors import Conflict, IllegalState, NotFound, ValidationFailed
from cms.core.ids import new
from cms.domain.catalogue import BY_CODE
from cms.models import VoiceAgent
from cms.domain import request_specs
from cms.models_agent import AgentVersion, EvalRun, RequestSpec, ToolContract
from cms.services import prompt_components
from cms.services.agent_registry import code_owners, config_hash
from cms.services.ledger import OperationService

REQUIRED_CONFIG = ("model", "owns_codes", "tools", "requires_verification",
                   "prompt_components", "locales", "specs")


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AgentVersionService:
    def __init__(self, session: Session):
        self.session = session
        self.ops = OperationService(session)

    # -- lookup ---------------------------------------------------------------
    def agent(self, agent_code: str) -> VoiceAgent:
        agent = self.session.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == agent_code))
        if not agent:
            raise NotFound("agent not found", details={"agent_code": agent_code})
        return agent

    def get(self, agent_version_id: str) -> AgentVersion:
        version = self.session.get(AgentVersion, agent_version_id)
        if not version:
            raise NotFound("agent version not found",
                           details={"agent_version_id": agent_version_id})
        return version

    def active(self, agent_code: str) -> AgentVersion | None:
        agent = self.agent(agent_code)
        return self.session.scalar(select(AgentVersion).where(
            AgentVersion.voice_agent_id == agent.voice_agent_id,
            AgentVersion.status == "ACTIVE"))

    # -- drafting -------------------------------------------------------------
    def create_draft(self, agent_code: str, config: dict[str, Any], *, actor: str,
                     change_note: str | None = None) -> AgentVersion:
        agent = self.agent(agent_code)
        latest = self.session.scalar(
            select(AgentVersion.version).where(AgentVersion.voice_agent_id == agent.voice_agent_id)
            .order_by(AgentVersion.version.desc()).limit(1)) or 0
        version = AgentVersion(
            agent_version_id=new("agent_version"), voice_agent_id=agent.voice_agent_id,
            version=latest + 1, status="DRAFT", config=config,
            config_hash=config_hash(config), created_by=actor, change_note=change_note)
        self.session.add(version)
        self.session.flush()
        return version

    def update_draft(self, agent_version_id: str, config: dict[str, Any]) -> AgentVersion:
        version = self.get(agent_version_id)
        if version.status != "DRAFT":
            raise IllegalState("only a DRAFT version can be edited", code="VERSION_IMMUTABLE",
                               details={"status": version.status})
        version.config, version.config_hash = config, config_hash(config)
        self.session.flush()
        return version

    # -- validation -----------------------------------------------------------
    def problems(self, version: AgentVersion) -> list[str]:
        """Everything wrong with this version, without changing it."""
        config, found = version.config or {}, []
        for key in REQUIRED_CONFIG:
            if key not in config:
                found.append(f"config is missing '{key}'")
        if found:
            return found

        for code in config["owns_codes"]:
            if code not in BY_CODE:
                found.append(f"unknown catalogue code {code}")

        contracts = {c.tool_name: c for c in self.session.scalars(select(ToolContract))}
        for tool in config["tools"]:
            row, defn = contracts.get(tool), BY_NAME.get(tool)
            if row is None or defn is None:
                found.append(f"tool {tool} has no published contract")
            elif row.content_hash != defn.content_hash():
                found.append(f"tool {tool}: published contract is stale")
            elif row.status != "ACTIVE":
                found.append(f"tool {tool} is {row.status}, not implemented yet")

        found.extend(self._locale_problems(config))
        found.extend(self._spec_problems(config))
        found.extend(prompt_components.pin_problems(
            self.session, version, self.session.get(VoiceAgent, version.voice_agent_id)))

        found.extend(self._ownership_problems(version))
        return found

    def _spec_problems(self, config: dict[str, Any]) -> list[str]:
        """Every owned request with a specification pins it at its current, published hash."""
        found: list[str] = []
        pinned = config.get("specs") or {}
        current = request_specs.load_all()
        published = {(r.code, r.content_hash) for r in self.session.scalars(select(RequestSpec))}
        for code in config.get("owns_codes", []):
            spec = current.get(code)
            if spec is None:
                if request_specs.COVERAGE_COMPLETE:
                    found.append(f"{code} has no request specification")
                continue
            if code not in pinned:
                found.append(f"specification for {code} is not pinned")
            elif pinned[code] != spec.hash:
                found.append(f"specification for {code} changed since this version pinned it")
            elif (code, pinned[code]) not in published:
                found.append(f"specification for {code} is not published; run the sync")
            found.extend(request_specs.spec_problems(spec))
        for code in pinned:
            if code not in config.get("owns_codes", []):
                found.append(f"specification for {code} is pinned but the agent does not own it")
        return found

    @staticmethod
    def _locale_problems(config: dict[str, Any]) -> list[str]:
        """Each language the agent speaks needs a complete pack, pinned at its current hash."""
        found: list[str] = []
        pinned = config.get("locales") or {}
        for lang in config.get("languages") or []:
            if lang not in locale.ids():
                found.append(f"language {lang} has no locale pack")
                continue
            if lang not in pinned:
                found.append(f"language {lang} is not pinned to a locale pack")
            elif pinned[lang] != locale.pack_hash(lang):
                found.append(f"locale pack {lang} changed since this version pinned it")
            found.extend(f"locale {lang}: {p}" for p in locale.problems(lang))
        return found

    def _ownership_problems(self, version: AgentVersion) -> list[str]:
        """Codes this version would own twice, or would drop from the previous version."""
        found: list[str] = []
        agent = self.session.get(VoiceAgent, version.voice_agent_id)
        direction = agent.direction if agent else "inbound"
        owners = code_owners(self.session, direction=direction)
        mine = set(version.config.get("owns_codes", []))
        for code in mine:
            others = [a for a in owners.get(code, []) if a != agent.agent_code]
            if others:
                found.append(f"{code} is already owned by {sorted(others)}")
        current = self.session.scalar(select(AgentVersion).where(
            AgentVersion.voice_agent_id == version.voice_agent_id,
            AgentVersion.status == "ACTIVE",
            AgentVersion.agent_version_id != version.agent_version_id))
        if current is not None:
            for code in set(current.config.get("owns_codes", [])) - mine:
                found.append(f"{code} would be left without an owner")
        return found

    def validate(self, agent_version_id: str) -> AgentVersion:
        version = self.get(agent_version_id)
        if version.status != "DRAFT":
            raise IllegalState("only a DRAFT version can be validated",
                               details={"status": version.status})
        problems = self.problems(version)
        if problems:
            raise ValidationFailed("agent version is not valid", code="VERSION_INVALID",
                                   details={"problems": problems})
        version.status, version.validated_at = "VALIDATED", _now()
        self.session.flush()
        return version

    def attach_eval(self, agent_version_id: str, eval_run_id: str) -> AgentVersion:
        version = self.get(agent_version_id)
        run = self.session.get(EvalRun, eval_run_id)
        if not run:
            raise NotFound("evaluation run not found", details={"eval_run_id": eval_run_id})
        version.eval_run_id = eval_run_id
        self.session.flush()
        return version

    # -- activation -----------------------------------------------------------
    def activate(self, agent_version_id: str, actor: str) -> dict[str, Any]:
        version = self.get(agent_version_id)
        op, replay = self.ops.begin(
            "AGENT_VERSION_ACTIVATE", f"agentver:activate:{agent_version_id}",
            {"agent_version_id": agent_version_id, "actor": actor}, actor, None)
        if replay is not None:
            return {**replay, "operation_id": op.operation_id, "replayed": True}
        result = self._swap(version, actor, rollback=False)
        self.ops.complete(op, result)
        return {**result, "operation_id": op.operation_id, "replayed": False}

    def rollback(self, agent_code: str, actor: str, approved_by: str) -> dict[str, Any]:
        """Re-activate the most recent RETIRED version. Needs a second person."""
        if approved_by == actor:
            raise IllegalState("a rollback needs a different approver",
                               code="MAKER_CHECKER", details={"actor": actor})
        agent = self.agent(agent_code)
        previous = self.session.scalar(
            select(AgentVersion).where(AgentVersion.voice_agent_id == agent.voice_agent_id,
                                       AgentVersion.status == "RETIRED",
                                       AgentVersion.activated_at.is_not(None))
            .order_by(AgentVersion.retired_at.desc()).limit(1))
        if previous is None:
            raise NotFound("no earlier version to roll back to", details={"agent_code": agent_code})
        op, _ = self.ops.begin(
            "AGENT_VERSION_ROLLBACK", None,
            {"agent_code": agent_code, "to_version": previous.version,
             "actor": actor, "approved_by": approved_by}, actor, None)
        result = self._swap(previous, approved_by, rollback=True)
        self.ops.complete(op, result)
        return {**result, "operation_id": op.operation_id, "replayed": False}

    def _swap(self, version: AgentVersion, actor: str, *, rollback: bool) -> dict[str, Any]:
        if version.status not in ("VALIDATED", "RETIRED"):
            raise IllegalState("only a VALIDATED version can be activated",
                               code="VERSION_NOT_VALIDATED", details={"status": version.status})
        if version.status == "RETIRED" and not rollback:
            raise IllegalState("a retired version can only come back through a rollback",
                               code="VERSION_RETIRED")

        problems = self.problems(version)
        if problems:
            raise ValidationFailed("agent version is not valid", code="VERSION_INVALID",
                                   details={"problems": problems})

        eval_id = version.eval_run_id
        if not rollback and not version.bootstrap:
            run = self.session.get(EvalRun, eval_id) if eval_id else None
            if run is None or run.status != "PASSED":
                raise IllegalState("activation needs a PASSED evaluation run",
                                   code="EVAL_REQUIRED", details={"eval_run_id": eval_id})
            if version.config_hash not in (run.config_hashes or []):
                raise IllegalState("the evaluation run did not cover this exact config",
                                   code="EVAL_MISMATCH",
                                   details={"eval_run_id": eval_id,
                                            "config_hash": version.config_hash})
        if not rollback and actor == version.created_by:
            raise IllegalState("the author cannot activate their own version",
                               code="MAKER_CHECKER", details={"actor": actor})

        retired_id = None
        current = self.session.scalar(select(AgentVersion).where(
            AgentVersion.voice_agent_id == version.voice_agent_id,
            AgentVersion.status == "ACTIVE",
            AgentVersion.agent_version_id != version.agent_version_id))
        now = _now()
        if current is not None:
            current.status, current.retired_at = "RETIRED", now
            retired_id = current.agent_version_id
            # Flush the retirement first so the one-active index never sees two.
            self.session.flush()
        version.status, version.activated_by, version.activated_at = "ACTIVE", actor, now
        version.approved_by, version.retired_at = actor, None
        try:
            self.session.flush()
        except Exception as exc:  # the unique index caught a concurrent activation
            raise Conflict("another version was activated at the same time",
                           code="ACTIVATION_CONFLICT") from exc
        return {"agent_version_id": version.agent_version_id, "version": version.version,
                "retired_version_id": retired_id, "eval_run_id": eval_id,
                "activated_by": actor, "rollback": rollback}
