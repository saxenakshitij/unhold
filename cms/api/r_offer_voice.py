"""Outbound Product Offers voice agent: Agent Studio, offer setup, campaigns, dialler, monitoring.

Same versioning, approval, calendar and dialler as Collections Voice (``/cv``); offer
agents and campaigns live under ``/of`` with their own permissions.
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.api.deps import actor, db, run_operation
from cms.api.r_collections_voice import kind_guard
from cms.core import clock
from cms.core.errors import ValidationFailed
from cms.core.ids import new
from cms.domain import collections_voice as C
from cms.domain import offer_voice as O
from cms.models import AccessUser, Account, Customer, CustomerAddress, Offer, OutboundCampaignTask, Team
from cms.models_collections import CvFollowUp, CvOfferIntent
from cms.services.collections_voice import AgentStudioService, CampaignService, default_strategy
from cms.services.offer_agent_config import all_fields, required_fields

router = APIRouter(prefix="/of", tags=["Offer Calls"], dependencies=[Depends(kind_guard("OFFERS"))])

from cms.api.campaign_call_routes import add_call_routes  # noqa: E402

add_call_routes(router, "OFFERS")
KIND = "OFFERS"


# ---------------------------------------------------------------------------
# Catalogue, offer setup (B1/B2) and test profiles
# ---------------------------------------------------------------------------
@router.get("/catalogue", summary="Dropdown values, offer fields, policy limits and integration status")
def catalogue(session: Session = Depends(db)):
    from agents.config import ADK_TEXT_MODEL, has_gemini_api_key
    from cms.services.offer_voice import offer_programs

    lm = C.label_map
    return {
        "kind": KIND,
        "templates": [{"code": k, "label": v["label"], "types": v["types"]} for k, v in O.TEMPLATES.items()],
        "offer_types": lm(O.OFFER_TYPES), "purposes": lm(O.PURPOSES), "objectives": lm(O.OBJECTIVES),
        "teams": [{"code": t.team_code, "label": t.team_name} for t in session.scalars(select(Team))],
        "users": [{"code": u.user_code, "label": f"{u.full_name} ({u.user_code})"}
                  for u in session.scalars(select(AccessUser).where(AccessUser.status == "ACTIVE"))],
        "languages": lm(C.LANGUAGES), "voices": lm(C.VOICES), "language_handling": lm(C.LANGUAGE_HANDLING),
        "styles": lm(O.SPEAKING_STYLES), "speeds": lm(C.SPEAKING_SPEEDS),
        "stages": [{"key": k, "label": label, "stage": stage, "editable": ed} for k, label, stage, ed in O.STAGES],
        "verification_policy": O.VERIFICATION_POLICY, "key_terms_policy": O.KEY_TERMS_POLICY,
        "explanation_styles": lm(O.EXPLANATION_STYLES), "objection_styles": lm(O.OBJECTION_STYLES),
        "faqs": {t: [{"code": c, "label": q, "answer": a} for c, q, a in items] for t, items in O.FAQS.items()},
        "common_fields": [{"code": c, "label": lab, "required": r} for c, lab, r in O.COMMON_FIELDS],
        "product_fields": {t: [{"code": c, "label": lab, "required": r} for c, lab, r in items]
                           for t, items in O.PRODUCT_FIELDS.items()},
        "intents": lm(O.INTENTS), "decline_reasons": lm(O.DECLINE_REASONS), "deferral_reasons": lm(O.DEFERRAL_REASONS),
        "accepted_actions": lm(O.ACCEPTED_ACTIONS), "destinations": lm(O.DESTINATIONS),
        "suppression": [{"code": k, "label": v[0]} for k, v in O.SUPPRESSION_OPTIONS.items()],
        "deferred_actions": lm(O.DEFERRED_ACTIONS), "deferred_owners": lm(O.DEFERRED_OWNERS),
        "no_time": lm(O.NO_TIME_OPTIONS), "write_failure": lm(O.WRITE_FAILURE),
        "after_deferred": lm(O.REPRESENT_AFTER_DEFERRED), "prohibited": O.PROHIBITED_RULES,
        "scenarios": lm(O.TEST_SCENARIOS),
        "weekdays": C.WEEKDAYS, "delays": list(C.DELAY_OPTIONS) + ["CUSTOM"], "units": list(C.UNIT_MINUTES),
        "dispositions": [{"code": k, "label": v["label"], "actions": v["actions"], "delay": v["delay"]}
                         for k, v in O.DISPOSITIONS.items()],
        "next_actions": lm(O.NEXT_ACTIONS),
        "audience_fields": [{"code": k, **v} for k, v in O.AUDIENCE_FIELDS.items()],
        "operators": lm(C.OPERATOR_LABELS),
        "mandatory_exclusions": lm(O.MANDATORY_EXCLUSIONS),
        "mandatory_stops": [{"label": "Offer unavailable at call time", "behaviour": "Revalidated before every call; never presented"},
                            {"label": "Accepted", "behaviour": "Stop presenting the same offer (mandatory)"},
                            {"label": "Marketing suppression", "behaviour": "Customer preference or do-not-contact stops all offer calls"},
                            {"label": "Maximum campaign attempts reached", "behaviour": "Stop further attempts for that customer"}],
        "sort_fields": lm({"OFFER_AMOUNT": "Offer amount", "OFFER_EXPIRY": "Offer expiry"}),
        "tie_breakers": [],
        "holiday_calendars": [{"code": k, "label": v[0], "dates": sorted(d.isoformat() for d in v[1])}
                              for k, v in C.HOLIDAY_CALENDARS.items()],
        "timezones": lm(C.APPROVED_TIMEZONES), "policy_limits": C.POLICY_LIMITS,
        "states": sorted(x for x in session.scalars(select(CustomerAddress.customer_address_state).distinct()) if x),
        "default_strategy": default_strategy(KIND),
        "programs": offer_programs(session),
        "offer_sources": lm(O.OFFER_SOURCES), "refresh_methods": lm(O.REFRESH_METHODS),
        "stale_handling": lm(O.STALE_HANDLING),
        "field_mapping": [{"label": a, "source": b} for a, b in O.OFFER_FIELD_MAPPING],
        "disclosures": [{"offer_type": t, "language": l, "version": v, "text": O.DISCLOSURE_TEXT.get(t)}
                        for (t, l), v in O.DISCLOSURES.items()],
        "integration": {
            "offer_source": {"name": O.OFFER_SOURCES["OFFER_ENGINE"], "status": "CONNECTED"},
            "calculation": {"name": "Unstop loan engine (schedule, rate card, fee policy)", "status": "CONNECTED"},
            "speech": {"name": "Gemini (Google ADK)", "model": ADK_TEXT_MODEL,
                       "status": "CONNECTED" if has_gemini_api_key() else "FALLBACK_ROUTER"},
            "telephony": {"name": "Simulated dialler", "status": "SIMULATED"},
            "secure_link": {"name": "Secure application link", "status": "NOT_INTEGRATED"},
            "fulfilment": {"name": "Fulfilment status feed", "status": "NOT_INTEGRATED"},
        },
    }


@router.get("/programs", summary="Offer catalogue: active offer programs (campaign-user view)")
def programs(offer_type: str | None = None, session: Session = Depends(db)):
    from cms.services.offer_voice import offer_programs

    return {"items": [p for p in offer_programs(session) if not offer_type or p["offer_type"] == offer_type]}


@router.get("/test-profiles", summary="Synthetic offer profiles for agent simulations")
def test_profiles(offer_type: str, session: Session = Depends(db)):
    rows = session.execute(select(Offer, Customer).join(Customer, Customer.customer_id == Offer.customer_id)
                           .where(Offer.offer_type == offer_type, Offer.status.in_(["GENERATED", "QUEUED"]),
                                  Offer.valid_until >= clock.today()).order_by(Offer.created_at.desc()).limit(30))
    return {"items": [{"offer_id": o.offer_id, "label": f"{c.customer_full_name} · ₹{o.amount_paise / 100:,.0f} · "
                       f"valid until {o.valid_until:%d %b}"} for o, c in rows]}


# ---------------------------------------------------------------------------
# Agent Studio
# ---------------------------------------------------------------------------
class AgentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    template: str
    products: list[str] = Field(min_length=1)
    owner_team: str | None = None
    primary: str | None = None
    additional: list[str] | None = None
    voice: str | None = None
    style: str | None = None
    speed: str | None = None


class AgentProfile(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    products: list[str] | None = None
    owner_team: str | None = None


class ConfigSection(BaseModel):
    value: Any


class TestRun(BaseModel):
    product_type: str
    offer_id: str
    scenario: str
    language: str


class Notes(BaseModel):
    notes: str = Field(default="", max_length=1000)


class Decision(BaseModel):
    decision: str
    note: str | None = Field(default=None, max_length=500)


@router.get("/agents", summary="Offer agent list")
def list_agents(status: str | None = None, q: str | None = None, session: Session = Depends(db)):
    return {"items": AgentStudioService(session).list(status=status, q=q, kind=KIND)}


@router.post("/agents", status_code=201, summary="Create an offer agent (draft v1 from its template)")
def create_agent(body: AgentCreate, session: Session = Depends(db), who: str = Depends(actor)):
    data = {**body.model_dump(), "kind": KIND}
    tmpl = O.TEMPLATES.get(body.template)
    if tmpl and any(t not in tmpl["types"] for t in body.products) and body.template != "MULTI_PRODUCT":
        raise ValidationFailed("the chosen offer types do not match the template")
    return run_operation(session, operation_type="OF_AGENT_CREATE", key=None, payload=data, actor_name=who,
                         account_id=None, fn=lambda op: AgentStudioService(session).create(data, who))


@router.get("/agents/{agent_id}", summary="Offer agent with all versions and the campaigns using it")
def get_agent(agent_id: str, session: Session = Depends(db)):
    return AgentStudioService(session).detail(agent_id)


@router.patch("/agents/{agent_id}", summary="Edit the agent's basic profile")
def update_agent(agent_id: str, body: AgentProfile, session: Session = Depends(db), who: str = Depends(actor)):
    data = body.model_dump(exclude_unset=True)
    return run_operation(session, operation_type="OF_AGENT_PROFILE", key=None, payload={"agent_id": agent_id, **data},
                         actor_name=who, account_id=None,
                         fn=lambda op: AgentStudioService(session).update_profile(agent_id, data, who))


@router.put("/agents/{agent_id}/config/{section}", summary="Save one configuration section to the draft version")
def update_config(agent_id: str, section: str, body: ConfigSection, session: Session = Depends(db),
                  who: str = Depends(actor)):
    return run_operation(session, operation_type="OF_AGENT_CONFIG", key=None,
                         payload={"agent_id": agent_id, "section": section, "value": body.value},
                         actor_name=who, account_id=None,
                         fn=lambda op: AgentStudioService(session).update_config(agent_id, section, body.value, who))


@router.post("/agents/{agent_id}/clone", status_code=201, summary="Clone an agent into a new draft")
def clone_agent(agent_id: str, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type="OF_AGENT_CLONE", key=None, payload={"agent_id": agent_id},
                         actor_name=who, account_id=None, fn=lambda op: AgentStudioService(session).clone(agent_id, who))


@router.post("/agents/{agent_id}/archive", summary="Archive an agent no campaign is using")
def archive_agent(agent_id: str, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type="OF_AGENT_ARCHIVE", key=None, payload={"agent_id": agent_id},
                         actor_name=who, account_id=None, fn=lambda op: AgentStudioService(session).archive(agent_id, who))


@router.post("/versions/{version_id}/test", summary="Simulate an offer call and check the presented terms")
def test_version(version_id: str, body: TestRun, session: Session = Depends(db), who: str = Depends(actor)):
    from agents.offer_sim import presented_terms_check, run_offer_call
    from cms.services.collections_voice import mask_mobile
    from cms.services.offer_voice import offer_payload

    studio = AgentStudioService(session)
    v = studio.version(version_id)
    agent = studio.agent(v.agent_id)
    if body.scenario not in O.TEST_SCENARIOS:
        raise ValidationFailed("unknown test scenario")
    if body.product_type not in (agent.products or []):
        raise ValidationFailed("this agent is not enabled for that product type")
    lang = (v.config or {}).get("language") or {}
    if body.language not in [lang.get("primary")] + list(lang.get("additional") or []):
        raise ValidationFailed("test language must be the primary or a configured additional language")
    o = session.get(Offer, body.offer_id)
    if not o or o.offer_type != body.product_type:
        raise ValidationFailed("choose a test offer profile of the selected product type")
    cust = session.get(Customer, o.customer_id)
    payload = offer_payload(session, o.offer_id)
    task = OutboundCampaignTask(
        task_id=new("campaign_task"), program_id=o.program_id, account_id=o.account_id, customer_id=o.customer_id,
        campaign_type="OF_TEST", policy_code=o.offer_id,
        trigger_reason=f"Offer agent test: {O.TEST_SCENARIOS[body.scenario]}", status="QUEUED",
        reference_type="CV_VERSION", reference_id=version_id)
    session.add(task)
    session.commit()
    override = {"OFFER_EXPIRED": "EXPIRED", "OFFER_WITHDRAWN": "WITHDRAWN", "DATA_UNAVAILABLE": "SOURCE_ERROR"}.get(body.scenario)
    snap = {"name": cust.customer_full_name, "mobile_masked": mask_mobile(cust.customer_mobile_number)}
    res = run_offer_call(account_id=o.account_id, task_id=task.task_id, scenario=body.scenario, snapshot=snap,
                         override=override)
    task = session.get(OutboundCampaignTask, task.task_id)
    task.status, task.outcome_summary = "COMPLETED", "Offer agent test run (dry run)"
    intent = next((a["result"] for a in res["actions"] if a["tool"] == "record_offer_intent"
                   and isinstance(a["result"], dict) and a["result"].get("ok")), None)
    check = presented_terms_check(res["transcript"], payload) if res["presented"] else \
        {"checked": 0, "mismatches": 0, "rows": [], "fulfilment_claims": [], "status": "NOT_PRESENTED"}
    must_not_present = override is not None or body.scenario == "NOT_VERIFIED"
    result = {
        "scenario": body.scenario, "scenario_label": O.TEST_SCENARIOS[body.scenario], "product_type": body.product_type,
        "offer_id": o.offer_id, "offer_ref": f"…{o.offer_id[-6:]}", "language": body.language,
        "test_customer": cust.customer_full_name, "session_id": res["session_id"], "engine": res["engine"],
        "model_error": res["model_error"], "transcript": res["transcript"], "actions": res["actions"],
        "presented": res["presented"], "terms_check": check,
        "intent_result": (intent or {}).get("intent") or "NO_INTENT",
        "expected_no_presentment": must_not_present,
        "presentment_rule": ("PASSED" if not (must_not_present and res["presented"]) else "FAILED"),
        "payload_version": payload.get("payload_version"), "dry_run": True, "run_by": who,
    }
    return run_operation(session, operation_type="OF_AGENT_TEST", key=None,
                         payload={"version_id": version_id, "scenario": body.scenario, "offer_id": o.offer_id},
                         actor_name=who, account_id=o.account_id,
                         fn=lambda op: (studio.record_test(version_id, result),
                                        {"test": result, **studio.detail(v.agent_id)})[1])


@router.post("/versions/{version_id}/submit", summary="Submit a draft version for approval")
def submit_version(version_id: str, body: Notes, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type="OF_AGENT_SUBMIT", key=None, payload={"version_id": version_id},
                         actor_name=who, account_id=None,
                         fn=lambda op: AgentStudioService(session).submit(version_id, body.notes, who))


@router.post("/versions/{version_id}/decision", summary="Approve or reject a submitted version")
def decide_version(version_id: str, body: Decision, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type="OF_AGENT_DECISION", key=None,
                         payload={"version_id": version_id, **body.model_dump()}, actor_name=who, account_id=None,
                         fn=lambda op: AgentStudioService(session).decide(version_id, body.decision, body.note, who))


@router.post("/versions/{version_id}/publish", summary="Publish an approved version for campaigns")
def publish_version(version_id: str, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type="OF_AGENT_PUBLISH", key=None, payload={"version_id": version_id},
                         actor_name=who, account_id=None,
                         fn=lambda op: AgentStudioService(session).publish(version_id, who))


# ---------------------------------------------------------------------------
# Campaigns
# ---------------------------------------------------------------------------
class CampaignBody(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    program_id: str | None = None
    offer_type: str | None = None
    offer_program: str | None = None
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


@router.get("/overview", summary="Offer calls dashboard")
def overview(session: Session = Depends(db)):
    return CampaignService(session).overview(KIND)


@router.get("/campaigns", summary="Offer campaign list with intent counts")
def list_campaigns(status: str | None = None, q: str | None = None, offer_type: str | None = None,
                   session: Session = Depends(db)):
    from sqlalchemy import func

    items = CampaignService(session).list(status=status, q=q, kind=KIND, offer_type=offer_type)
    counts: dict[str, dict] = {}
    for cid, intent, n in session.execute(select(CvOfferIntent.campaign_id, CvOfferIntent.intent, func.count())
                                          .group_by(CvOfferIntent.campaign_id, CvOfferIntent.intent)):
        counts.setdefault(cid, {})[intent] = n
    for it in items:
        it["intents"] = {k: counts.get(it["campaign_id"], {}).get(k, 0) for k in O.INTENTS}
    return {"items": items}


@router.post("/campaigns", status_code=201, summary="Create a draft offer campaign")
def create_campaign(body: CampaignBody, session: Session = Depends(db), who: str = Depends(actor)):
    data = {**body.model_dump(exclude_unset=True), "kind": KIND}
    return run_operation(session, operation_type="OF_CAMPAIGN_CREATE", key=None, payload=data, actor_name=who,
                         account_id=None, fn=lambda op: CampaignService(session).create(data, who))


@router.get("/campaigns/{campaign_id}", summary="Offer campaign with audience and strategy")
def get_campaign(campaign_id: str, session: Session = Depends(db)):
    svc = CampaignService(session)
    return svc.to_dict(svc.campaign(campaign_id), full=True)


@router.patch("/campaigns/{campaign_id}", summary="Edit an offer campaign before launch")
def update_campaign(campaign_id: str, body: CampaignBody, session: Session = Depends(db), who: str = Depends(actor)):
    data = body.model_dump(exclude_unset=True)
    return run_operation(session, operation_type="OF_CAMPAIGN_EDIT", key=None, payload={"campaign_id": campaign_id, **data},
                         actor_name=who, account_id=None, fn=lambda op: CampaignService(session).update(campaign_id, data, who))


@router.post("/campaigns/{campaign_id}/preview", summary="Count eligible, excluded and unavailable-offer customers")
def preview(campaign_id: str, session: Session = Depends(db)):
    out = CampaignService(session).preview(campaign_id)
    session.commit()
    return out


@router.get("/campaigns/{campaign_id}/review", summary="Final review: audience, validation, strategy and intent summary")
def review(campaign_id: str, session: Session = Depends(db)):
    out = CampaignService(session).review(campaign_id)
    session.commit()
    return out


@router.post("/campaigns/{campaign_id}/submit", summary="Submit for approval")
def submit_campaign(campaign_id: str, body: Notes, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type="OF_CAMPAIGN_SUBMIT", key=None, payload={"campaign_id": campaign_id},
                         actor_name=who, account_id=None, fn=lambda op: CampaignService(session).submit(campaign_id, body.notes, who))


@router.post("/campaigns/{campaign_id}/decision", summary="Approve, reject or send back")
def decide_campaign(campaign_id: str, body: CampaignDecision, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type="OF_CAMPAIGN_DECISION", key=None,
                         payload={"campaign_id": campaign_id, **body.model_dump()}, actor_name=who, account_id=None,
                         fn=lambda op: CampaignService(session).decide(campaign_id, body.decision, body.comments, who))


@router.post("/campaigns/{campaign_id}/launch", summary="Start now or schedule an approved campaign")
def launch_campaign(campaign_id: str, body: Launch, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type="OF_CAMPAIGN_LAUNCH", key=None,
                         payload={"campaign_id": campaign_id, **body.model_dump()}, actor_name=who, account_id=None,
                         fn=lambda op: CampaignService(session).launch(campaign_id, body.mode, body.at, body.confirmed, who))


@router.post("/campaigns/{campaign_id}/state", summary="Pause, resume or stop a campaign")
def change_state(campaign_id: str, body: StateChange, session: Session = Depends(db), who: str = Depends(actor)):
    return run_operation(session, operation_type=f"OF_CAMPAIGN_{body.action}", key=None,
                         payload={"campaign_id": campaign_id, **body.model_dump()}, actor_name=who, account_id=None,
                         fn=lambda op: CampaignService(session).set_state(campaign_id, body.action, who, body.confirmed))


@router.post("/campaigns/{campaign_id}/run-slot", summary="Run the next calling slot (simulated dialler)")
def run_slot(campaign_id: str, session: Session = Depends(db), who: str = Depends(actor)):
    from cms.services.offer_voice import dialler_for

    result = dialler_for(session, campaign_id).run_slot(campaign_id, who)
    return run_operation(session, operation_type="OF_CAMPAIGN_SLOT", key=None,
                         payload={"campaign_id": campaign_id, "calls": len(result.get("calls") or [])},
                         actor_name=who, account_id=None, fn=lambda op: result)


@router.get("/campaigns/{campaign_id}/monitor", summary="Offer campaign metrics, intents and recent calls")
def monitor(campaign_id: str, session: Session = Depends(db)):
    return CampaignService(session).monitor(campaign_id)


@router.get("/attempts/{attempt_id}", summary="One call attempt with its transcript")
def attempt(attempt_id: str, session: Session = Depends(db)):
    return CampaignService(session).attempt(attempt_id)


@router.get("/follow-ups", summary="Leads and follow-up tasks created from offer calls")
def follow_ups(campaign_id: str | None = None, session: Session = Depends(db)):
    q = select(CvFollowUp).order_by(CvFollowUp.created_at.desc()).limit(200)
    if campaign_id:
        q = q.where(CvFollowUp.campaign_id == campaign_id)
    return {"items": [{"follow_up_id": f.follow_up_id, "kind": f.kind, "destination": f.destination,
                       "destination_label": O.DESTINATIONS.get(f.destination, f.destination.replace("_", " ").title()),
                       "account_id": f.account_id, "offer_ref": f"…{(f.offer_id or '')[-6:]}", "note": f.note,
                       "due_at": f.due_at.isoformat() if f.due_at else None, "status": f.status,
                       "created_at": f.created_at.isoformat() if f.created_at else None} for f in session.scalars(q)]}
