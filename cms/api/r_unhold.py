"""Unhold: the voice engine's dashboard surface.

Unhold is a separate engine that acts on the CMS through its APIs. What it exposes
here is its own footprint: who the agents are, what they talked about, and what
they changed in the core.
"""
from __future__ import annotations

import os
from datetime import date, datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query, WebSocket
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.api import serializers as s
from cms.api.deps import actor, db, idempotency_key, run_operation
from cms.core.errors import ApiError, Conflict, NotFound, PolicyDenied, ValidationFailed
from cms.core.ids import new
from cms.core.security import authenticate
from cms.core.pii import mask_text
from cms.domain import languages as _languages
from cms.models import (Customer, OutboundCampaignTask, VoiceAction, VoiceAgent, VoiceSession,
                        VoiceTurn)
from cms.services.campaigns import CampaignService
from cms.services.service_requests import ServiceRequestService
from cms.services.sr_policy import ServiceRequestPolicyService

router = APIRouter(prefix="/unhold", tags=["Unhold"])


class VoicePolicyCheckRequest(BaseModel):
    account_id: str = Field(..., min_length=1, max_length=64)
    service_request_code: str = Field(..., min_length=1, max_length=64)
    fee_policy_code: str | None = Field(default=None, max_length=64)
    fee_charge_id: str | None = Field(default=None, max_length=64)
    requested_amount_paise: int | None = Field(default=None, ge=0)


class VoiceServiceRequestCreate(BaseModel):
    account_id: str = Field(..., min_length=1, max_length=64)
    service_request_code: str = Field(..., min_length=1, max_length=64)
    fee_policy_code: str | None = Field(default=None, max_length=64)
    fee_charge_id: str | None = Field(default=None, max_length=64)
    requested_amount_paise: int | None = Field(default=None, ge=0)
    subject: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    parameters: dict[str, Any] = Field(default_factory=dict)
    session_id: str | None = Field(default=None, max_length=64)
    agent_code: str | None = Field(default=None, max_length=64)

ACTION_TYPES = ("QUERY", "SERVICE_REQUEST", "AUTHORISATION", "SETTLEMENT",
                "PAYMENT", "ESCALATION", "DISCLOSURE", "DISPUTE")


# Every agent speaks every supported language (cms/domain/languages.py).
_ROSTER_LANGUAGES = [lang.label for lang in _languages.LANGUAGES.values()]

_UNHOLD_ROSTER = (
    ("adk.inbound", "Unhold Voice Coordinator",
     "Frontline Gemini Live coordinator: mobile-number auth, randomized KBA security, intent routing, and delegation to Query, Support, and Complaint specialists.",
     "gemini-3.1-flash-live-preview", _ROSTER_LANGUAGES,
     ["CALLER_AUTH", "INTENT_ROUTING", "SPECIALIST_DELEGATION", "ESCALATION"]),
    ("adk.query_specialist", "Unhold Query Specialist",
     "Read-only Core CMS specialist answering all 53 customer queries across balances, bills, due dates, limits, rewards, loans, cards, UPI, and KYC.",
     "gemini-3.5-flash-lite", _ROSTER_LANGUAGES,
     ["OUTSTANDING_BALANCE", "LAST_BILLED_AMOUNT", "PAYMENT_DUE_DATE", "REWARDS_BALANCE", "FEE_SCHEDULE"]),
    ("adk.support_specialist", "Unhold Support & Request Specialist",
     "Policy-gated service request specialist executing fee/interest waivers, payment links, billing cycle changes, card controls, limit updates, and loan conversions.",
     "gemini-3.5-flash-lite", _ROSTER_LANGUAGES,
     ["FEE_WAIVER", "PAYMENT_LINK", "BILLING_CYCLE_CHANGE", "LOAN_CONVERSION", "REWARDS_ADJUSTMENT"]),
    ("adk.complaint_specialist", "Unhold Dispute & Complaint Specialist",
     "Dispute and complaint specialist logging chargebacks, fraud reports, incorrect charges, unrecognised holds, and bureau disputes.",
     "gemini-3.5-flash-lite", _ROSTER_LANGUAGES,
     ["CHARGEBACK", "FRAUD", "INCORRECT_CHARGE", "BUREAU_DISPUTE", "SERVICE_QUALITY"]),
    ("adk.predue", "Unhold Pre-Due Reminder Agent",
     "Outbound pre-due payment reminder and Promise-to-Pay (PTP) specialist.",
     "gemini-3.1-flash-live-preview", _ROSTER_LANGUAGES,
     ["PRE_DUE_REMINDER", "PROMISE_TO_PAY"]),
    ("adk.collections", "Unhold Collections & OTS Agent",
     "Outbound collections, hardship care, and policy-gated One-Time Settlement (OTS) specialist.",
     "gemini-3.1-flash-live-preview", _ROSTER_LANGUAGES,
     ["COLLECTIONS", "ONE_TIME_SETTLEMENT", "PROMISE_TO_PAY"]),
)

_LEGACY_DUMMY_CODES = {"ARIA", "KAI", "NOVA"}


def _ensure_unhold_roster(session: Session) -> list[VoiceAgent]:
    existing = {a.agent_code: a for a in session.scalars(select(VoiceAgent))}
    changed = False
    for code, name, persona, model, langs, intents in _UNHOLD_ROSTER:
        row = existing.get(code)
        if not row:
            row = VoiceAgent(
                voice_agent_id=new("voice_agent"),
                agent_code=code,
                agent_name=name,
                persona=persona,
                model=model,
                languages=langs,
                handled_intents=intents,
                agent_status="ACTIVE",
            )
            session.add(row)
            existing[code] = row
            changed = True
        elif row.languages != langs:
            row.languages = langs
            changed = True
        if "Unstop" in (row.agent_name or "") or "Unstop" in (row.persona or ""):
            row.agent_name = name
            row.persona = persona
            row.model = model
            changed = True
    inbound = existing.get("adk.inbound")
    for legacy_code in _LEGACY_DUMMY_CODES:
        legacy = existing.get(legacy_code)
        if legacy is not None:
            if inbound is not None:
                for vs in session.scalars(select(VoiceSession).where(VoiceSession.agent_id == legacy.voice_agent_id)):
                    vs.agent_id = inbound.voice_agent_id
                session.flush()
            session.delete(legacy)
            changed = True
    if changed:
        session.flush()
    return list(session.scalars(select(VoiceAgent).order_by(VoiceAgent.agent_code)))


def _inferred_specialist_code(a: VoiceAction) -> str:
    if getattr(a, "specialist_agent_code", None):
        return a.specialist_agent_code
    at = (a.action_type or "").upper()
    desc = (a.description or "").lower()
    if at == "QUERY":
        return "adk.query_specialist"
    if at == "COMPLAINT" or desc.startswith("complaint "):
        return "adk.complaint_specialist"
    if at == "SERVICE_REQUEST":
        return "adk.support_specialist"
    if at == "PROMISE_TO_PAY":
        return "adk.predue"
    return "adk.inbound"


def _action_owners(session: Session, actions: list[VoiceAction],
                   sessions_by_id: dict[str, VoiceSession]) -> dict[str, str]:
    """Agent code each action belongs to. An action on a coordinator call is
    credited to the specialist that handled it; any other call's actions belong
    to the agent that ran that call (fraud, activation, offer calls and so on)."""
    code_by_agent = {a.voice_agent_id: a.agent_code for a in session.scalars(select(VoiceAgent))}
    owners = {}
    for a in actions:
        call = sessions_by_id.get(a.session_id)
        code = code_by_agent.get(call.agent_id) if call else None
        owners[a.voice_action_id] = (_inferred_specialist_code(a)
                                     if code in (None, "adk.inbound") else code)
    return owners


def _agent_role(code: str) -> str:
    if code == "adk.inbound":
        return "COORDINATOR"
    if code in ("adk.query_specialist", "adk.support_specialist", "adk.complaint_specialist"):
        return "SPECIALIST"
    return "OUTBOUND"


def _agent(a: VoiceAgent, sessions: list[VoiceSession],
           actions: list[VoiceAction]) -> dict:
    by_type: dict[str, int] = {}
    confs: list[int] = []
    for action in actions:
        by_type[action.action_type] = by_type.get(action.action_type, 0) + 1
        if action.confidence_pct is not None:
            confs.append(int(action.confidence_pct))
    completed = sum(1 for s in sessions if s.session_status == "COMPLETED")
    escalated = sum(1 for s in sessions if s.escalated)
    contained = sum(1 for s in sessions if s.session_status == "COMPLETED" and not s.escalated)
    containment_pct = round(100.0 * contained / len(sessions), 1) if sessions else None
    csats = [s.agent_csat_score for s in sessions if getattr(s, "agent_csat_score", None) is not None]
    evals = [s.human_eval_rating for s in sessions if getattr(s, "human_eval_rating", None) is not None]
    return {
        "voice_agent_id": a.voice_agent_id, "code": a.agent_code,
        "name": a.agent_name, "persona": a.persona, "model": a.model,
        "role": _agent_role(a.agent_code),
        "languages": a.languages or [], "intents": a.handled_intents or [],
        "status": a.agent_status,
        "sessions": len(sessions),
        "completed": completed,
        "escalated": escalated,
        "containment_pct": containment_pct,
        "actions": len(actions),
        "actions_by_type": by_type,
        "avg_confidence_pct": round(sum(confs) / len(confs)) if confs else None,
        "avg_csat": round(sum(csats) / len(csats), 1) if csats else None,
        "avg_human_rating": round(sum(evals) / len(evals), 1) if evals else None,
        "evaluated_sessions": len(evals),
        "amount_moved_paise": sum(x.amount_paise for x in actions),
        "last_active_at": max((s.started_at for s in sessions), default=None),
    }


@router.get("/agents", summary="Voice agents with their footprint (direct + delegated)")
def agents(session: Session = Depends(db)):
    rows = _ensure_unhold_roster(session)
    all_sessions = list(session.scalars(select(VoiceSession)))
    all_actions = list(session.scalars(select(VoiceAction)))
    sess_by_id = {s.voice_session_id: s for s in all_sessions}

    # Direct sessions per agent_id
    direct_sessions: dict[str, list[VoiceSession]] = {}
    for call in all_sessions:
        direct_sessions.setdefault(call.agent_id, []).append(call)

    # Delegated actions & sessions per specialist_agent_code
    actions_by_code: dict[str, list[VoiceAction]] = {}
    sess_ids_by_code: dict[str, set[str]] = {}
    owners = _action_owners(session, all_actions, sess_by_id)
    for act in all_actions:
        code = owners[act.voice_action_id]
        actions_by_code.setdefault(code, []).append(act)
        sess_ids_by_code.setdefault(code, set()).add(act.session_id)

    out = []
    for agent in rows:
        if agent.agent_code in _LEGACY_DUMMY_CODES:
            continue
        dir_sess = direct_sessions.get(agent.voice_agent_id, [])
        merged_sess_ids = {s.voice_session_id for s in dir_sess} | sess_ids_by_code.get(agent.agent_code, set())
        agent_sessions = [sess_by_id[sid] for sid in merged_sess_ids if sid in sess_by_id]
        if agent.agent_code == "adk.inbound":
            # Coordinator sees all actions on sessions it coordinated
            coord_sids = {s.voice_session_id for s in dir_sess}
            agent_actions = [a for a in all_actions if a.session_id in coord_sids]
        else:
            agent_actions = actions_by_code.get(agent.agent_code, [])
        out.append(_agent(agent, agent_sessions, agent_actions))
    # Sort: Coordinator first, then Specialists, then Outbound
    role_order = {"COORDINATOR": 0, "SPECIALIST": 1, "OUTBOUND": 2}
    out.sort(key=lambda x: (role_order.get(x["role"], 9), -x["actions"], x["name"]))
    return {"items": out, "count": len(out)}


@router.get("/agents/{agent_id}", summary="One agent with its direct and delegated sessions & actions")
def agent_detail(agent_id: str, session: Session = Depends(db)):
    agent = session.get(VoiceAgent, agent_id)
    if not agent:
        from cms.core.errors import NotFound

        raise NotFound("voice agent not found", details={"agent_id": agent_id})
    all_sessions = list(session.scalars(select(VoiceSession).order_by(VoiceSession.started_at.desc())))
    all_actions = list(session.scalars(select(VoiceAction).order_by(VoiceAction.acted_at.desc())))
    sess_by_id = {s.voice_session_id: s for s in all_sessions}

    if agent.agent_code == "adk.inbound":
        agent_sessions = [s for s in all_sessions if s.agent_id == agent_id]
        sids = {s.voice_session_id for s in agent_sessions}
        agent_actions = [a for a in all_actions if a.session_id in sids]
    else:
        owners = _action_owners(session, all_actions, sess_by_id)
        agent_actions = [a for a in all_actions if owners[a.voice_action_id] == agent.agent_code]
        sids = {a.session_id for a in agent_actions} | {s.voice_session_id for s in all_sessions if s.agent_id == agent_id}
        agent_sessions = [sess_by_id[sid] for sid in sids if sid in sess_by_id]
        agent_sessions.sort(key=lambda s: s.started_at, reverse=True)

    return {
        "agent": _agent(agent, agent_sessions, agent_actions),
        "sessions": [_session(s) for s in agent_sessions[:60]],
        "actions": [{
            "voice_action_id": a.voice_action_id,
            "session_id": a.session_id,
            "action_type": a.action_type,
            "reference_type": a.reference_type,
            "reference_id": a.reference_id,
            "description": a.description,
            "amount_paise": a.amount_paise,
            "confidence_pct": a.confidence_pct,
            "specialist_agent_code": owners.get(a.voice_action_id, agent.agent_code)
            if agent.agent_code != "adk.inbound" else _inferred_specialist_code(a),
            "acted_at": a.acted_at.isoformat(),
        } for a in agent_actions[:80]],
    }


@router.get("/sessions", summary="Calls, newest first")
def sessions(agent_id: str | None = None, customer_id: str | None = None,
             status: str | None = None, intent: str | None = None,
             escalated: bool | None = None, direction: str | None = None,
             account_id: str | None = None,
             limit: int = Query(default=100, le=300),
             session: Session = Depends(db)):
    stmt = select(VoiceSession)
    if escalated is not None:
        stmt = stmt.where(VoiceSession.escalated == escalated)
    if direction:
        stmt = stmt.where(VoiceSession.direction == direction)
    if account_id:
        stmt = stmt.where(VoiceSession.account_id == account_id)
    if agent_id:
        stmt = stmt.where(VoiceSession.agent_id == agent_id)
    if customer_id:
        stmt = stmt.where(VoiceSession.customer_id == customer_id)
    if status:
        stmt = stmt.where(VoiceSession.session_status == status)
    if intent:
        stmt = stmt.where(VoiceSession.intent == intent)
    rows = list(session.scalars(
        stmt.order_by(VoiceSession.started_at.desc()).limit(limit)))
    names = {a.voice_agent_id: a.agent_name for a in session.scalars(select(VoiceAgent))}
    out = [_session(s) for s in rows]
    for item in out:
        item["agent_name"] = names.get(item["agent_id"])
    return {"items": out, "count": len(out)}


def _session(s: VoiceSession) -> dict:
    from agents.audio_recorder import recording_path

    has_audio = recording_path(s.voice_session_id).exists()
    return {"session_id": s.voice_session_id, "agent_id": s.agent_id,
            "customer_id": s.customer_id, "account_id": s.account_id,
            "channel": s.channel, "direction": getattr(s, "direction", "INBOUND"),
            "campaign_code": getattr(s, "campaign_code", None),
            "started_at": s.started_at.isoformat(),
            "ended_at": s.ended_at.isoformat() if s.ended_at else None,
            "duration_seconds": s.duration_seconds, "status": s.session_status,
            "intent": s.intent, "outcome": s.outcome, "sentiment": s.sentiment,
            "overall_mood": getattr(s, "overall_mood", None) or s.sentiment,
            "agent_csat_score": getattr(s, "agent_csat_score", None),
            "agent_csat_rationale": getattr(s, "agent_csat_rationale", None),
            "human_eval_rating": getattr(s, "human_eval_rating", None),
            "human_eval_verdict": getattr(s, "human_eval_verdict", None),
            "human_eval_notes": getattr(s, "human_eval_notes", None),
            "human_evaluated_by": getattr(s, "human_evaluated_by", None),
            "human_evaluated_at": (
                s.human_evaluated_at.isoformat() if getattr(s, "human_evaluated_at", None) else None
            ),
            "summary": mask_text(s.summary), "escalated": s.escalated,
            "confidence_pct": s.confidence_pct, "care_flag": s.care_flag,
            "language": s.language,
            "has_audio": has_audio,
            "audio_url": f"/api/cms/v1/unhold/sessions/{s.voice_session_id}/audio" if has_audio else None}


def _session_issues(db_session: Session, actions: list[VoiceAction]) -> list[dict]:
    """Resolve every Query, Service Request, and Complaint created during a conversation."""
    from cms.models import ServiceRequest

    sr_ids: list[str] = []
    seen: set[str] = set()
    for a in actions:
        if a.reference_type in ("SERVICE_REQUEST", "QUERY", "COMPLAINT") and a.reference_id:
            if a.reference_id not in seen:
                seen.add(a.reference_id)
                sr_ids.append(a.reference_id)
    if not sr_ids:
        return []
    sr_map = {
        sr.service_request_id: sr
        for sr in db_session.scalars(
            select(ServiceRequest).where(ServiceRequest.service_request_id.in_(sr_ids))
        )
    }
    out = []
    for sr_id in sr_ids:
        sr = sr_map.get(sr_id)
        if not sr:
            continue
        out.append({
            "service_request_id": sr.service_request_id,
            "number": sr.request_number,
            "request_number": sr.request_number,
            "alias": f"SR-{sr.request_number}" if sr.request_number else sr.service_request_id,
            "category": sr.service_request_category,  # QUERY | REQUEST | COMPLAINT
            "catalogue_code": sr.catalogue_code,
            "workflow_type": sr.workflow_type,
            "status": sr.service_request_status,
            "assigned_team_id": sr.assigned_team_id,
            "description": sr.description,
            "parameters": sr.parameters,
            "response_payload": sr.response_payload,
            "created_at": sr.created_at.isoformat() if sr.created_at else None,
        })
    return out


@router.get("/sessions/{session_id}/audio",
            summary="Stream stored WAV audio recording for a voice session")
def session_audio(session_id: str, db_session: Session = Depends(db)):
    from fastapi.responses import FileResponse
    from agents.audio_recorder import recording_path
    from cms.core.errors import NotFound

    s = db_session.get(VoiceSession, session_id)
    if not s:
        raise NotFound("session not found", details={"session_id": session_id})
    path = recording_path(session_id)
    if not path.exists():
        raise NotFound("no audio recording stored for this session",
                       details={"session_id": session_id})
    return FileResponse(str(path), media_type="audio/wav", filename=f"{session_id}.wav")


@router.get("/sessions/{session_id}", summary="A call and everything the agent did")
def session_detail(session_id: str, db_session: Session = Depends(db)):
    s = db_session.get(VoiceSession, session_id)
    if not s:
        from cms.core.errors import NotFound

        raise NotFound("session not found", details={"session_id": session_id})
    agent = db_session.get(VoiceAgent, s.agent_id)
    customer = db_session.get(Customer, s.customer_id) if s.customer_id else None
    actions = list(db_session.scalars(
        select(VoiceAction).where(VoiceAction.session_id == session_id)
        .order_by(VoiceAction.acted_at)))
    owners = _action_owners(db_session, actions, {s.voice_session_id: s})
    turns = list(db_session.scalars(
        select(VoiceTurn).where(VoiceTurn.session_id == session_id)
        .order_by(VoiceTurn.sequence_no)))
    # Ensure mood, agent CSAT assessment, and per-action confidence are populated
    if not s.overall_mood or s.agent_csat_score is None or any(a.confidence_pct is None for a in actions):
        from agents.session_eval import assess_session

        assess_session(s, actions, turns)
        db_session.flush()
    issues = _session_issues(db_session, actions)
    from cms.models_agent import AgentToolCall

    tool_calls = list(db_session.scalars(
        select(AgentToolCall).where(AgentToolCall.session_id == session_id)
        .order_by(AgentToolCall.started_at)))
    issue_counts = {
        "total": len(issues),
        "queries": sum(1 for i in issues if i["category"] == "QUERY"),
        "requests": sum(1 for i in issues if i["category"] == "REQUEST"),
        "complaints": sum(1 for i in issues if i["category"] == "COMPLAINT"),
    }
    return {"session": _session(s),
            "agent": {"voice_agent_id": agent.voice_agent_id, "name": agent.agent_name,
                      "persona": agent.persona} if agent else None,
            "customer": {"customer_id": customer.customer_id,
                         "name": customer.customer_full_name,
                         "cif": customer.customer_cif,
                         "mobile": customer.customer_mobile_number} if customer else None,
            "actions": [{"voice_action_id": a.voice_action_id,
                         "action_type": a.action_type,
                         "reference_type": a.reference_type,
                         "reference_id": a.reference_id,
                         "description": mask_text(a.description),
                         "amount_paise": a.amount_paise,
                         "operation_id": _operation_for(db_session, a),
                         "confidence_pct": a.confidence_pct,
                         "specialist_agent_code": owners[a.voice_action_id],
                         "acted_at": a.acted_at.isoformat()} for a in actions],
            "issues": issues,
            "issue_counts": issue_counts,
            # Every tool the agent called, including ones the platform refused (status != OK).
            "tool_calls": [{"tool_call_id": t.tool_call_id, "tool_name": t.tool_name,
                            "status": t.status, "error_code": t.error_code,
                            "latency_ms": t.latency_ms, "operation_id": t.operation_id,
                            "started_at": t.started_at.isoformat()} for t in tool_calls],
            "transcript": [{"turn_id": t.turn_id, "sequence_no": t.sequence_no,
                            "speaker": t.speaker, "text": mask_text(t.text),
                            "voice_action_id": t.voice_action_id,
                            "spoken_at": t.spoken_at.isoformat()}
                           for t in turns]}


class SessionEvaluationRequest(BaseModel):
    rating: int = Field(..., ge=1, le=5)
    verdict: str | None = Field(default=None, max_length=24)  # PASS | NEEDS_COACHING | FAIL
    notes: str | None = Field(default=None, max_length=1000)


@router.post("/sessions/{session_id}/evaluate", summary="Save human QA evaluation rating for model learning")
def evaluate_session(
    session_id: str,
    payload: SessionEvaluationRequest,
    db_session: Session = Depends(db),
    actor_name: str = Depends(actor),
):
    from cms.core.errors import NotFound

    s = db_session.get(VoiceSession, session_id)
    if not s:
        raise NotFound("session not found", details={"session_id": session_id})
    verdict = (payload.verdict or "").strip().upper()
    if verdict not in ("PASS", "NEEDS_COACHING", "FAIL"):
        verdict = "PASS" if payload.rating >= 4 else ("NEEDS_COACHING" if payload.rating == 3 else "FAIL")
    s.human_eval_rating = int(payload.rating)
    s.human_eval_verdict = verdict
    s.human_eval_notes = (payload.notes or "").strip()[:1000] or None
    s.human_evaluated_by = actor_name
    s.human_evaluated_at = datetime.now(timezone.utc)
    db_session.flush()
    return {"evaluated": True, "session": _session(s)}


@router.get("/evals/export", summary="Export human-evaluated conversations as a model learning eval dataset")
def export_session_evals(
    limit: int = Query(default=200, le=1000),
    db_session: Session = Depends(db),
):
    rows = list(db_session.scalars(
        select(VoiceSession)
        .where(VoiceSession.human_eval_rating.is_not(None))
        .order_by(VoiceSession.human_evaluated_at.desc())
        .limit(limit)
    ))
    dataset = []
    for s in rows:
        actions = list(db_session.scalars(
            select(VoiceAction).where(VoiceAction.session_id == s.voice_session_id)
            .order_by(VoiceAction.acted_at)))
        turns = list(db_session.scalars(
            select(VoiceTurn).where(VoiceTurn.session_id == s.voice_session_id)
            .order_by(VoiceTurn.sequence_no)))
        dataset.append({
            "session_id": s.voice_session_id,
            "account_id": s.account_id,
            "intent": s.intent,
            "outcome": s.outcome,
            "overall_mood": s.overall_mood or s.sentiment,
            "agent_csat_score": s.agent_csat_score,
            "agent_csat_rationale": s.agent_csat_rationale,
            "confidence_pct": s.confidence_pct,
            "human_eval_rating": s.human_eval_rating,
            "human_eval_verdict": s.human_eval_verdict,
            "human_eval_notes": s.human_eval_notes,
            "human_evaluated_by": s.human_evaluated_by,
            "human_evaluated_at": s.human_evaluated_at.isoformat() if s.human_evaluated_at else None,
            "issues": _session_issues(db_session, actions),
            "actions": [
                {"action_type": a.action_type, "description": a.description, "confidence_pct": a.confidence_pct}
                for a in actions
            ],
            "transcript": [
                {"sequence_no": t.sequence_no, "speaker": t.speaker, "text": t.text}
                for t in turns
            ],
        })
    return {"count": len(dataset), "items": dataset}


@router.get("/sessions/{session_id}/issues", summary="All Query, Service Request, and Complaint issues created in a session")
def session_issues(session_id: str, db_session: Session = Depends(db)):
    s = db_session.get(VoiceSession, session_id)
    if not s:
        from cms.core.errors import NotFound

        raise NotFound("session not found", details={"session_id": session_id})
    actions = list(db_session.scalars(
        select(VoiceAction).where(VoiceAction.session_id == session_id)
        .order_by(VoiceAction.acted_at)))
    issues = _session_issues(db_session, actions)
    return {
        "session_id": session_id,
        "account_id": s.account_id,
        "count": len(issues),
        "queries": [i for i in issues if i["category"] == "QUERY"],
        "requests": [i for i in issues if i["category"] == "REQUEST"],
        "complaints": [i for i in issues if i["category"] == "COMPLAINT"],
        "items": issues,
    }


def _operation_for(session: Session, action: VoiceAction) -> str | None:
    """The CMS operation behind an agent action - stored, or traced from what it touched."""
    if action.operation_id:
        return action.operation_id
    from cms.models import LedgerVoucher, Operation, ServiceRequest, Settlement

    ref = action.reference_id
    if not ref:
        return None
    if action.reference_type in ("SERVICE_REQUEST", "QUERY"):
        sr = session.get(ServiceRequest, ref)
        if sr and sr.operation_id:
            return sr.operation_id
    if action.reference_type == "SETTLEMENT":
        stl = session.get(Settlement, ref)
        if stl and stl.voucher_id:
            v = session.get(LedgerVoucher, stl.voucher_id)
            if v and v.operation_id:
                return v.operation_id
    op = session.scalar(select(Operation).where(Operation.operation_id == ref))
    return op.operation_id if op else None


@router.get("/trends", summary="Daily sessions, containment and escalations")
def trends(days: int = Query(default=14, ge=1, le=90), session: Session = Depends(db)):
    from datetime import datetime, timedelta, timezone

    today = datetime.now(timezone.utc).date()
    buckets = {(today - timedelta(days=i)).isoformat(): {"sessions": 0, "contained": 0,
                                                         "escalated": 0, "actions": 0}
               for i in range(days - 1, -1, -1)}
    rows = list(session.scalars(select(VoiceSession)))
    for v in rows:
        started = v.started_at if v.started_at.tzinfo else v.started_at.replace(tzinfo=timezone.utc)
        key = started.date().isoformat()
        if key not in buckets:
            continue
        b = buckets[key]
        b["sessions"] += 1
        if v.escalated:
            b["escalated"] += 1
        elif v.session_status == "COMPLETED":
            b["contained"] += 1
    ids = {v.voice_session_id: v for v in rows}
    for a in session.scalars(select(VoiceAction)):
        v = ids.get(a.session_id)
        if not v:
            continue
        started = v.started_at if v.started_at.tzinfo else v.started_at.replace(tzinfo=timezone.utc)
        key = started.date().isoformat()
        if key in buckets:
            buckets[key]["actions"] += 1
    series = [{"date": k, **v} for k, v in buckets.items()]
    total = sum(x["sessions"] for x in series)
    return {"days": days, "series": series,
            "containment_bp": int(sum(x["contained"] for x in series) * 10_000 / total) if total else 0}


@router.get("/footprint", summary="Totals across the voice estate")
def footprint(agent_id: str | None = None, session: Session = Depends(db)):
    stmt = select(VoiceSession)
    if agent_id:
        stmt = stmt.where(VoiceSession.agent_id == agent_id)
    sessions = list(session.scalars(stmt))
    ids = [s.voice_session_id for s in sessions]
    actions = list(session.scalars(
        select(VoiceAction).where(VoiceAction.session_id.in_(ids)))) if ids else []
    by_type: dict[str, dict] = {}
    for action in actions:
        bucket = by_type.setdefault(action.action_type, {"count": 0, "amount_paise": 0})
        bucket["count"] += 1
        bucket["amount_paise"] += action.amount_paise
    money = sum(a.amount_paise for a in actions)
    return {
        "sessions": len(sessions),
        "completed": sum(1 for s in sessions if s.session_status == "COMPLETED"),
        "escalated": sum(1 for s in sessions if s.escalated),
        "contained": sum(1 for s in sessions
                         if s.session_status == "COMPLETED" and not s.escalated),
        "average_duration_seconds": int(
            sum(s.duration_seconds for s in sessions) / len(sessions)) if sessions else 0,
        "actions": len(actions),
        "actions_by_type": by_type,
        "amount_moved_paise": money,
        "service_requests": sum(1 for a in actions
                                if a.action_type == "SERVICE_REQUEST"),
        "queries_answered": sum(1 for a in actions if a.action_type == "QUERY"),
    }


@router.post("/policy-check",
             summary="Voice agent pre-flight lookup of permissible SR policy")
def voice_policy_check(payload: VoicePolicyCheckRequest,
                       session: Session = Depends(db),
                       actor_name: str = Depends(actor)):
    """Look up the program's permissible policy for a service request, evaluate all
    gating criteria against live account state, and resolve the numeric slab
    (auto-resolve vs team approval) before logging a request."""
    return ServiceRequestPolicyService(session).evaluate(
        payload.account_id,
        payload.service_request_code,
        fee_policy_code=payload.fee_policy_code,
        fee_charge_id=payload.fee_charge_id,
        requested_amount_paise=payload.requested_amount_paise,
    )


@router.post("/service-requests", status_code=201,
             summary="Voice agent policy-gated service request creation")
def voice_create_service_request(payload: VoiceServiceRequestCreate,
                                 session: Session = Depends(db),
                                 actor_name: str = Depends(actor),
                                 key: str | None = Depends(idempotency_key)):
    """Evaluates the program's permissible policy first. Denies creation if any
    gating criterion fails or the amount is outside permitted slabs. Otherwise
    auto-resolves (STP) or routes to the slab's configured approval team (NSTP)."""
    def work(op):
        sr_code = payload.service_request_code.upper()
        params = dict(payload.parameters or {})
        if payload.fee_charge_id and "fee_charge_id" not in params:
            params["fee_charge_id"] = payload.fee_charge_id
        if payload.fee_policy_code and "fee_policy_code" not in params:
            params["fee_policy_code"] = payload.fee_policy_code.upper()
        if payload.requested_amount_paise is not None:
            if sr_code in ("FEE_WAIVER", "INTEREST_WAIVER"):
                params.setdefault("amount_paise", int(payload.requested_amount_paise))
            elif sr_code == "LIMIT_INCREASE":
                params.setdefault("requested_limit_paise", int(payload.requested_amount_paise))
            elif sr_code == "ONE_TIME_SETTLEMENT":
                params.setdefault("waiver_amount_paise", int(payload.requested_amount_paise))

        from cms.services.sr_policy import POLICY_FREE_CODES

        if sr_code in POLICY_FREE_CODES:
            # Card protection is real-time: no policy lookup, the catalogue workflow applies.
            evaluation = {"permitted": True, "policy": None, "decision": "CATALOGUE",
                          "approval_team": None, "matched_slab": None, "workflow_type": None}
        else:
            evaluation = ServiceRequestPolicyService(session).evaluate(
                payload.account_id,
                sr_code,
                fee_policy_code=payload.fee_policy_code or params.get("fee_policy_code"),
                fee_charge_id=payload.fee_charge_id or params.get("fee_charge_id"),
                requested_amount_paise=payload.requested_amount_paise,
            )
        if not evaluation["permitted"]:
            raise PolicyDenied(
                evaluation["summary"],
                code=evaluation.get("reason_code") or "SR_POLICY_DENIED",
                details={"evaluation": evaluation},
            )

        params["_policy_evaluation"] = {
            "policy_code": evaluation["policy"]["policy_code"] if evaluation.get("policy") else None,
            "decision": evaluation["decision"],
            "approval_team": evaluation["approval_team"],
            "matched_slab": evaluation["matched_slab"],
        }
        voice_actor = payload.agent_code or actor_name or "voice.agent"
        sr = ServiceRequestService(session).create(
            account_id=payload.account_id,
            catalogue_code=sr_code,
            actor=voice_actor,
            subject=payload.subject,
            description=payload.description,
            parameters=params,
            channel="VOICE",
            override_workflow=evaluation["workflow_type"],
            override_team_code=evaluation["approval_team"],
        )

        if payload.session_id and session.get(VoiceSession, payload.session_id):
            session.add(VoiceAction(
                voice_action_id=new("voice_action"),
                session_id=payload.session_id,
                action_type="SERVICE_REQUEST",
                reference_type="SERVICE_REQUEST",
                reference_id=sr.service_request_id,
                description=f"{sr_code} ({evaluation['decision']}): {payload.subject or sr.subject}"[:240],
                amount_paise=int(payload.requested_amount_paise or 0),
                acted_at=datetime.now(timezone.utc),
            ))
            session.flush()

        return {
            "logged": True,
            "evaluation": evaluation,
            "service_request": s.service_request(sr),
        }

    return run_operation(
        session,
        operation_type="VOICE_SR_CREATE",
        key=key,
        payload=payload.model_dump(mode="json"),
        actor_name=actor_name,
        account_id=payload.account_id,
        fn=work,
    )


def _language_or_400(value: str | None) -> str | None:
    if not value:
        return None
    code = _languages.normalise(value)
    if not code:
        raise ValidationFailed("That language is not supported", code="UNSUPPORTED_LANGUAGE",
                               details={"supported": list(_languages.LANGUAGES)})
    return code


_CHAT_TURN_TIMEOUT_S = float(os.getenv("CMS_AGENT_TURN_TIMEOUT_S", "90"))


class AgentChatRequest(BaseModel):
    account_id: str = Field(..., min_length=1, max_length=64)
    message: str = Field(..., min_length=1, max_length=2000)
    session_id: str | None = Field(default=None, max_length=64)
    mode: str = Field(default="INBOUND", max_length=32)  # INBOUND | PRE_DUE_REMINDER | COLLECTIONS_OTS
    task_id: str | None = Field(default=None, max_length=64)
    caller_verified: bool = False
    # Force a reply language (code or name); otherwise it follows the customer.
    language: str | None = Field(default=None, max_length=20)


class CampaignRunRequest(BaseModel):
    program_id: str | None = Field(default=None, max_length=64)
    as_of: date | None = None
    include_within_window: bool = True


class OutboundTaskCallRequest(BaseModel):
    customer_response: str | None = Field(default=None, max_length=2000)


def _check_call_scope(session: Session, account_id: str, task_id: str | None) -> None:
    """The account must exist, and an outbound task must belong to it."""
    from cms.models import Account

    if not session.get(Account, account_id):
        raise NotFound("account not found", details={"account_id": account_id})
    if task_id:
        task = session.get(OutboundCampaignTask, task_id)
        if not task or task.account_id != account_id:
            raise NotFound("outbound call not found for this account",
                           details={"task_id": task_id, "account_id": account_id})


@router.post("/chat", summary="Run a multi-turn Google ADK agent turn")
async def adk_chat(payload: AgentChatRequest, actor_name: str = Depends(actor),
                   session: Session = Depends(db)):
    from agents.runtime import run_agent_turn

    import asyncio

    _check_call_scope(session, payload.account_id, payload.task_id)
    language = _language_or_400(payload.language)
    session.close()  # the agent turn opens its own sessions
    try:
        # A stalled model call must not hold the request (and the operator's
        # Send button) open forever.
        return await asyncio.wait_for(run_agent_turn(
            payload.account_id,
            payload.message,
            session_id=payload.session_id,
            mode=payload.mode,
            task_id=payload.task_id,
            caller_verified=payload.caller_verified,
            language=language,
        ), timeout=_CHAT_TURN_TIMEOUT_S)
    except asyncio.TimeoutError:
        raise ApiError("The agent took too long to answer. Send the message again.",
                       code="AGENT_TIMEOUT", status_code=504,
                       details={"timeout_seconds": _CHAT_TURN_TIMEOUT_S}) from None


@router.websocket("/live")
async def adk_live_voice_by_phone(
    websocket: WebSocket,
    caller_phone: str,
    mode: str = "INBOUND",
    session_id: str | None = None,
    task_id: str | None = None,
    language: str | None = None,
):
    """Initiate a live Gemini voice call authenticated by the caller's incoming mobile number.

    Starts with `caller_verified=False` so the voice agent enforces randomized KBA
    security verification (father's name, mother's name, delivery/permanent PIN code)
    before disclosing account details.
    """
    from agents.runtime import run_live_voice_session
    from agents.telephony import resolve_account_by_phone
    from cms.core.db import SessionLocal

    try:
        authenticate(
            x_actor=websocket.headers.get("X-Actor") or websocket.query_params.get("actor"),
            x_actor_signature=websocket.headers.get("X-Actor-Signature") or websocket.query_params.get("sig"),
        )
    except ApiError:
        await websocket.close(code=4401)
        return

    session = SessionLocal()
    try:
        match = resolve_account_by_phone(session, caller_phone)
    finally:
        session.close()

    if not match:
        await websocket.accept()
        await websocket.send_json({
            "type": "error",
            "code": "PHONE_NOT_REGISTERED",
            "message": f"No registered customer account found for mobile number {caller_phone}.",
        })
        await websocket.close(code=4404)
        return

    await run_live_voice_session(
        websocket,
        match["account_id"],
        session_id=session_id,
        mode=mode,
        task_id=task_id,
        caller_verified=False,
        caller_phone=match["mobile"],
        caller_name=match["customer_name"],
        language=_languages.normalise(language),
    )


@router.websocket("/live/{account_id}")
async def adk_live_voice(
    websocket: WebSocket,
    account_id: str,
    mode: str = "INBOUND",
    session_id: str | None = None,
    task_id: str | None = None,
    caller_verified: bool = True,
    language: str | None = None,
):
    from agents.runtime import run_live_voice_session

    try:
        authenticate(
            x_actor=websocket.headers.get("X-Actor") or websocket.query_params.get("actor"),
            x_actor_signature=websocket.headers.get("X-Actor-Signature") or websocket.query_params.get("sig"),
        )
    except ApiError:
        await websocket.close(code=4401)
        return
    from cms.core.db import SessionLocal

    session = SessionLocal()
    try:
        _check_call_scope(session, account_id, task_id)
    except ApiError:
        await websocket.close(code=4404)
        return
    finally:
        session.close()

    await run_live_voice_session(
        websocket,
        account_id,
        session_id=session_id,
        mode=mode,
        task_id=task_id,
        caller_verified=caller_verified,
        language=_languages.normalise(language),
    )


class OutboundRingRequest(BaseModel):
    account_id: str = Field(..., min_length=1, max_length=64)
    mode: str = Field(default="OUTBOUND_COLLECTIONS_OTS", max_length=64)
    task_id: str | None = Field(default=None, max_length=64)
    offer_id: str | None = Field(default=None, max_length=64)
    caller_label: str | None = Field(default=None, max_length=120)
    campaign_title: str | None = Field(default=None, max_length=120)
    subtitle: str | None = Field(default=None, max_length=240)


@router.post("/outbound/ring", summary="Ring a customer's logged-in Consumer App for an outbound campaign test")
def ring_consumer_app(
    payload: OutboundRingRequest,
    session: Session = Depends(db),
    actor_name: str = Depends(actor),
):
    from cms.models import Account, Delinquency, Offer
    from cms.services.ring import create_ring

    acc = session.get(Account, payload.account_id)
    if not acc:
        raise NotFound("account not found", details={"account_id": payload.account_id})
    cust = session.get(Customer, acc.customer_id)
    if not cust:
        raise NotFound("customer not found", details={"customer_id": acc.customer_id})

    mode_u = (payload.mode or "OUTBOUND_COLLECTIONS_OTS").upper()
    task_id = payload.task_id
    caller_label = payload.caller_label
    campaign_title = payload.campaign_title
    subtitle = payload.subtitle or ""

    # Auto-create or locate an OutboundCampaignTask so the outbound Gemini agent
    # has full live offer / delinquency context when the consumer picks up.
    if not task_id and payload.offer_id:
        offer = session.get(Offer, payload.offer_id)
        existing_task = session.scalar(
            select(OutboundCampaignTask).where(
                OutboundCampaignTask.account_id == acc.account_id,
                OutboundCampaignTask.campaign_type == "OFFER_INTIMATION",
                OutboundCampaignTask.reference_id == payload.offer_id,
            )
        )
        if existing_task:
            task_id = existing_task.task_id
        elif offer:
            t = OutboundCampaignTask(
                task_id=new("outbound_task"),
                account_id=acc.account_id,
                customer_id=cust.customer_id,
                program_id=acc.program_id,
                campaign_type="OFFER_INTIMATION",
                policy_code=offer.policy_code or "OFFER_INTIMATION",
                trigger_reason=f"Pre-approved {offer.offer_type.replace('_', ' ').lower()} offer",
                reference_id=offer.offer_id,
                amount_due_paise=int(offer.amount_paise or 0),
                status="PENDING",
            )
            session.add(t)
            session.flush()
            task_id = t.task_id
        mode_u = "OFFER_INTIMATION"
        caller_label = caller_label or "Sunrise Bank · Pre-Approved Offers"
        campaign_title = campaign_title or "Pre-Approved Offer Call"
        if not subtitle and offer:
            subtitle = f"{offer.offer_type.replace('_', ' ').title()} · INR {offer.amount_paise / 100:,.0f}"
    elif not task_id and "COLLECTION" in mode_u:
        delinq = session.scalar(select(Delinquency).where(Delinquency.account_id == acc.account_id))
        existing_task = session.scalar(
            select(OutboundCampaignTask).where(
                OutboundCampaignTask.account_id == acc.account_id,
                OutboundCampaignTask.campaign_type == "COLLECTIONS_OTS",
                OutboundCampaignTask.status.in_(("PENDING", "IN_PROGRESS", "QUEUED")),
            )
        )
        if existing_task:
            task_id = existing_task.task_id
        else:
            t = OutboundCampaignTask(
                task_id=new("outbound_task"),
                account_id=acc.account_id,
                customer_id=cust.customer_id,
                program_id=acc.program_id,
                campaign_type="COLLECTIONS_OTS",
                policy_code="COLLECTIONS_CAMPAIGN",
                trigger_reason=f"Past due {delinq.dpd if delinq else 0} DPD",
                delinquency_bucket=(delinq.delinquency_status if delinq else "CURRENT"),
                dpd=int(delinq.dpd or 0) if delinq else 0,
                amount_due_paise=int(delinq.overdue_amount_paise or 0) if delinq else 0,
                ots_eligible=bool(delinq and (delinq.dpd or 0) >= 60),
                status="PENDING",
            )
            session.add(t)
            session.flush()
            task_id = t.task_id
        caller_label = caller_label or "Sunrise Bank · Collections"
        campaign_title = campaign_title or "Collections & Repayment Support"
        if not subtitle and delinq:
            subtitle = f"{delinq.dpd} DPD · INR {delinq.overdue_amount_paise / 100:,.2f} overdue"

    ring = create_ring(
        relationship_id=cust.relationship_id,
        customer_id=cust.customer_id,
        account_id=acc.account_id,
        customer_name=cust.customer_full_name,
        mobile=cust.customer_mobile_number or "",
        mode=mode_u,
        task_id=task_id,
        offer_id=payload.offer_id,
        caller_label=caller_label or "Sunrise Bank",
        campaign_title=campaign_title or "Outbound Support Call",
        subtitle=subtitle,
    )
    return {"ok": True, "ring": ring.to_dict()}


@router.post("/campaigns/run", summary="Trigger Pre-Due & Collections/OTS outbound campaigns")
def run_outbound_campaigns(
    payload: CampaignRunRequest,
    session: Session = Depends(db),
    actor_name: str = Depends(actor),
    key: str | None = Depends(idempotency_key),
):
    def work(op):
        return CampaignService(session).run_all(
            as_of=payload.as_of,
            program_id=payload.program_id,
            include_within_window=payload.include_within_window,
        )

    return run_operation(
        session,
        operation_type="OUTBOUND_CAMPAIGN_RUN",
        key=key,
        payload=payload.model_dump(mode="json"),
        actor_name=actor_name,
        account_id=None,
        fn=work,
    )


@router.get("/campaigns/tasks", summary="List queued and completed outbound campaign tasks")
def list_outbound_tasks(
    campaign_type: str | None = None,
    status: str | None = None,
    account_id: str | None = None,
    limit: int = Query(default=100, le=300),
    session: Session = Depends(db),
    actor_name: str = Depends(actor),
):
    items = CampaignService(session).list_tasks(
        campaign_type=campaign_type, status=status, account_id=account_id, limit=limit
    )
    return {"items": items, "count": len(items)}


@router.post("/campaigns/tasks/{task_id}/call",
             summary="Execute an outbound agent call for a queued campaign task")
async def call_outbound_task(
    task_id: str,
    payload: OutboundTaskCallRequest,
    session: Session = Depends(db),
    actor_name: str = Depends(actor),
):
    from agents.runtime import run_agent_turn

    task = session.get(OutboundCampaignTask, task_id)
    if not task:
        raise NotFound("outbound campaign task not found", details={"task_id": task_id})
    if task.status not in ("QUEUED", "IN_PROGRESS", "NO_ANSWER"):
        raise Conflict("This call is already closed", code="TASK_CLOSED",
                       details={"status": task.status})
    if task.campaign_type in ("SURPLUS_REFUND", "DISPUTE_FORM", "FRAUD_ALERT",
                              "CARD_ACTIVATION", "OFFER_INTIMATION") and not payload.customer_response:
        # These calls capture what the customer says; never invent it.
        raise ValidationFailed("Enter what the customer said on the call",
                               code="RESPONSE_REQUIRED")
    default_msg = payload.customer_response or (
        f"Customer answered outbound {task.campaign_type} call. "
        + (
            f"I am facing hardship and want a One Time Settlement waiver of INR {max(1000, int(task.amount_due_paise * 0.25) // 100)}."
            if task.ots_eligible
            else f"I will pay INR {max(500, task.amount_due_paise // 100)} in 3 days (promise to pay)."
        )
    )
    result = await run_agent_turn(
        task.account_id,
        default_msg,
        session_id=task.voice_session_id,
        mode=task.campaign_type,
        task_id=task.task_id,
        caller_verified=True,
    )
    session.expire_all()
    updated = session.get(OutboundCampaignTask, task_id)
    return {
        "task": CampaignService(session).serialize(updated) if updated else None,
        "agent_turn": result,
    }


class BeneficiaryCapture(BaseModel):
    account_holder_name: str = Field(min_length=2, max_length=140)
    bank_name: str = Field(default="", max_length=120)
    account_number: str = Field(min_length=9, max_length=24)
    ifsc_code: str = Field(min_length=11, max_length=11)
    account_type: str = "SAVINGS"


@router.post("/campaigns/tasks/{task_id}/beneficiary", status_code=201,
             summary="Record surplus refund bank details for a task (staff-entered)")
def capture_task_beneficiary(task_id: str, payload: BeneficiaryCapture,
                             session: Session = Depends(db), actor_name: str = Depends(actor)):
    from cms.services.surplus import SurplusRefundService

    return SurplusRefundService(session).capture_from_call(
        task_id, actor=actor_name, **payload.model_dump())


class CallOutcome(BaseModel):
    outcome: str = Field(pattern="^(NO_ANSWER|DECLINED|CALLBACK)$")
    note: str | None = Field(default=None, max_length=400)


@router.post("/campaigns/tasks/{task_id}/outcome",
             summary="Record a call that did not complete the task")
def record_task_outcome(task_id: str, payload: CallOutcome,
                        session: Session = Depends(db), actor_name: str = Depends(actor)):
    from cms.services.surplus import SurplusRefundService

    task = SurplusRefundService(session).record_outcome(
        task_id, outcome=payload.outcome, note=payload.note, actor=actor_name)
    return {"task": CampaignService(session).serialize(task)}


@router.get("/campaigns/summary", summary="Outbound queue counts by campaign and status")
def outbound_summary(session: Session = Depends(db)):
    from sqlalchemy import func as _f

    rows = session.execute(select(OutboundCampaignTask.campaign_type, OutboundCampaignTask.status,
                                  _f.count()).group_by(OutboundCampaignTask.campaign_type,
                                                       OutboundCampaignTask.status))
    out: dict[str, dict[str, int]] = {}
    for ctype, status, n in rows:
        out.setdefault(ctype, {})[status] = int(n)
    return {"by_campaign": out}
