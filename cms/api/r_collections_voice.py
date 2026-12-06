"""Collections Voice Agent platform: Agent Studio, campaigns, dialler, monitoring."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.api.deps import actor, db, run_operation
from cms.core.errors import ValidationFailed
from cms.core.ids import new
from cms.domain import collections_voice as C
from cms.models import AccessUser, Account, CustomerAddress, OutboundCampaignTask, Program, Team
from cms.services.collections_voice import (
    AgentStudioService, AudienceService, CampaignService, Dialler, default_strategy,
)

def kind_guard(kind: str):
    """Refuse ids that belong to the other voice module (collections vs offers)."""
    from cms.core.errors import NotFound
    from cms.models_collections import CvAgent, CvAgentVersion, CvCallAttempt, CvCampaign

    def check(request: Request, session: Session = Depends(db)) -> None:
        p = request.path_params
        row = None
        if "agent_id" in p:
            row = session.get(CvAgent, p["agent_id"])
        elif "version_id" in p:
            v = session.get(CvAgentVersion, p["version_id"])
            row = session.get(CvAgent, v.agent_id) if v else None
        elif "campaign_id" in p:
            row = session.get(CvCampaign, p["campaign_id"])
        elif "attempt_id" in p:
            at = session.get(CvCallAttempt, p["attempt_id"])
            row = session.get(CvCampaign, at.campaign_id) if at else None
        if row is not None and (row.kind or "COLLECTIONS") != kind:
            raise NotFound("not found in this module")
    return check


router = APIRouter(prefix="/cv", tags=["Collections Voice"], dependencies=[Depends(kind_guard("COLLECTIONS"))])

from cms.api.campaign_call_routes import add_call_routes  # noqa: E402

add_call_routes(router, "COLLECTIONS")


# ---------------------------------------------------------------------------
# Catalogue (dropdown values, policy limits, integration status)
# ---------------------------------------------------------------------------
@router.get("/catalogue", summary="Every dropdown value, policy limit and integration status")
def catalogue(session: Session = Depends(db)):
    from agents.config import ADK_TEXT_MODEL, has_gemini_api_key

    programs = [{"code": p.program_id, "label": p.program_name}
                for p in session.scalars(select(Program).order_by(Program.program_name))]
    teams = [{"code": t.team_code, "label": t.team_name} for t in session.scalars(select(Team))]
    users = [{"code": u.user_code, "label": f"{u.full_name} ({u.user_code})"}
             for u in session.scalars(select(AccessUser).where(AccessUser.status == "ACTIVE"))]
    return {
        "templates": [{"code": k, "label": v["label"], "objective": v["objective"], "actions": v["actions"],
                       "required_fields": v["required_fields"]} for k, v in C.TEMPLATES.items()],
        "objectives": C.label_map(C.OBJECTIVES),
        "campaign_objectives": C.label_map(C.CAMPAIGN_OBJECTIVES),
        "products": programs, "teams": teams, "users": users,
        "languages": C.label_map(C.LANGUAGES), "voices": C.label_map(C.VOICES),
        "language_handling": C.label_map(C.LANGUAGE_HANDLING),
        "styles": C.label_map(C.SPEAKING_STYLES), "speeds": C.label_map(C.SPEAKING_SPEEDS),
        "stages": [{"key": k, "label": label, "stage": stage} for k, label, stage in C.STAGES],
        "field_groups": [{"key": g, "label": label, "fields": [{"code": c, "label": lab} for c, lab in items]}
                         for g, (label, items) in C.CMS_FIELD_GROUPS.items()],
        "required_identity": C.REQUIRED_IDENTITY_FIELDS, "required_account": C.REQUIRED_ACCOUNT_FIELDS,
        "actions": [{"code": k, "label": v["label"], "write": v["write"], "approval": v.get("approval"),
                     "channel": v.get("channel")} for k, v in C.ACTIONS.items()],
        "policy_profiles": C.label_map(C.POLICY_PROFILES), "prohibited": C.PROHIBITED_RULES,
        "triggers": C.label_map(C.ESCALATION_TRIGGERS), "mandatory_triggers": C.MANDATORY_TRIGGERS,
        "destinations": C.label_map(C.ESCALATION_DESTINATIONS),
        "low_confidence": C.label_map(C.LOW_CONFIDENCE_FALLBACKS),
        "action_failure": C.label_map(C.ACTION_FAILURE_FALLBACKS),
        "scenarios": C.label_map(C.TEST_SCENARIOS),
        "weekdays": C.WEEKDAYS, "delays": list(C.DELAY_OPTIONS) + ["CUSTOM"], "units": list(C.UNIT_MINUTES),
        "dispositions": [{"code": k, "label": v["label"], "actions": v["actions"], "delay": v["delay"]}
                         for k, v in C.DISPOSITIONS.items()],
        "next_actions": C.label_map(C.NEXT_ACTIONS),
        "audience_fields": [{"code": k, **v} for k, v in C.AUDIENCE_FIELDS.items()],
        "operators": C.label_map(C.OPERATOR_LABELS),
        "mandatory_exclusions": C.label_map(C.MANDATORY_EXCLUSIONS),
        "mandatory_stops": [{"label": a, "behaviour": b} for a, b in C.MANDATORY_STOPS],
        "sort_fields": C.label_map(C.SORT_FIELDS), "tie_breakers": C.label_map(C.TIE_BREAKERS),
        "holiday_calendars": [{"code": k, "label": v[0], "dates": sorted(d.isoformat() for d in v[1])}
                              for k, v in C.HOLIDAY_CALENDARS.items()],
        "timezones": C.label_map(C.APPROVED_TIMEZONES),
        "policy_limits": C.POLICY_LIMITS,
        "field_mapping": [{"code": k, "label": C.CMS_FIELDS[k], "source": v} for k, v in C.FIELD_MAPPING.items()],
        "states": sorted(x for x in session.scalars(select(CustomerAddress.customer_address_state).distinct()) if x),
        "default_strategy": default_strategy(),
        "integration": {
            "cms": {"name": "Unstop Core CMS (in-process)", "environment": "local demo", "status": "CONNECTED"},
            "speech": {"name": "Gemini (Google ADK)", "model": ADK_TEXT_MODEL,
                       "status": "CONNECTED" if has_gemini_api_key() else "FALLBACK_ROUTER"},
            "telephony": {"name": "Simulated dialler", "status": "SIMULATED",
                          "note": "Calls are simulated; Twilio is not configured"},
            "sms": {"name": "Payment link via service request", "status": "SIMULATED"},
        },
    }


@router.get("/test-customers", summary="Approved test profiles for agent simulations")
def test_customers(program_ids: str | None = None, session: Session = Depends(db)):
    progs = [p for p in (program_ids or "").split(",") if p] or list(session.scalars(select(Program.program_id)))
    aud = AudienceService(session)
    out = []
    for pid in progs:
        for r in aud.candidates(pid):
            if r["overdue_paise"] > 0:
                out.append({"account_id": r["account_id"], "label": f"{r['name']} · {r['product']} · "
                            f"{r['dpd']} DPD · ₹{r['overdue_paise'] / 100:,.0f} overdue"})
    return {"items": out[:50]}


# ---------------------------------------------------------------------------
# Agent Studio
# ---------------------------------------------------------------------------
class AgentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    template: str
    products: list[str] = Field(min_length=1)
    objective: str
    owner_team: str | None = None


class AgentProfile(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    products: list[str] | None = None
    objective: str | None = None
    owner_team: str | None = None


class ConfigSection(BaseModel):
    value: Any


class TestRun(BaseModel):
    scenario: str
    language: str
    account_id: str


class Notes(BaseModel):
    notes: str = Field(default="", max_length=1000)


class Decision(BaseModel):
    decision: str
    note: str | None = Field(default=None, max_length=500)


@router.get("/agents", summary="Agent list")
def list_agents(status: str | None = None, q: str | None = None, session: Session = Depends(db)):
    return {"items": AgentStudioService(session).list(status=status, q=q)}


@router.post("/agents", status_code=201, summary="Create an agent (draft v1 from its template)")
def create_agent(body: AgentCreate, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type="CV_AGENT_CREATE", key=None, payload=body.model_dump(),
                         actor_name=who, account_id=None,
                         fn=lambda op: AgentStudioService(session).create(body.model_dump(), who))


@router.get("/agents/{agent_id}", summary="Agent with all versions and the campaigns using it")
def get_agent(agent_id: str, session: Session = Depends(db)):
    return AgentStudioService(session).detail(agent_id)


@router.patch("/agents/{agent_id}", summary="Edit the agent's basic profile")
def update_agent(agent_id: str, body: AgentProfile, session: Session = Depends(db), who: str = Depends(actor)):
    data = body.model_dump(exclude_unset=True)
    return run_operation(session, operation_type="CV_AGENT_PROFILE", key=None, payload={"agent_id": agent_id, **data},
                         actor_name=who, account_id=None,
                         fn=lambda op: AgentStudioService(session).update_profile(agent_id, data, who))


@router.put("/agents/{agent_id}/config/{section}", summary="Save one configuration section to the draft version")
def update_config(agent_id: str, section: str, body: ConfigSection, session: Session = Depends(db),
                  who: str = Depends(actor)):
    return run_operation(session, operation_type="CV_AGENT_CONFIG", key=None,
                         payload={"agent_id": agent_id, "section": section, "value": body.value},
                         actor_name=who, account_id=None,
                         fn=lambda op: AgentStudioService(session).update_config(agent_id, section, body.value, who))


@router.post("/agents/{agent_id}/clone", status_code=201, summary="Clone an agent into a new draft")
def clone_agent(agent_id: str, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type="CV_AGENT_CLONE", key=None, payload={"agent_id": agent_id},
                         actor_name=who, account_id=None,
                         fn=lambda op: AgentStudioService(session).clone(agent_id, who))


@router.post("/agents/{agent_id}/archive", summary="Archive an agent no campaign is using")
def archive_agent(agent_id: str, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type="CV_AGENT_ARCHIVE", key=None, payload={"agent_id": agent_id},
                         actor_name=who, account_id=None,
                         fn=lambda op: AgentStudioService(session).archive(agent_id, who))


@router.post("/versions/{version_id}/test", summary="Run a simulated conversation against a test customer")
def test_version(version_id: str, body: TestRun, session: Session = Depends(db), who: str = Depends(actor)):
    from agents.collections_sim import run_simulated_call

    studio = AgentStudioService(session)
    v = studio.version(version_id)
    if body.scenario not in C.TEST_SCENARIOS:
        raise ValidationFailed("unknown test scenario", details={"allowed": list(C.TEST_SCENARIOS)})
    if body.language not in C.LANGUAGES:
        raise ValidationFailed("unsupported test language", details={"allowed": list(C.LANGUAGES)})
    acc = session.get(Account, body.account_id)
    if not acc:
        raise ValidationFailed("unknown test customer")
    agent = studio.agent(v.agent_id)
    if acc.program_id not in (agent.products or []):
        raise ValidationFailed("the test customer is not on one of this agent's loan products")
    task = OutboundCampaignTask(
        task_id=new("campaign_task"), program_id=acc.program_id, account_id=acc.account_id,
        customer_id=acc.customer_id, campaign_type="CV_TEST", policy_code=version_id,
        trigger_reason=f"Agent Studio test: {C.TEST_SCENARIOS[body.scenario]}", status="QUEUED",
        reference_type="CV_VERSION", reference_id=version_id)
    session.add(task)
    session.commit()                      # the agent runtime writes in its own sessions
    snap = AudienceService(session).candidates(acc.program_id)
    snap = next(r for r in snap if r["account_id"] == acc.account_id)
    res = run_simulated_call(account_id=acc.account_id, task_id=task.task_id, scenario=body.scenario,
                             snapshot=snap)
    task = session.get(OutboundCampaignTask, task.task_id)
    task.status, task.outcome_summary = "COMPLETED", "Agent Studio test run (dry run)"
    result = {"scenario": body.scenario, "scenario_label": C.TEST_SCENARIOS[body.scenario],
              "language": body.language, "account_id": acc.account_id, "test_customer": snap["name"],
              "session_id": res["session_id"], "engine": res["engine"], "model_error": res["model_error"],
              "transcript": res["transcript"], "actions": res["actions"], "dry_run": True, "run_by": who}
    return run_operation(session, operation_type="CV_AGENT_TEST", key=None,
                         payload={"version_id": version_id, "scenario": body.scenario, "account_id": acc.account_id},
                         actor_name=who, account_id=acc.account_id,
                         fn=lambda op: (studio.record_test(version_id, result), {"test": result,
                                        **studio.detail(v.agent_id)})[1])


@router.post("/versions/{version_id}/submit", summary="Submit a draft version for approval")
def submit_version(version_id: str, body: Notes, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type="CV_AGENT_SUBMIT", key=None,
                         payload={"version_id": version_id, "notes": body.notes}, actor_name=who, account_id=None,
                         fn=lambda op: AgentStudioService(session).submit(version_id, body.notes, who))


@router.post("/versions/{version_id}/decision", summary="Approve or reject a submitted version")
def decide_version(version_id: str, body: Decision, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type="CV_AGENT_DECISION", key=None,
                         payload={"version_id": version_id, **body.model_dump()}, actor_name=who, account_id=None,
                         fn=lambda op: AgentStudioService(session).decide(version_id, body.decision, body.note, who))


@router.post("/versions/{version_id}/publish", summary="Publish an approved version for campaigns")
def publish_version(version_id: str, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type="CV_AGENT_PUBLISH", key=None, payload={"version_id": version_id},
                         actor_name=who, account_id=None,
                         fn=lambda op: AgentStudioService(session).publish(version_id, who))


# ---------------------------------------------------------------------------
# Campaigns
# ---------------------------------------------------------------------------
class CampaignBody(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    program_id: str | None = None
    objective: str | None = None
    agent_id: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    owner: str | None = None
    priority: str | None = None
    audience: dict | None = None
    strategy: dict | None = None
    notes: str | None = Field(default=None, max_length=1000)


class Launch(BaseModel):
    mode: Literal["NOW", "SCHEDULED"]
    at: str | None = None
    confirmed: bool = False


class StateChange(BaseModel):
    action: Literal["PAUSE", "RESUME", "STOP"]
    confirmed: bool = False


class CampaignDecision(BaseModel):
    decision: Literal["APPROVE", "REJECT", "SEND_BACK"]
    comments: str | None = Field(default=None, max_length=500)


@router.get("/overview", summary="Campaign dashboard: counts, live campaigns, recent calls")
def overview(session: Session = Depends(db)):
    return CampaignService(session).overview()


@router.get("/campaigns", summary="Campaign list")
def list_campaigns(status: str | None = None, q: str | None = None, session: Session = Depends(db)):
    return {"items": CampaignService(session).list(status=status, q=q)}


@router.post("/campaigns", status_code=201, summary="Create a draft campaign")
def create_campaign(body: CampaignBody, session: Session = Depends(db), who: str = Depends(actor)):
    data = body.model_dump(exclude_unset=True)
    return run_operation(session, operation_type="CV_CAMPAIGN_CREATE", key=None, payload=data,
                         actor_name=who, account_id=None,
                         fn=lambda op: CampaignService(session).create(data, who))


@router.get("/campaigns/{campaign_id}", summary="Campaign with its audience and strategy")
def get_campaign(campaign_id: str, session: Session = Depends(db)):
    svc = CampaignService(session)
    return svc.to_dict(svc.campaign(campaign_id), full=True)


@router.patch("/campaigns/{campaign_id}", summary="Edit a campaign before launch")
def update_campaign(campaign_id: str, body: CampaignBody, session: Session = Depends(db), who: str = Depends(actor)):
    data = body.model_dump(exclude_unset=True)
    return run_operation(session, operation_type="CV_CAMPAIGN_EDIT", key=None,
                         payload={"campaign_id": campaign_id, **data}, actor_name=who, account_id=None,
                         fn=lambda op: CampaignService(session).update(campaign_id, data, who))


@router.post("/campaigns/{campaign_id}/preview", summary="Count eligible and excluded customers")
def preview(campaign_id: str, session: Session = Depends(db)):
    out = CampaignService(session).preview(campaign_id)
    session.commit()
    return out


@router.get("/campaigns/{campaign_id}/review", summary="Final review: audience, validation, strategy summary")
def review(campaign_id: str, session: Session = Depends(db)):
    out = CampaignService(session).review(campaign_id)
    session.commit()
    return out


@router.post("/campaigns/{campaign_id}/submit", summary="Submit for approval")
def submit_campaign(campaign_id: str, body: Notes, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type="CV_CAMPAIGN_SUBMIT", key=None,
                         payload={"campaign_id": campaign_id, "notes": body.notes}, actor_name=who, account_id=None,
                         fn=lambda op: CampaignService(session).submit(campaign_id, body.notes, who))


@router.post("/campaigns/{campaign_id}/decision", summary="Approve, reject or send back")
def decide_campaign(campaign_id: str, body: CampaignDecision, session: Session = Depends(db),
                    who: str = Depends(actor)):
    return run_operation(session, operation_type="CV_CAMPAIGN_DECISION", key=None,
                         payload={"campaign_id": campaign_id, **body.model_dump()}, actor_name=who, account_id=None,
                         fn=lambda op: CampaignService(session).decide(campaign_id, body.decision, body.comments, who))


@router.post("/campaigns/{campaign_id}/launch", summary="Start now or schedule an approved campaign")
def launch_campaign(campaign_id: str, body: Launch, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type="CV_CAMPAIGN_LAUNCH", key=None,
                         payload={"campaign_id": campaign_id, **body.model_dump()}, actor_name=who, account_id=None,
                         fn=lambda op: CampaignService(session).launch(campaign_id, body.mode, body.at,
                                                                      body.confirmed, who))


@router.post("/campaigns/{campaign_id}/state", summary="Pause, resume or stop a campaign")
def change_state(campaign_id: str, body: StateChange, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type=f"CV_CAMPAIGN_{body.action}", key=None,
                         payload={"campaign_id": campaign_id, **body.model_dump()}, actor_name=who, account_id=None,
                         fn=lambda op: CampaignService(session).set_state(campaign_id, body.action, who,
                                                                         body.confirmed))


@router.post("/campaigns/{campaign_id}/run-slot", summary="Run the next calling slot (simulated dialler)")
def run_slot(campaign_id: str, session: Session = Depends(db), who: str = Depends(actor)):
    from cms.services.offer_voice import dialler_for

    result = dialler_for(session, campaign_id).run_slot(campaign_id, who)
    return run_operation(session, operation_type="CV_CAMPAIGN_SLOT", key=None,
                         payload={"campaign_id": campaign_id, "calls": len(result.get("calls") or [])},
                         actor_name=who, account_id=None, fn=lambda op: result)


@router.get("/campaigns/{campaign_id}/monitor", summary="Live campaign metrics and recent calls")
def monitor(campaign_id: str, session: Session = Depends(db)):
    return CampaignService(session).monitor(campaign_id)


@router.get("/attempts/{attempt_id}", summary="One call attempt with its transcript")
def attempt(attempt_id: str, session: Session = Depends(db)):
    return CampaignService(session).attempt(attempt_id)
