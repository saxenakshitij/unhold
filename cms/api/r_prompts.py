"""Prompt components, agent versions and the prompt preview.

Prompt text is versioned agent configuration. Drafting needs ``agents.edit_prompts``;
activating a version needs ``agents.activate_version`` *and* a different person from its
author. Until the evaluation runner exists (W9), a version without a PASSED run covering
its exact config cannot be activated, so during development prompts change through the
bootstrap files and ``make reset``.

``POST /unhold/prompts/preview`` runs the same ``assemble`` as the voice harness, read
only and masked.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.api.deps import actor, db
from cms.core.security import require_feature
from cms.models import VoiceAgent
from cms.models_agent import AgentVersion, PromptComponent
from cms.services import prompt_components as pc
from cms.services.agent_versions import AgentVersionService
from cms.services.prompt_manager import assemble

router = APIRouter(prefix="/unhold", tags=["Unhold"])


def _component(c: PromptComponent, agents: dict[str, str], *, body: bool = True) -> dict[str, Any]:
    out = {"prompt_component_id": c.prompt_component_id,
           "agent_code": agents.get(c.voice_agent_id), "type": c.component_type,
           "language": c.language, "version": c.version, "status": c.status,
           "content_hash": c.content_hash, "created_by": c.created_by,
           "change_note": c.change_note, "supersedes_id": c.supersedes_id,
           "created_at": c.created_at.isoformat() if c.created_at else None}
    if body:
        out["content"] = c.content
    return out


def _agents(session: Session) -> dict[str, str]:
    return {a.voice_agent_id: a.agent_code for a in session.scalars(select(VoiceAgent))}


def _version(v: AgentVersion, agents: dict[str, str]) -> dict[str, Any]:
    return {"agent_version_id": v.agent_version_id, "agent_code": agents.get(v.voice_agent_id),
            "version": v.version, "status": v.status, "config_hash": v.config_hash,
            "created_by": v.created_by, "approved_by": v.approved_by,
            "activated_by": v.activated_by, "bootstrap": v.bootstrap,
            "eval_run_id": v.eval_run_id, "change_note": v.change_note,
            "activated_at": v.activated_at.isoformat() if v.activated_at else None,
            "pinned_components": pc.pinned_ids(v.config.get("prompt_components", {})),
            "config": v.config}


# ---- components ---------------------------------------------------------------------
@router.get("/prompts/components", summary="Prompt components, newest version first")
def list_components(agent_code: str | None = None, component_type: str | None = Query(
                    default=None, alias="type"), language: str | None = None,
                    status: str | None = None, session: Session = Depends(db)):
    agents = _agents(session)
    stmt = select(PromptComponent).order_by(PromptComponent.component_type,
                                            PromptComponent.language,
                                            PromptComponent.version.desc())
    if agent_code:
        match = [i for i, c in agents.items() if c == agent_code]
        stmt = stmt.where(PromptComponent.voice_agent_id.in_(match or [""]))
    if component_type:
        stmt = stmt.where(PromptComponent.component_type == component_type)
    if language:
        stmt = stmt.where(PromptComponent.language == language)
    if status:
        stmt = stmt.where(PromptComponent.status == status.upper())
    rows = [_component(c, agents, body=False) for c in session.scalars(stmt)]
    return {"items": rows, "count": len(rows)}


@router.get("/prompts/components/{component_id}", summary="One component with its text")
def get_component(component_id: str, session: Session = Depends(db)):
    return _component(pc.get(session, component_id), _agents(session))


class ComponentDraft(BaseModel):
    agent_code: str
    type: str
    language: str = "*"
    content: str = Field(min_length=1, max_length=20_000)
    change_note: str | None = Field(default=None, max_length=500)


@router.post("/prompts/components", status_code=201, summary="Draft a new component version")
def draft_component(payload: ComponentDraft, session: Session = Depends(db),
                    actor_name: str = Depends(require_feature("agents", "edit_prompts"))):
    row = pc.create_draft(session, payload.agent_code, payload.type, payload.language,
                          payload.content, actor=actor_name, change_note=payload.change_note)
    return _component(row, _agents(session))


class ComponentEdit(BaseModel):
    content: str = Field(min_length=1, max_length=20_000)


@router.put("/prompts/components/{component_id}", summary="Edit a DRAFT component")
def edit_component(component_id: str, payload: ComponentEdit, session: Session = Depends(db),
                   actor_name: str = Depends(require_feature("agents", "edit_prompts"))):
    return _component(pc.update_draft(session, component_id, payload.content), _agents(session))


@router.post("/prompts/components/{component_id}/publish",
             summary="Freeze a draft so an agent version can pin it (not live until pinned)")
def publish_component(component_id: str, session: Session = Depends(db),
                      actor_name: str = Depends(require_feature("agents", "edit_prompts"))):
    return _component(pc.publish(session, component_id), _agents(session))


@router.get("/prompts/diff", summary="Line diff between two component versions")
def diff_components(a: str, b: str, session: Session = Depends(db)):
    return pc.diff(session, a, b)


@router.get("/prompts/adoption",
            summary="Which agents still pin a component that has a newer published version")
def adoption(session: Session = Depends(db)):
    items = pc.adoption_report(session)
    return {"items": items, "behind": sum(1 for i in items if not i["up_to_date"])}


# ---- agent versions -------------------------------------------------------------------
@router.get("/agents/{agent_code}/versions", summary="An agent's releases, newest first")
def list_versions(agent_code: str, session: Session = Depends(db)):
    svc = AgentVersionService(session)
    agent = svc.agent(agent_code)
    agents = _agents(session)
    rows = session.scalars(select(AgentVersion).where(
        AgentVersion.voice_agent_id == agent.voice_agent_id).order_by(AgentVersion.version.desc()))
    return {"items": [_version(v, agents) for v in rows]}


class VersionDraft(BaseModel):
    change_note: str | None = Field(default=None, max_length=500)
    overrides: dict[str, Any] | None = None


@router.post("/agents/{agent_code}/versions", status_code=201,
             summary="Draft a version of the active config with components re-resolved")
def draft_version(agent_code: str, payload: VersionDraft, session: Session = Depends(db),
                  actor_name: str = Depends(require_feature("agents", "edit_prompts"))):
    draft = pc.draft_version_with_latest_components(
        session, agent_code, actor=actor_name, change_note=payload.change_note,
        overrides=payload.overrides)
    return _version(draft, _agents(session))


@router.post("/agent-versions/{version_id}/validate", summary="Validate a draft version")
def validate_version(version_id: str, session: Session = Depends(db),
                     actor_name: str = Depends(require_feature("agents", "edit_prompts"))):
    return _version(AgentVersionService(session).validate(version_id), _agents(session))


class EvalAttach(BaseModel):
    eval_run_id: str


@router.post("/agent-versions/{version_id}/eval", summary="Attach the evaluation run that covers it")
def attach_eval(version_id: str, payload: EvalAttach, session: Session = Depends(db),
                actor_name: str = Depends(require_feature("agents", "edit_prompts"))):
    return _version(AgentVersionService(session).attach_eval(version_id, payload.eval_run_id),
                    _agents(session))


@router.post("/agent-versions/{version_id}/activate",
             summary="Activate a validated version (second person, passed evaluation)")
def activate_version(version_id: str, session: Session = Depends(db),
                     actor_name: str = Depends(require_feature("agents", "activate_version"))):
    return AgentVersionService(session).activate(version_id, actor_name)


class Rollback(BaseModel):
    requested_by: str = Field(min_length=1, max_length=80)


@router.post("/agents/{agent_code}/rollback",
             summary="Re-activate the previous version; the caller approves, `requested_by` asked")
def rollback_version(agent_code: str, payload: Rollback, session: Session = Depends(db),
                     actor_name: str = Depends(require_feature("agents", "activate_version"))):
    return AgentVersionService(session).rollback(agent_code, payload.requested_by, actor_name)


# ---- preview ----------------------------------------------------------------------------
class PreviewRequest(BaseModel):
    agent_code: str
    account_id: str
    language: str | None = None
    session_id: str | None = None
    task_ref: str | None = None
    version_id: str | None = None


@router.post("/prompts/preview",
             summary="The exact prompt an agent would receive (same assembly as runtime; "
                     "read-only and masked)")
def preview_prompt(payload: PreviewRequest, session: Session = Depends(db),
                   actor_name: str = Depends(actor)):
    out = assemble(session, agent_code=payload.agent_code, account_id=payload.account_id,
                   session_id=payload.session_id, language=payload.language,
                   task_ref=payload.task_ref, version_id=payload.version_id)
    return {"text": out.text, "sections": [{"name": n, "text": t} for n, t in out.sections],
            "manifest": out.manifest, "prompt_hash": out.prompt_hash,
            "policy_ids": out.policy_ids, "token_estimate": out.token_estimate,
            "budget_tokens": out.budget_tokens, "language_mode": out.language_mode,
            "warnings": out.warnings}
