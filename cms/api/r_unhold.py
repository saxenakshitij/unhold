"""Unhold: the voice engine's dashboard surface.

Unhold is a separate engine that acts on the CMS through its APIs. What it exposes
here is its own footprint: who the agents are, what they talked about, and what
they changed in the core.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query, WebSocket
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.api import serializers as s
from cms.api.deps import actor, db, idempotency_key, run_operation
from cms.core.errors import (ApiError, Conflict, IllegalState, NotFound, PolicyDenied,
                             ValidationFailed)
from cms.core.ids import new
from cms.core.security import authenticate
from cms.core.pii import mask_text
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


def _attribution(session: Session) -> dict[str, Any]:
    """Who did what on the voice harness. A call is *started* by the coordinator, but its
    work is done by specialists, so the footprint is credited by agent code:

    * turns an agent answered (``voice_turn.agent_code``) and how long they took;
    * actions it caused (``voice_action`` -> its tool call -> the agent that made it);
    * hand-offs to a person it made.
    """
    from cms.models_agent import AgentToolCall

    turns: dict[str, dict[str, Any]] = {}
    for sid, code, latency in session.execute(
            select(VoiceTurn.session_id, VoiceTurn.agent_code, VoiceTurn.latency_ms)
            .where(VoiceTurn.speaker == "AGENT", VoiceTurn.agent_code.is_not(None))):
        slot = turns.setdefault(code, {"sessions": set(), "turns": 0, "latency": []})
        slot["sessions"].add(sid)
        slot["turns"] += 1
        if latency is not None:
            slot["latency"].append(latency)
    call_agent: dict[str, str] = {}
    handoffs: dict[str, int] = {}
    for call_id, code, tool, status in session.execute(
            select(AgentToolCall.tool_call_id, AgentToolCall.agent_code,
                   AgentToolCall.tool_name, AgentToolCall.status)):
        call_agent[call_id] = code
        if tool == "handoff_to_human" and status in ("OK", "REPLAYED"):
            handoffs[code] = handoffs.get(code, 0) + 1
    return {"turns": turns, "call_agent": call_agent, "handoffs": handoffs}


def _agent(a: VoiceAgent, sessions: list[VoiceSession],
           actions: list[VoiceAction], extra: dict | None = None) -> dict:
    by_type: dict[str, int] = {}
    for action in actions:
        by_type[action.action_type] = by_type.get(action.action_type, 0) + 1
    return {**(extra or {}),
        "voice_agent_id": a.voice_agent_id, "code": a.agent_code,
        "name": a.agent_name, "persona": a.persona, "model": a.model,
        "languages": a.languages or [], "intents": a.handled_intents or [],
        "status": a.agent_status, "kind": a.kind, "direction": a.direction,
        "sessions": len(sessions),
        "completed": sum(1 for s in sessions if s.session_status == "COMPLETED"),
        "escalated": sum(1 for s in sessions if s.escalated),
        "actions": len(actions),
        "actions_by_type": by_type,
        "amount_moved_paise": sum(x.amount_paise for x in actions),
        "last_active_at": max((s.started_at for s in sessions), default=None),
    }


@router.get("/agents", summary="Voice agents with their footprint")
def agents(session: Session = Depends(db)):
    rows = list(session.scalars(select(VoiceAgent).where(VoiceAgent.kind != "library")
                                .order_by(VoiceAgent.agent_code)))
    sessions = list(session.scalars(select(VoiceSession)))
    actions = list(session.scalars(select(VoiceAction)))
    by_agent: dict[str, list] = {}
    for call in sessions:
        by_agent.setdefault(call.agent_id, []).append(call)
    by_session: dict[str, list] = {}
    for action in actions:
        by_session.setdefault(action.session_id, []).append(action)
    credit = _attribution(session)
    by_id = {call.voice_session_id: call for call in sessions}
    out = []
    for agent in rows:
        if agent.kind == "specialist":
            agent_sessions, agent_actions, extra = _specialist_footprint(agent, credit, by_id, actions)
        elif agent.kind == "coordinator":
            # it starts the calls; what it *did* is only its own tool calls' actions
            agent_sessions = by_agent.get(agent.voice_agent_id, [])
            agent_actions = [a for a in actions if a.tool_call_id
                             and credit["call_agent"].get(a.tool_call_id) == agent.agent_code]
            extra = _turn_stats(agent, credit)
        else:                                       # outbound campaign agents: one call, one agent
            agent_sessions = by_agent.get(agent.voice_agent_id, [])
            agent_actions = [action for call in agent_sessions
                             for action in by_session.get(call.voice_session_id, [])]
            extra = _turn_stats(agent, credit)
        out.append(_agent(agent, agent_sessions, agent_actions, extra))
    return {"items": out, "count": len(out)}


def _turn_stats(agent: VoiceAgent, credit: dict[str, Any]) -> dict[str, Any]:
    mine = credit["turns"].get(agent.agent_code) or {"turns": 0, "latency": []}
    latency = mine["latency"]
    return {"turns": mine["turns"], "avg_latency_ms": int(sum(latency) / len(latency)) if latency else None,
            "handoffs": credit["handoffs"].get(agent.agent_code, 0)}


def _specialist_footprint(agent: VoiceAgent, credit: dict[str, Any], by_id: dict[str, VoiceSession],
                          actions: list[VoiceAction]):
    """A specialist's calls are those it answered turns in, its actions those its own tool
    calls caused (not everything done anywhere on a call it touched)."""
    handled = (credit["turns"].get(agent.agent_code) or {}).get("sessions", set())
    sessions = [by_id[sid] for sid in handled if sid in by_id]
    mine = [a for a in actions if a.tool_call_id
            and credit["call_agent"].get(a.tool_call_id) == agent.agent_code]
    return sessions, mine, _turn_stats(agent, credit)


@router.get("/agents/{agent_id}", summary="One agent and its recent sessions")
def agent_detail(agent_id: str, session: Session = Depends(db)):
    agent = session.get(VoiceAgent, agent_id)
    if not agent:
        from cms.core.errors import NotFound

        raise NotFound("voice agent not found", details={"agent_id": agent_id})
    credit = _attribution(session)
    if agent.kind == "specialist":
        handled = (credit["turns"].get(agent.agent_code) or {}).get("sessions", set())
        sessions = list(session.scalars(
            select(VoiceSession).where(VoiceSession.voice_session_id.in_(handled))
            .order_by(VoiceSession.started_at.desc()).limit(50))) if handled else []
        ids = [s.voice_session_id for s in sessions]
        every = list(session.scalars(
            select(VoiceAction).where(VoiceAction.session_id.in_(ids)))) if ids else []
        actions = [a for a in every if a.tool_call_id
                   and credit["call_agent"].get(a.tool_call_id) == agent.agent_code]
    else:
        sessions = list(session.scalars(
            select(VoiceSession).where(VoiceSession.agent_id == agent_id)
            .order_by(VoiceSession.started_at.desc()).limit(50)))
        ids = [s.voice_session_id for s in sessions]
        actions = list(session.scalars(
            select(VoiceAction).where(VoiceAction.session_id.in_(ids)))) if ids else []
        if agent.kind == "coordinator":
            actions = [a for a in actions if a.tool_call_id
                       and credit["call_agent"].get(a.tool_call_id) == agent.agent_code]
    return {"agent": _agent(agent, sessions, actions, _turn_stats(agent, credit)),
            "sessions": [_session(s) for s in sessions]}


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
    return {"session_id": s.voice_session_id, "agent_id": s.agent_id,
            "customer_id": s.customer_id, "account_id": s.account_id,
            "channel": s.channel, "direction": getattr(s, "direction", "INBOUND"),
            "campaign_code": getattr(s, "campaign_code", None),
            "started_at": s.started_at.isoformat(),
            "ended_at": s.ended_at.isoformat() if s.ended_at else None,
            "duration_seconds": s.duration_seconds, "status": s.session_status,
            "intent": s.intent, "outcome": s.outcome, "sentiment": s.sentiment,
            "summary": mask_text(s.summary), "escalated": s.escalated}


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
    return {"session": _session(s),
            "agent": {"voice_agent_id": agent.voice_agent_id, "name": agent.agent_name,
                      "persona": agent.persona} if agent else None,
            "customer": {"customer_id": customer.customer_id,
                         "name": customer.customer_full_name,
                         "cif": customer.customer_cif} if customer else None,
            "actions": [{"voice_action_id": a.voice_action_id,
                         "action_type": a.action_type,
                         "reference_type": a.reference_type,
                         "reference_id": a.reference_id,
                         "description": mask_text(a.description),
                         "amount_paise": a.amount_paise,
                         "operation_id": _operation_for(db_session, a),
                         "acted_at": a.acted_at.isoformat()} for a in actions],
            "transcript": [{"turn_id": t.turn_id, "sequence_no": t.sequence_no,
                            "speaker": t.speaker, "text": mask_text(t.text),
                            "voice_action_id": t.voice_action_id,
                            "spoken_at": t.spoken_at.isoformat()}
                           for t in db_session.scalars(
                               select(VoiceTurn).where(VoiceTurn.session_id == session_id)
                               .order_by(VoiceTurn.sequence_no))]}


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
    auto-resolves (STP) or routes to the slab's configured approval team (NSTP).

    The business rules are shared with the agent tool (``VoiceRequestService``);
    authentication, RBAC and the Idempotency-Key header stay with this route."""
    def work(op):
        from cms.services.voice_requests import VoiceRequestService

        voice_actor = payload.agent_code or actor_name or "voice.agent"
        created = VoiceRequestService(session).create(
            account_id=payload.account_id, code=payload.service_request_code,
            actor=voice_actor, parameters=payload.parameters,
            requested_amount_paise=payload.requested_amount_paise,
            fee_policy_code=payload.fee_policy_code, fee_charge_id=payload.fee_charge_id,
            subject=payload.subject, description=payload.description)
        sr, evaluation = created["service_request"], created["evaluation"]

        if payload.session_id and session.get(VoiceSession, payload.session_id):
            decision = evaluation["decision"] if evaluation else sr.workflow_type
            session.add(VoiceAction(
                voice_action_id=new("voice_action"),
                session_id=payload.session_id,
                action_type="SERVICE_REQUEST",
                reference_type="SERVICE_REQUEST",
                reference_id=sr.service_request_id,
                description=f"{sr.catalogue_code} ({decision}): {payload.subject or sr.subject}"[:240],
                amount_paise=created["amount_paise"],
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


class AgentChatRequest(BaseModel):
    account_id: str = Field(..., min_length=1, max_length=64)
    message: str = Field(..., min_length=1, max_length=2000)
    session_id: str | None = Field(default=None, max_length=64)
    #: INBOUND (alias HARNESS): the voice harness, coordinator + specialists, with
    #: verification, confirmation and evidence. PRE_DUE_REMINDER | COLLECTIONS_OTS |
    #: SURPLUS_REFUND | DISPUTE_FORM: the outbound campaign agents (until W10).
    mode: str = Field(default="INBOUND", max_length=32)
    task_id: str | None = Field(default=None, max_length=64)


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

    _check_call_scope(session, payload.account_id, payload.task_id)
    session.close()  # the agent turn opens its own sessions
    if payload.mode.upper() in ("HARNESS", "INBOUND"):
        from agents.harness.llm import ModelFailed
        from agents.harness.orchestrator import run_turn

        try:
            turn = await run_turn(payload.account_id, payload.message,
                                  session_id=payload.session_id)
        except ModelFailed as exc:
            raise IllegalState(str(exc), code="NO_MODEL_CONFIGURED", status_code=503)
        return {"session_id": turn.session_id, "mode": "HARNESS", "engine": turn.engine,
                "reply": turn.reply, "tool_traces": turn.tool_traces,
                "logged_actions": turn.logged_actions, "state": turn.state,
                "agent": turn.agent, "language": turn.language, "route": turn.route,
                "confirmation": turn.confirmation,
                "usage": {"input_tokens": turn.input_tokens, "output_tokens": turn.output_tokens,
                          "cost_usd_micros": turn.cost_usd_micros, "latency_ms": turn.latency_ms},
                "warnings": turn.warnings}
    return await run_agent_turn(
        payload.account_id,
        payload.message,
        session_id=payload.session_id,
        mode=payload.mode,
        task_id=payload.task_id,
    )


@router.websocket("/live/{account_id}")
async def adk_live_voice(
    websocket: WebSocket,
    account_id: str,
    mode: str = "INBOUND",
    session_id: str | None = None,
    task_id: str | None = None,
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
        websocket, account_id, session_id=session_id, mode=mode, task_id=task_id
    )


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
    if task.campaign_type in ("SURPLUS_REFUND", "DISPUTE_FORM") and not payload.customer_response:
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
