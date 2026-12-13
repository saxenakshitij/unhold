"""Collections Voice Agent platform: Agent Studio, audiences, campaigns, dialler.

Rules this module enforces (V1 spec):

* Every configuration change is a draft version. Only an APPROVED version can be
  published, the approver is never the submitter, and a campaign pins one
  PUBLISHED version for its whole life.
* A campaign may only narrow what its agent can do; central policy limits
  (calling hours, days, attempt caps, capacity) always win.
* Mandatory audience exclusions and stop conditions cannot be switched off.
* The dialler is simulated: telephony outcomes are drawn deterministically and
  connected calls are real agent conversations with a scripted customer. Every
  PTP, case, callback and follow-up the agent creates is written to the CMS.
"""
from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cms.core import clock
from cms.core.errors import Conflict, IllegalState, NotFound, ValidationFailed
from cms.core.ids import new
from cms.domain import collections_voice as C
from cms.models import (
    Account, AppliedBlockCode, BlockCode, Bill, CollectionAction, Customer, CustomerAddress,
    CustomerSignal, Delinquency, Dispute, OutboundCampaignTask, Program, ServiceRequest,
)
from cms.models_collections import (
    CvAgent, CvAgentVersion, CvCallAttempt, CvCampaign, CvCampaignContact,
)

TZ = ZoneInfo(C.POLICY_LIMITS["timezone"])
CLOSED_STATUSES = {"DORMANT_CLOSED", "USER_PRE_CLOSED", "USER_CLOSED", "FRAUD_CLOSED",
                   "WRITE_OFF_CLOSED"}
ACTIVE_CAMPAIGN_STATES = {"PENDING_APPROVAL", "APPROVED", "SCHEDULED", "RUNNING", "PAUSED"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def K(kind: str | None):
    """The fixed catalogue for a platform module: collections or product offers."""
    if (kind or "COLLECTIONS") == "OFFERS":
        from cms.domain import offer_voice
        return offer_voice
    return C


def disp_label(kind: str | None, code: str | None) -> str:
    return K(kind).DISPOSITIONS.get(code or "", {}).get("label", code or "")


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _iso(v: Any) -> Any:
    if isinstance(v, datetime):
        return _utc(v).isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return v


def mask_mobile(m: str | None) -> str | None:
    digits = "".join(ch for ch in (m or "") if ch.isdigit())
    return f"XXXXXX{digits[-4:]}" if len(digits) >= 10 else None


def contact_person(session, ct) -> tuple[str | None, str | None]:
    """A campaign contact's full name and registered mobile, shown in full on the Collections and Offers
    screens. Snapshots taken before the mobile was stored fall back to the customer record."""
    snap = (ct.snapshot or {}) if ct is not None else {}
    name, mobile = snap.get("name"), snap.get("mobile")
    if ct is not None and (not name or not mobile) and ct.customer_id:
        cust = session.get(Customer, ct.customer_id)
        if cust:
            name, mobile = name or cust.customer_full_name, mobile or cust.customer_mobile_number
    return name or snap.get("name_masked"), mobile


def mask_name(n: str | None) -> str:
    import re

    parts = re.sub(r"\s*\(.*?\)", "", n or "").split()
    return " ".join(p[0] + "*" * (len(p) - 1) for p in parts) or "—"


def _hm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def _minutes(delay: str | None, custom_value: Any = None, custom_unit: str | None = None) -> int:
    if not delay:
        return 0
    if delay == "CUSTOM":
        return int(custom_value or 0) * C.UNIT_MINUTES.get(custom_unit or "HOURS", 60)
    return C.DELAY_OPTIONS.get(delay, 0)


# ===========================================================================
# Agent Studio
# ===========================================================================
def _instructions(cfg: dict) -> str:
    """A version's instruction text; versions made before the single field get their stages joined."""
    if cfg.get("instructions"):
        return cfg["instructions"]
    st = cfg.get("stages") or {}
    text = "\n\n".join(f"{stage}: {st[key]}" for key, _, stage in C.STAGES if st.get(key))
    extra = cfg.get("additional_instructions")
    return f"{text}\n\n{extra}" if extra else text


class AgentStudioService:
    def __init__(self, session: Session):
        self.session = session

    # -- defaults ------------------------------------------------------------
    @staticmethod
    def default_config(template: str, kind: str = "COLLECTIONS") -> dict[str, Any]:
        if kind == "OFFERS":
            from cms.services.offer_agent_config import default_offer_config
            return default_offer_config(template)
        C.TEMPLATES[template]                                   # unknown templates fail here
        stages = {**C.DEFAULT_STAGE_TEXT, **C.TEMPLATE_STAGE_TEXT.get(template, {})}
        # Collections agents speak the customer's language automatically, read every mapped CMS
        # field and may take every catalogue action; the bank configures one plain-English
        # instruction and the guardrails.
        return {
            "instructions": C.default_instructions(template),
            "stages": stages,
            "additional_instructions": "",
            "documents": [],
            "cms_fields": list(C.CMS_FIELDS),
            "actions": list(C.ACTIONS),
            "guardrails": {
                "policy_profile": "RBI_FPC_COLLECTIONS",
                "verification_before_disclosure": True,
                "escalation_triggers": C.MANDATORY_TRIGGERS + ["VERIFICATION_FAILED", "CANNOT_RESOLVE"],
                "escalation_destination": "COLLECTIONS_FOLLOW_UP",
                "low_confidence": "CLARIFY",
                "action_failure": "FOLLOW_UP",
            },
        }

    # -- reads ---------------------------------------------------------------
    def agent(self, agent_id: str) -> CvAgent:
        a = self.session.get(CvAgent, agent_id)
        if not a:
            raise NotFound("agent not found", details={"agent_id": agent_id})
        return a

    def version(self, version_id: str) -> CvAgentVersion:
        v = self.session.get(CvAgentVersion, version_id)
        if not v:
            raise NotFound("agent version not found", details={"version_id": version_id})
        return v

    def versions(self, agent_id: str) -> list[CvAgentVersion]:
        return list(self.session.scalars(select(CvAgentVersion).where(
            CvAgentVersion.agent_id == agent_id).order_by(CvAgentVersion.version_no.desc())))

    def latest(self, agent_id: str) -> CvAgentVersion:
        return self.versions(agent_id)[0]

    def list(self, *, status: str | None = None, q: str | None = None, kind: str = "COLLECTIONS") -> list[dict]:
        rows = list(self.session.scalars(select(CvAgent).where(CvAgent.kind == kind)
                                         .order_by(CvAgent.updated_at.desc())))
        out = []
        for a in rows:
            d = self.summary(a)
            if status and d["status"] != status:
                continue
            if q and q.lower() not in a.name.lower():
                continue
            out.append(d)
        return out

    def summary(self, a: CvAgent) -> dict:
        vs = self.versions(a.agent_id)
        latest = vs[0] if vs else None
        published = next((v for v in vs if v.status == "PUBLISHED"), None)
        if a.status == "ARCHIVED":
            status = "ARCHIVED"
        elif latest and latest.status == "PENDING_APPROVAL":
            status = "PENDING_APPROVAL"
        elif published:
            status = "PUBLISHED"
        else:
            status = "DRAFT"
        cfg = (latest.config if latest else {}) or {}
        cat = K(a.kind)
        if a.kind == "OFFERS":
            names = {k: v for k, v in cat.OFFER_TYPES.items()}
        else:
            names = {p.program_id: p.program_name for p in self.session.scalars(select(Program))}
        return {
            "agent_id": a.agent_id, "kind": a.kind, "name": a.name, "description": a.description,
            "template": a.template, "template_label": cat.TEMPLATES[a.template]["label"],
            "objective": a.objective, "objective_label": cat.OBJECTIVES.get(a.objective, a.objective),
            "products": a.products or [], "product_names": [names.get(p, p) for p in a.products or []],
            "owner_team": a.owner_team, "status": status,
            "primary_language": (cfg.get("language") or {}).get("primary"),
            "current_version": published.version_no if published else (latest.version_no if latest else None),
            "published_version_id": published.version_id if published else None,
            "latest_version_id": latest.version_id if latest else None,
            "latest_version_no": latest.version_no if latest else None,
            "latest_version_status": latest.status if latest else None,
            "has_pending_changes": bool(published and latest and latest.version_id != published.version_id),
            "created_by": a.created_by, "updated_at": _iso(a.updated_at),
        }

    def version_dict(self, v: CvAgentVersion) -> dict:
        return {
            "version_id": v.version_id, "agent_id": v.agent_id, "version_no": v.version_no,
            "status": v.status, "config": v.config, "version_notes": v.version_notes,
            "created_by": v.created_by, "submitted_by": v.submitted_by,
            "submitted_at": _iso(v.submitted_at), "decided_by": v.decided_by,
            "decided_at": _iso(v.decided_at), "decision_note": v.decision_note,
            "published_by": v.published_by, "published_at": _iso(v.published_at),
            "test_runs": v.test_runs, "last_test": v.last_test,
            "checklist": self.checklist(v), "created_at": _iso(v.created_at),
        }

    def detail(self, agent_id: str) -> dict:
        a = self.agent(agent_id)
        vs = self.versions(agent_id)
        used_by = [{"campaign_id": c.campaign_id, "name": c.name, "status": c.status,
                    "version_id": c.agent_version_id}
                   for c in self.session.scalars(select(CvCampaign).where(CvCampaign.agent_id == agent_id))]
        return {"agent": self.summary(a), "versions": [self.version_dict(v) for v in vs],
                "campaigns": used_by}

    # -- writes --------------------------------------------------------------
    def _check_profile(self, data: dict, kind: str = "COLLECTIONS") -> None:
        cat = K(kind)
        if data.get("template") and data["template"] not in cat.TEMPLATES:
            raise ValidationFailed("unknown agent template", details={"allowed": list(cat.TEMPLATES)})
        if data.get("objective") and data["objective"] not in cat.OBJECTIVES:
            raise ValidationFailed("unknown primary objective", details={"allowed": list(cat.OBJECTIVES)})
        if "products" in data:
            if not data["products"]:
                raise ValidationFailed("choose at least one " + ("offer type" if kind == "OFFERS" else "loan product"),
                                       code="PRODUCT_REQUIRED")
            known = set(cat.OFFER_TYPES) if kind == "OFFERS" else set(self.session.scalars(select(Program.program_id)))
            bad = [p for p in data["products"] if p not in known]
            if bad:
                raise ValidationFailed("unknown loan product", details={"products": bad})

    def create(self, data: dict, actor: str) -> dict:
        if not (data.get("name") or "").strip():
            raise ValidationFailed("agent name is required", code="NAME_REQUIRED")
        kind = data.get("kind") or "COLLECTIONS"
        self._check_profile(data, kind)
        template = data["template"]
        if kind == "OFFERS":
            from cms.domain import offer_voice as OV
            objective = OV.OBJECTIVE
        else:
            objective = data.get("objective") or C.TEMPLATES[template]["objective"]
        a = CvAgent(agent_id=new("cv_agent"), kind=kind, name=data["name"].strip()[:120],
                    description=(data.get("description") or None), template=template,
                    products=list(dict.fromkeys(data["products"])), objective=objective,
                    owner_team=data.get("owner_team") or None, status="DRAFT", created_by=actor)
        self.session.add(a)
        self.session.flush()
        cfg = self.default_config(template, kind)
        if kind == "OFFERS":
            pass                          # language follows the customer; nothing to set here
        elif objective in ("OBTAIN_PTP", "BROKEN_PTP") and "RECORD_PTP" not in cfg["actions"]:
            cfg["actions"].append("RECORD_PTP")
        v = CvAgentVersion(version_id=new("cv_version"), agent_id=a.agent_id, version_no=1,
                           status="DRAFT", config=cfg, created_by=actor)
        self.session.add(v)
        self.session.flush()
        return self.detail(a.agent_id)

    def update_profile(self, agent_id: str, data: dict, actor: str) -> dict:
        a = self.agent(agent_id)
        if a.status == "ARCHIVED":
            raise IllegalState("an archived agent cannot be edited")
        data = {k: v for k, v in data.items() if v is not None}
        data.pop("template", None)          # fixed at creation
        if a.kind == "OFFERS":
            data.pop("objective", None)     # fixed for offer agents
        self._check_profile(data, a.kind)
        if "name" in data:
            if not data["name"].strip():
                raise ValidationFailed("agent name is required", code="NAME_REQUIRED")
            a.name = data["name"].strip()[:120]
        for k in ("description", "owner_team", "objective"):
            if k in data:
                setattr(a, k, data[k] or None if k != "objective" else data[k])
        if "products" in data:
            a.products = list(dict.fromkeys(data["products"]))
        self.session.flush()
        return self.detail(agent_id)

    def editable_draft(self, agent_id: str, actor: str) -> CvAgentVersion:
        """The draft to edit: the latest DRAFT, or a new draft copied from the latest."""
        a = self.agent(agent_id)
        if a.status == "ARCHIVED":
            raise IllegalState("an archived agent cannot be edited")
        latest = self.latest(agent_id)
        if latest.status == "DRAFT":
            return latest
        if latest.status == "PENDING_APPROVAL":
            raise IllegalState("this version is waiting for approval; it cannot be edited",
                               code="VERSION_PENDING_APPROVAL")
        if latest.status == "APPROVED":
            raise IllegalState("this version is approved; publish it or wait, then edit",
                               code="VERSION_APPROVED")
        v = CvAgentVersion(version_id=new("cv_version"), agent_id=agent_id,
                           version_no=latest.version_no + 1, status="DRAFT",
                           config=deepcopy(latest.config), created_by=actor)
        self.session.add(v)
        self.session.flush()
        return v

    def update_config(self, agent_id: str, section: str, value: Any, actor: str) -> dict:
        a = self.agent(agent_id)
        if a.kind == "OFFERS":
            from cms.services.offer_agent_config import OFFER_SECTIONS, check_offer_section, normalise_offer_section
            if section not in OFFER_SECTIONS:
                raise ValidationFailed("unknown configuration section", details={"allowed": sorted(OFFER_SECTIONS)})
            check_offer_section(section, value, a)
            v = self.editable_draft(agent_id, actor)
            cfg = deepcopy(v.config)
            cfg[section] = normalise_offer_section(section, value, cfg.get(section), a)
            v.config = cfg
            v.test_runs, v.last_test = 0, None
            self.session.flush()
            return self.detail(agent_id)
        allowed = {"instructions", "guardrails"}
        if section not in allowed:
            raise ValidationFailed("unknown configuration section", details={"allowed": sorted(allowed)})
        self._check_section(section, value)
        v = self.editable_draft(agent_id, actor)
        cfg = deepcopy(v.config)
        if section == "guardrails":
            value = {**cfg.get("guardrails", {}), **value}
            value["verification_before_disclosure"] = True       # enforced by bank policy
            value["policy_profile"] = value.get("policy_profile") or "RBI_FPC_COLLECTIONS"
            trig = list(dict.fromkeys(list(value.get("escalation_triggers") or []) + C.MANDATORY_TRIGGERS))
            value["escalation_triggers"] = trig
        if section == "instructions":
            value = str(value).strip()
        cfg[section] = value
        v.config = cfg
        v.test_runs = 0          # configuration changed: earlier tests no longer count
        v.last_test = None
        self.session.flush()
        return self.detail(agent_id)

    def _check_section(self, section: str, value: Any) -> None:
        if section == "language":
            if value.get("primary") not in C.LANGUAGES:
                raise ValidationFailed("unsupported primary language", details={"allowed": list(C.LANGUAGES)})
            bad = [x for x in value.get("additional") or [] if x not in C.LANGUAGES]
            if bad:
                raise ValidationFailed("unsupported additional language", details={"languages": bad})
            if value.get("voice") not in C.VOICES:
                raise ValidationFailed("voice is not an approved voice", details={"allowed": list(C.VOICES)})
            if value.get("handling") not in C.LANGUAGE_HANDLING:
                raise ValidationFailed("unknown language handling")
            if value.get("style") not in C.SPEAKING_STYLES or value.get("speed") not in C.SPEAKING_SPEEDS:
                raise ValidationFailed("unknown speaking style or speed")
        elif section == "stages":
            bad = [k for k in value if k not in dict((s[0], s) for s in C.STAGES)]
            if bad:
                raise ValidationFailed("unknown conversation stage", details={"stages": bad})
            for k, txt in value.items():
                if len(str(txt or "")) > 3000:
                    raise ValidationFailed(f"{k} instruction is too long (max 3,000 characters)")
        elif section == "instructions":
            if not str(value or "").strip():
                raise ValidationFailed("write the agent's instructions", details={"field": "instructions"})
            if len(str(value)) > C.MAX_INSTRUCTIONS:
                raise ValidationFailed(f"instructions are too long (max {C.MAX_INSTRUCTIONS:,} characters)")
        elif section == "additional_instructions":
            if len(str(value or "")) > 3000:
                raise ValidationFailed("additional instructions are too long (max 3,000 characters)")
        elif section == "cms_fields":
            bad = [f for f in value if f not in C.CMS_FIELDS]
            if bad:
                raise ValidationFailed("unknown or unmapped CMS field", details={"fields": bad})
        elif section == "actions":
            bad = [x for x in value if x not in C.ACTIONS]
            if bad:
                raise ValidationFailed("action is not in the platform catalogue", details={"actions": bad})
        elif section == "guardrails":
            bad = [t for t in value.get("escalation_triggers") or [] if t not in C.ESCALATION_TRIGGERS]
            if bad:
                raise ValidationFailed("unknown escalation trigger", details={"triggers": bad})
            if value.get("escalation_destination") and value["escalation_destination"] not in C.ESCALATION_DESTINATIONS:
                raise ValidationFailed("unknown escalation destination")
            if value.get("low_confidence") and value["low_confidence"] not in C.LOW_CONFIDENCE_FALLBACKS:
                raise ValidationFailed("unknown low-confidence fallback")
            if value.get("action_failure") and value["action_failure"] not in C.ACTION_FAILURE_FALLBACKS:
                raise ValidationFailed("unknown action-failure fallback")

    def checklist(self, v: CvAgentVersion) -> list[dict]:
        a = self.session.get(CvAgent, v.agent_id)
        if a.kind == "OFFERS":
            from cms.services.offer_agent_config import offer_checklist
            return offer_checklist(a, v)
        cfg = v.config or {}
        g = cfg.get("guardrails") or {}
        instructions_ok = bool(str(_instructions(cfg)).strip())
        guard_ok = bool(g.get("escalation_destination") and g.get("low_confidence") and g.get("action_failure")
                        and set(C.MANDATORY_TRIGGERS) <= set(g.get("escalation_triggers") or []))
        return [
            {"key": "instructions", "label": "Conversation instructions written", "ok": instructions_ok,
             "detail": None if instructions_ok else "Write what the agent should do on the call"},
            {"key": "guardrails", "label": "Guardrails and escalation present", "ok": guard_ok,
             "detail": None if guard_ok else "Set escalation destination and both fallbacks"},
        ]

    def submit(self, version_id: str, notes: str, actor: str) -> dict:
        v = self.version(version_id)
        if v.status != "DRAFT":
            raise IllegalState("only a draft version can be submitted", details={"status": v.status})
        if not (notes or "").strip():
            raise ValidationFailed("version notes are required before submitting", code="NOTES_REQUIRED")
        failing = [c for c in self.checklist(v) if not c["ok"]]
        if failing:
            raise ValidationFailed("the validation checklist is not complete", code="CHECKLIST_INCOMPLETE",
                                   details={"failing": failing})
        v.status = "PENDING_APPROVAL"
        v.version_notes = notes.strip()[:500]
        v.submitted_by, v.submitted_at = actor, _now()
        self.session.flush()
        return self.detail(v.agent_id)

    def decide(self, version_id: str, decision: str, note: str | None, actor: str) -> dict:
        v = self.version(version_id)
        if v.status != "PENDING_APPROVAL":
            raise IllegalState("this version is not waiting for approval", details={"status": v.status})
        if actor == v.submitted_by:
            raise Conflict("you submitted this version; another approver must decide",
                           code="MAKER_CHECKER_VIOLATION")
        decision = decision.upper()
        if decision not in ("APPROVE", "REJECT"):
            raise ValidationFailed("decision must be APPROVE or REJECT")
        if decision == "REJECT" and not (note or "").strip():
            raise ValidationFailed("a reason is required to reject", code="NOTE_REQUIRED")
        v.status = "APPROVED" if decision == "APPROVE" else "REJECTED"
        v.decided_by, v.decided_at, v.decision_note = actor, _now(), (note or None)
        self.session.flush()
        return self.detail(v.agent_id)

    def publish(self, version_id: str, actor: str) -> dict:
        """Publish the working version directly once its checklist passes (no separate test or
        approval step). An already approved version from the earlier flow also publishes."""
        v = self.version(version_id)
        a = self.agent(v.agent_id)
        direct = v.status in ("DRAFT", "PENDING_APPROVAL")
        if direct:
            failing = [c for c in self.checklist(v) if not c["ok"]]
            if failing:
                raise ValidationFailed("the validation checklist is not complete", code="CHECKLIST_INCOMPLETE",
                                       details={"failing": failing})
        elif v.status != "APPROVED":
            raise IllegalState("only an approved version can be published", details={"status": v.status})
        for old in self.session.scalars(select(CvAgentVersion).where(
                CvAgentVersion.agent_id == v.agent_id, CvAgentVersion.status == "PUBLISHED")):
            old.status = "SUPERSEDED"
        v.status = "PUBLISHED"
        v.published_by, v.published_at = actor, _now()
        a = self.agent(v.agent_id)
        a.published_version_id = v.version_id
        a.status = "PUBLISHED"
        self.session.flush()
        return self.detail(v.agent_id)

    def clone(self, agent_id: str, actor: str) -> dict:
        a = self.agent(agent_id)
        src = self.latest(agent_id)
        b = CvAgent(agent_id=new("cv_agent"), kind=a.kind, name=f"Copy of {a.name}"[:120], description=a.description,
                    template=a.template, products=list(a.products or []), objective=a.objective,
                    owner_team=a.owner_team, status="DRAFT", created_by=actor)
        self.session.add(b)
        self.session.flush()
        self.session.add(CvAgentVersion(version_id=new("cv_version"), agent_id=b.agent_id, version_no=1,
                                        status="DRAFT", config=deepcopy(src.config), created_by=actor))
        self.session.flush()
        return self.detail(b.agent_id)

    def archive(self, agent_id: str, actor: str) -> dict:
        a = self.agent(agent_id)
        busy = [c.name for c in self.session.scalars(select(CvCampaign).where(
            CvCampaign.agent_id == agent_id, CvCampaign.status.in_(ACTIVE_CAMPAIGN_STATES)))]
        if busy:
            raise Conflict("this agent is used by campaigns that are not finished",
                           code="AGENT_IN_USE", details={"campaigns": busy})
        a.status, a.archived_by, a.archived_at = "ARCHIVED", actor, _now()
        self.session.flush()
        return self.detail(agent_id)

    def record_test(self, version_id: str, result: dict) -> None:
        v = self.version(version_id)
        v.test_runs = (v.test_runs or 0) + 1
        v.last_test = result
        self.session.flush()


# ===========================================================================
# Audience
# ===========================================================================
class AudienceService:
    def __init__(self, session: Session):
        self.session = session

    def _ptp_status(self, account_id: str) -> tuple[str, CollectionAction | None]:
        from cms.services.collections import CollectionsService

        ptp = self.session.scalar(select(CollectionAction).where(
            CollectionAction.account_id == account_id, CollectionAction.action_type == "PTP")
            .order_by(CollectionAction.acted_at.desc()))
        if not ptp:
            return "NO_PTP", None
        s = CollectionsService(self.session).ptp_status(ptp)["status"]
        return {"OPEN": "ACTIVE"}.get(s, s), ptp

    def snapshot(self, acc: Account, cust: Customer, delinq: Delinquency | None, prog: Program) -> dict:
        from cms.services.ledger import LedgerService

        bal = LedgerService(self.session).balance(acc.account_id)
        bill = self.session.scalar(select(Bill).where(Bill.account_id == acc.account_id)
                                   .order_by(Bill.statement_date.desc()))
        due = (delinq.oldest_due_date if delinq and delinq.oldest_due_date
               else (bill.payment_due_date if bill else None))
        overdue = int(delinq.overdue_amount_paise or 0) if delinq else 0
        ptp_status, ptp = self._ptp_status(acc.account_id)
        last = self.session.scalar(select(CvCallAttempt).where(CvCallAttempt.account_id == acc.account_id)
                                   .order_by(CvCallAttempt.started_at.desc()))
        addr = self.session.scalar(select(CustomerAddress).where(CustomerAddress.customer_id == cust.customer_id))
        return {
            "account_id": acc.account_id, "account_number": acc.account_number,
            "customer_id": cust.customer_id, "name": cust.customer_full_name,
            "name_masked": mask_name(cust.customer_full_name),
            "mobile_masked": mask_mobile(cust.customer_mobile_number),
            "mobile": cust.customer_mobile_number,
            "program_id": prog.program_id, "product": prog.program_name,
            "account_status": acc.account_status, "lifecycle": acc.account_lifecycle,
            "dpd": int(delinq.dpd) if delinq else 0, "bucket": delinq.bucket if delinq else "CURRENT",
            "overdue_paise": overdue, "outstanding_paise": int(bal.total_outstanding_paise),
            "minimum_due_paise": int(bill.minimum_amount_due_paise) if bill else None,
            "due_date": due.isoformat() if due else None,
            "last_payment_date": acc.last_payment_date.isoformat() if acc.last_payment_date else None,
            "last_payment_paise": acc.last_payment_paise,
            "ptp_status": ptp_status,
            "ptp_date": ptp.ptp_date.isoformat() if ptp and ptp.ptp_date else None,
            "ptp_amount_paise": ptp.ptp_amount_paise if ptp else None,
            "last_call_at": _iso(last.started_at) if last else None,
            "last_disposition": last.disposition if last else None,
            # Preferred language is not mapped in this CMS: the bank default applies.
            "language": "en-IN",
            "state": addr.customer_address_state if addr else None,
            "account_open_date": acc.account_open_date.isoformat() if acc.account_open_date else None,
        }

    def candidates(self, program_id: str) -> list[dict]:
        prog = self.session.get(Program, program_id)
        if not prog:
            raise NotFound("loan product not found", details={"program_id": program_id})
        rows = self.session.execute(
            select(Account, Customer, Delinquency)
            .join(Customer, Customer.customer_id == Account.customer_id)
            .outerjoin(Delinquency, Delinquency.account_id == Account.account_id)
            .where(Account.program_id == program_id))
        return [self.snapshot(a, c, d, prog) for a, c, d in rows]

    @staticmethod
    def _match(row: dict, f: dict) -> bool:
        field, op, value = f.get("field"), f.get("op"), f.get("value")
        key = {"PRODUCT": "program_id", "ACCOUNT_STATUS": "account_status", "DPD": "dpd",
               "BUCKET": "bucket", "OVERDUE_AMOUNT": "overdue_paise", "TOTAL_OUTSTANDING": "outstanding_paise",
               "DUE_DATE": "due_date", "PTP_STATUS": "ptp_status", "LAST_DISPOSITION": "last_disposition",
               "LANGUAGE": "language", "STATE": "state"}[field]
        v = row.get(key)
        spec = C.AUDIENCE_FIELDS[field]
        if spec["type"] in ("number", "amount"):
            v = int(v or 0)
            if op == "BETWEEN":
                lo, hi = value
                return int(lo) <= v <= int(hi)
            x = int(value)
            return {"EQ": v == x, "GT": v > x, "LT": v < x}[op]
        if spec["type"] == "date":
            if not v:
                return False
            if op == "BETWEEN":
                return value[0] <= v <= value[1]
            return {"ON": v == value, "BEFORE": v < value, "AFTER": v > value}[op]
        if spec["type"] == "multi":
            vals = value if isinstance(value, list) else [value]
            return (v in vals) if op == "IN" else (v not in vals)
        return (v == value) if op == "IS" else (v != value)

    @staticmethod
    def validate_filters(filters: list[dict]) -> None:
        for f in filters:
            spec = C.AUDIENCE_FIELDS.get(f.get("field"))
            if not spec:
                raise ValidationFailed("unknown filter field", details={"field": f.get("field")})
            if f.get("op") not in spec["ops"]:
                raise ValidationFailed(f"operator not allowed for {spec['label']}",
                                       details={"allowed": spec["ops"]})
            val = f.get("value")
            if val in (None, "", []):
                raise ValidationFailed(f"{spec['label']} filter needs a value")
            if f["op"] == "BETWEEN" and (not isinstance(val, list) or len(val) != 2):
                raise ValidationFailed(f"{spec['label']} 'between' needs a from and a to value")

    def _restricted(self, account_ids: list[str], customer_ids: list[str]) -> set[str]:
        cats = C.POLICY_LIMITS["restrictive_block_categories"]
        blocked = set(self.session.scalars(
            select(AppliedBlockCode.account_id).join(BlockCode, BlockCode.block_code_id == AppliedBlockCode.block_code_id)
            .where(AppliedBlockCode.account_id.in_(account_ids), AppliedBlockCode.status == "ACTIVE",
                   BlockCode.block_code_category.in_(cats))))
        held = set(self.session.scalars(select(CustomerSignal.customer_id).where(
            CustomerSignal.customer_id.in_(customer_ids), CustomerSignal.status == "ACTIVE")))
        return blocked | {f"cust:{c}" for c in held}

    def _open_disputes(self, account_ids: list[str]) -> set[str]:
        d = set(self.session.scalars(select(Dispute.account_id).where(
            Dispute.account_id.in_(account_ids), Dispute.resolved_at.is_(None))))
        s = set(self.session.scalars(select(ServiceRequest.account_id).where(
            ServiceRequest.account_id.in_(account_ids), ServiceRequest.service_request_category == "COMPLAINT",
            ServiceRequest.service_request_status.notin_(["CLOSED", "RESOLVED", "REJECTED", "CANCELLED"]))))
        return d | s

    def _suppressed_numbers(self) -> set[str]:
        return set(self.session.scalars(select(CvCampaignContact.account_id).where(
            CvCampaignContact.status == "SUPPRESSED")))

    def evaluate(self, program_id: str, audience: dict, strategy: dict | None = None) -> dict:
        filters = audience.get("filters") or []
        exclusions = audience.get("exclusions") or []
        self.validate_filters(filters + exclusions)
        rows = self.candidates(program_id)
        logic = audience.get("logic", "AND")
        if filters:
            if logic == "OR":
                rows = [r for r in rows if any(self._match(r, f) for f in filters)]
            else:
                rows = [r for r in rows if all(self._match(r, f) for f in filters)]
        matched = len(rows)
        user_excluded = 0
        if exclusions:
            keep = [r for r in rows if not any(self._match(r, f) for f in exclusions)]
            user_excluded = len(rows) - len(keep)
            rows = keep
        reasons = {k: 0 for k in C.MANDATORY_EXCLUSIONS}
        ids = [r["account_id"] for r in rows]
        restricted = self._restricted(ids, [r["customer_id"] for r in rows]) if ids else set()
        disputes = self._open_disputes(ids) if ids else set()
        suppressed = self._suppressed_numbers()
        eligible, invalid_contact, seen_mobiles, duplicates = [], 0, set(), 0
        for r in rows:
            reason = None
            if r["account_status"] in CLOSED_STATUSES or r["lifecycle"] in ("WRITTEN_OFF", "CLOSED"):
                reason = "CLOSED_OR_INELIGIBLE"
            elif r["overdue_paise"] <= 0:
                reason = "NO_OVERDUE"
            elif r["account_id"] in restricted or f"cust:{r['customer_id']}" in restricted:
                reason = "CONTACT_RESTRICTED"
            elif not r["mobile_masked"] or r["account_id"] in suppressed:
                reason = "INVALID_NUMBER"
                invalid_contact += 1
            elif r["account_id"] in disputes:
                reason = "OPEN_DISPUTE"
            if reason:
                reasons[reason] += 1
                continue
            eligible.append(r)
        eligible = self.sort(eligible, (strategy or {}).get("priority") or {})
        unique = []
        for r in eligible:
            key = r["customer_id"]
            if key in seen_mobiles:
                duplicates += 1
                reasons["DUPLICATE"] += 1
                continue
            seen_mobiles.add(key)
            unique.append(r)
        sample = [{k: r[k] for k in ("name", "account_number", "dpd", "bucket", "overdue_paise",
                                     "language", "mobile", "ptp_status")}
                  | {"account_ref": f"…{str(r['account_number'])[-4:]}", "contact_status": "Valid · CMS registered mobile"}
                  for r in unique[:10]]
        return {
            "matched": matched, "eligible": len(unique),
            "excluded": user_excluded + sum(reasons.values()),
            "excluded_by_filters": user_excluded,
            "exclusion_breakdown": [{"code": k, "label": C.MANDATORY_EXCLUSIONS[k], "count": n}
                                    for k, n in reasons.items()],
            "invalid_contact": invalid_contact, "duplicates": duplicates,
            "sample": sample, "rows": unique, "as_of": _now().isoformat(),
        }

    @staticmethod
    def sort(rows: list[dict], prio: dict) -> list[dict]:
        field = prio.get("sort") or "DPD"
        desc = (prio.get("order") or "DESC") == "DESC"
        tie = prio.get("tie")
        ptp_rank = {"BROKEN": 0, "ACTIVE": 1, "NO_PTP": 2, "KEPT": 3}

        def primary(r):
            if field == "DPD":
                return r["dpd"]
            if field == "OVERDUE_AMOUNT":
                return r["overdue_paise"]
            if field == "DUE_DATE":
                return r["due_date"] or "9999-12-31"
            return ptp_rank.get(r["ptp_status"], 9)

        def tiebreak(r):
            if tie == "OLDEST_DUE_DATE":
                return r["due_date"] or "9999-12-31"
            if tie == "HIGHEST_OVERDUE":
                return -r["overdue_paise"]
            if tie == "OLDEST_ACCOUNT":
                return r["account_open_date"] or "9999-12-31"
            return 0

        ordered = sorted(rows, key=tiebreak)
        return sorted(ordered, key=primary, reverse=desc)


# ===========================================================================
# Campaigns
# ===========================================================================
def default_strategy(kind: str = "COLLECTIONS") -> dict:
    if kind == "OFFERS":
        from cms.domain import offer_voice as OV
        s = default_strategy()
        s["retry"] = OV.default_retry_table()
        s["priority"] = {"sort": "OFFER_AMOUNT", "order": "DESC", "tie": None}
        s["callbacks"]["horizon"] = "3D"
        s["attempts"]["max_campaign"] = 3
        s.update(OV.default_offer_strategy())
        return s
    return {
        "calendar": {"days": ["MON", "TUE", "WED", "THU", "FRI", "SAT"], "exclude_holidays": True,
                     "holiday_calendar": "IN_NATIONAL", "timezone": C.POLICY_LIMITS["timezone"]},
        "window": {"start": "10:00", "end": "18:00", "same_all_days": True,
                   "saturday": {"start": "10:00", "end": "14:00"}, "sunday": None},
        "attempts": {"max_campaign": 3, "max_day": 1, "min_gap": "24H", "custom_gap_value": None,
                     "custom_gap_unit": "HOURS", "count_unanswered": True},
        "retry": C.default_retry_table(),
        "callbacks": {"enabled": True, "scheduling": "CUSTOMER_SELECTED", "horizon": "3D",
                      "owner": "SAME_AGENT", "missed": "RETRY_ONCE"},
        "capacity": {"max_calls_day": 100, "max_unique_day": 50, "max_concurrent": 3, "mode": "GRADUAL"},
        "priority": {"sort": "DPD", "order": "DESC", "tie": "HIGHEST_OVERDUE"},
        "numbers": {"source": "CMS_REGISTERED_MOBILE", "sequence": "PRIMARY_ONLY",
                    "alternate_after": None, "max_numbers": 1, "stop_alternate_after_rpc": True},
    }


HORIZON_DAYS = {"SAME_DAY": 0, "1D": 1, "3D": 3, "7D": 7}
SORT_LABELS = {**C.SORT_FIELDS, "OFFER_AMOUNT": "Offer amount", "OFFER_EXPIRY": "Offer expiry"}


class CampaignService:
    def __init__(self, session: Session):
        self.session = session
        self.studio = AgentStudioService(session)
        self.audience = AudienceService(session)

    def campaign(self, campaign_id: str) -> CvCampaign:
        c = self.session.get(CvCampaign, campaign_id)
        if not c:
            raise NotFound("campaign not found", details={"campaign_id": campaign_id})
        return c

    def to_dict(self, c: CvCampaign, *, full: bool = False) -> dict:
        a = self.session.get(CvAgent, c.agent_id)
        v = self.session.get(CvAgentVersion, c.agent_version_id)
        prog = self.session.get(Program, c.program_id)
        if c.kind == "OFFERS":
            from cms.domain import offer_voice as OV
            obj_label = OV.OBJECTIVES[OV.OBJECTIVE]
        else:
            obj_label = C.CAMPAIGN_OBJECTIVES.get(c.objective, c.objective)
        d = {
            "campaign_id": c.campaign_id, "kind": c.kind, "name": c.name, "description": c.description,
            "program_id": c.program_id, "product": prog.program_name if prog else c.program_id,
            "offer_type": c.offer_type, "offer_program": c.offer_program,
            "offer_type_label": K("OFFERS").OFFER_TYPES.get(c.offer_type) if c.offer_type else None,
            "objective": c.objective, "objective_label": obj_label,
            "agent_id": c.agent_id, "agent_name": a.name if a else None,
            "agent_version_id": c.agent_version_id, "agent_version_no": v.version_no if v else None,
            "agent_version_status": v.status if v else None,
            "start_date": c.start_date.isoformat(), "end_date": c.end_date.isoformat(),
            "owner": c.owner, "priority": c.priority, "status": c.status,
            "audience_size": (c.last_preview or {}).get("eligible"),
            "created_by": c.created_by, "submitted_by": c.submitted_by, "decided_by": c.decided_by,
            "decision_note": c.decision_note, "launched_by": c.launched_by,
            "launch_mode": c.launch_mode, "scheduled_launch_at": _iso(c.scheduled_launch_at),
            "launched_at": _iso(c.launched_at), "last_slot_at": _iso(c.last_slot_at),
            "status_changed_by": c.status_changed_by, "updated_at": _iso(c.updated_at),
        }
        if full:
            d |= {"audience": c.audience, "strategy": c.strategy, "notes": c.notes,
                  "last_preview": c.last_preview}
        return d

    def list(self, *, status: str | None = None, q: str | None = None, kind: str = "COLLECTIONS",
             offer_type: str | None = None) -> list[dict]:
        out = []
        for c in self.session.scalars(select(CvCampaign).where(CvCampaign.kind == kind)
                                      .order_by(CvCampaign.updated_at.desc())):
            if offer_type and c.offer_type != offer_type:
                continue
            if status and c.status != status:
                continue
            if q and q.lower() not in c.name.lower():
                continue
            out.append(self.to_dict(c))
        return out

    # -- edit ----------------------------------------------------------------
    def _apply(self, c: CvCampaign, data: dict) -> None:
        if "name" in data:
            if not (data["name"] or "").strip():
                raise ValidationFailed("campaign name is required", code="NAME_REQUIRED")
            c.name = data["name"].strip()[:120]
        if "description" in data:
            c.description = data["description"] or None
        if "program_id" in data:
            if not self.session.get(Program, data["program_id"]):
                raise ValidationFailed("unknown loan product")
            c.program_id = data["program_id"]
        if "objective" in data and c.kind != "OFFERS":
            if data["objective"] not in C.CAMPAIGN_OBJECTIVES:
                raise ValidationFailed("unknown campaign objective")
            c.objective = data["objective"]
        if c.kind == "OFFERS" and ("offer_type" in data or "offer_program" in data):
            from cms.services.offer_voice import offer_programs
            otype = data.get("offer_type") or c.offer_type
            prog_code = data.get("offer_program") or c.offer_program
            progs = {p["code"]: p for p in offer_programs(self.session)}
            p = progs.get(f"{data.get('program_id') or c.program_id}:{prog_code}")
            if not p or p["offer_type"] != otype:
                raise ValidationFailed("choose an active offer program for this product type", code="OFFER_PROGRAM_INVALID")
            c.offer_type, c.offer_program = otype, prog_code
        if "agent_id" in data:
            a = self.studio.agent(data["agent_id"])
            if a.kind != c.kind:
                raise ValidationFailed("this agent belongs to a different module")
            if a.status == "ARCHIVED" or not a.published_version_id:
                raise ValidationFailed("choose an agent with a published version", code="AGENT_NOT_PUBLISHED")
            c.agent_id = a.agent_id
            c.agent_version_id = a.published_version_id
        for k in ("start_date", "end_date"):
            if k in data and data[k]:
                setattr(c, k, date.fromisoformat(data[k]))
        if "owner" in data:
            c.owner = data["owner"] or c.owner
        if "priority" in data:
            if data["priority"] not in ("NORMAL", "HIGH"):
                raise ValidationFailed("priority must be NORMAL or HIGH")
            c.priority = data["priority"]
        if "audience" in data:
            aud = data["audience"] or {}
            if aud.get("source", "CMS_SEGMENT") != "CMS_SEGMENT":
                raise ValidationFailed("only CMS segments are supported in V1 (CSV upload is not enabled)",
                                       code="SOURCE_NOT_ENABLED")
            if aud.get("logic", "AND") not in ("AND", "OR"):
                raise ValidationFailed("filter logic must be AND or OR")
            if c.kind == "OFFERS":
                from cms.services.offer_voice import OfferAudience
                OfferAudience.validate_filters((aud.get("filters") or []) + (aud.get("exclusions") or []), c.offer_type)
            else:
                self.audience.validate_filters((aud.get("filters") or []) + (aud.get("exclusions") or []))
            c.audience = {"source": "CMS_SEGMENT", "logic": aud.get("logic", "AND"),
                          "filters": aud.get("filters") or [], "exclusions": aud.get("exclusions") or []}
            c.last_preview = None
        if "strategy" in data:
            merged = default_strategy(c.kind)
            for k, v in (data["strategy"] or {}).items():
                if k in merged and isinstance(v, dict) and isinstance(merged[k], dict):
                    merged[k] = {**merged[k], **v}
                elif k in merged:
                    merged[k] = v
            c.strategy = merged
        if "notes" in data:
            c.notes = data["notes"] or None

    def create(self, data: dict, actor: str) -> dict:
        kind = data.get("kind") or "COLLECTIONS"
        need = ("name", "program_id", "agent_id", "start_date", "end_date") + (
            ("offer_type", "offer_program") if kind == "OFFERS" else ("objective",))
        for k in need:
            if not data.get(k):
                raise ValidationFailed(f"{k.replace('_', ' ')} is required", code="FIELD_REQUIRED")
        a = self.studio.agent(data["agent_id"])
        if not a.published_version_id:
            raise ValidationFailed("choose an agent with a published version", code="AGENT_NOT_PUBLISHED")
        if a.kind != kind:
            raise ValidationFailed("this agent belongs to a different module")
        c = CvCampaign(campaign_id=new("cv_campaign"), kind=kind, name=data["name"], program_id=data["program_id"],
                       objective="PRESENT_OFFER" if kind == "OFFERS" else data["objective"], agent_id=a.agent_id,
                       agent_version_id=a.published_version_id,
                       start_date=date.fromisoformat(data["start_date"]),
                       end_date=date.fromisoformat(data["end_date"]),
                       owner=data.get("owner") or actor, priority=data.get("priority") or "NORMAL",
                       audience={"source": "CMS_SEGMENT", "logic": "AND", "filters": [], "exclusions": []},
                       strategy=default_strategy(kind), status="DRAFT", created_by=actor)
        self.session.add(c)
        data = {k: v for k, v in data.items() if k != "kind"}
        self._apply(c, data)
        self.session.flush()
        return self.to_dict(c, full=True)

    def update(self, campaign_id: str, data: dict, actor: str) -> dict:
        c = self.campaign(campaign_id)
        if c.status not in ("DRAFT", "REJECTED", "APPROVED"):
            raise IllegalState("a campaign can only be edited before launch; pause or stop it first",
                               details={"status": c.status})
        self._apply(c, {k: v for k, v in data.items()})
        if c.status in ("APPROVED", "REJECTED"):
            # Material change after approval needs re-approval.
            c.status = "DRAFT"
            c.decided_by = c.decided_at = None
        self.session.flush()
        return self.to_dict(c, full=True)

    def evaluate(self, c: CvCampaign) -> dict:
        if c.kind == "OFFERS":
            from cms.services.offer_voice import OfferAudience
            return OfferAudience(self.session).evaluate(c)
        return self.audience.evaluate(c.program_id, c.audience, c.strategy)

    def preview(self, campaign_id: str) -> dict:
        c = self.campaign(campaign_id)
        res = self.evaluate(c)
        res.pop("rows")
        c.last_preview = res
        self.session.flush()
        return res

    # -- validation ------------------------------------------------------------
    def validate(self, c: CvCampaign) -> dict:
        blocked, warnings = [], []
        v = self.session.get(CvAgentVersion, c.agent_version_id)
        a = self.session.get(CvAgent, c.agent_id)
        s = c.strategy or default_strategy(c.kind)
        L = C.POLICY_LIMITS
        D = K(c.kind).DISPOSITIONS
        if not v or v.status != "PUBLISHED":
            if v and v.status == "SUPERSEDED":
                warnings.append(f"Agent version v{v.version_no} has been superseded; this campaign stays on it. "
                                "Re-select the agent to move to the latest published version.")
            else:
                blocked.append("No published agent version is selected")
        if c.kind == "OFFERS":
            from cms.services.offer_voice import validate_offer_campaign
            validate_offer_campaign(self.session, c, blocked, warnings)
        elif a and c.program_id not in (a.products or []):
            blocked.append("The selected agent is not configured for this loan product")
        today = clock.today()
        if c.end_date < c.start_date:
            blocked.append("Campaign end date is before the start date")
        if c.start_date < today and c.status in ("DRAFT", "REJECTED"):
            blocked.append("Campaign start date is in the past")
        preview = c.last_preview
        if not preview:
            blocked.append("Preview the audience before submitting")
        elif not preview.get("eligible"):
            blocked.append("No eligible customers in the audience")
        if not (c.audience or {}).get("filters"):
            blocked.append("Add at least one audience filter")
        days = s["calendar"]["days"] or []
        if not days:
            blocked.append("Select at least one calling day")
        bad_days = [d for d in days if d not in L["permitted_days"]]
        if bad_days:
            blocked.append(f"Calling on {', '.join(bad_days)} is not permitted by bank policy")
        lo, hi = L["calling_hours"]

        def window_ok(w, label):
            if not w or not w.get("start") or not w.get("end"):
                blocked.append(f"{label} calling window is incomplete")
                return
            if w["start"] >= w["end"]:
                blocked.append(f"{label} calling end time must be after the start time")
            if w["start"] < lo or w["end"] > hi:
                blocked.append(f"{label} calling window must be within {lo}–{hi} (central policy)")

        window_ok(s["window"], "Daily")
        if not s["window"].get("same_all_days") and "SAT" in days:
            window_ok(s["window"].get("saturday"), "Saturday")
        at = s["attempts"]
        mc, md = int(at.get("max_campaign") or 0), int(at.get("max_day") or 0)
        if not 1 <= mc <= L["max_attempts_campaign"]:
            blocked.append(f"Maximum attempts per customer must be 1–{L['max_attempts_campaign']}")
        if not 1 <= md <= min(mc or 1, L["max_attempts_day"]):
            blocked.append(f"Attempts per day must be 1–{min(mc or 1, L['max_attempts_day'])} "
                           "(not above the campaign maximum or the bank-wide daily cap)")
        if at.get("min_gap") == "CUSTOM" and not at.get("custom_gap_value"):
            blocked.append("Enter the custom minimum gap between attempts")
        gap = _minutes(at.get("min_gap"), at.get("custom_gap_value"), at.get("custom_gap_unit"))
        for code, row in (s.get("retry") or {}).items():
            d = D.get(code)
            if not d:
                continue
            if row.get("action") not in d["actions"]:
                blocked.append(f"Choose a valid next action for '{d['label']}'")
            if row.get("action") in ("RETRY", "RETRY_LATER"):
                if not row.get("delay"):
                    blocked.append(f"Choose a retry delay for '{d['label']}'")
                elif row["delay"] == "CUSTOM" and not row.get("custom_value"):
                    blocked.append(f"Enter the custom retry delay for '{d['label']}'")
                elif _minutes(row["delay"], row.get("custom_value"), row.get("custom_unit")) < gap:
                    warnings.append(f"'{d['label']}' retries sooner than the minimum gap; the minimum gap applies")
        missing = [d["label"] for k, d in D.items() if k not in (s.get("retry") or {})]
        if missing:
            blocked.append("Missing disposition handling: " + ", ".join(missing))
        cb = s["callbacks"]
        if cb.get("enabled"):
            if not all(cb.get(k) for k in ("scheduling", "horizon", "owner", "missed")):
                blocked.append("Complete the callback settings")
            elif HORIZON_DAYS.get(cb["horizon"], 99) > L["max_callback_horizon_days"]:
                blocked.append("Callback horizon is beyond the permitted maximum")
        cap = s["capacity"]
        for k, label, limit in (("max_calls_day", "Maximum calls per day", L["max_calls_per_day"]),
                                ("max_concurrent", "Maximum concurrent calls", L["max_concurrent_calls"])):
            val = int(cap.get(k) or 0)
            if not 1 <= val <= limit:
                blocked.append(f"{label} must be 1–{limit:,}")
        mu = int(cap.get("max_unique_day") or 0)
        if mu < 1:
            blocked.append("Maximum unique customers per day must be at least 1")
        if mu > int(cap.get("max_calls_day") or 0):
            warnings.append("Unique customers per day is higher than calls per day; calls per day will limit it")
        nums = s["numbers"]
        if nums.get("sequence") != "PRIMARY_ONLY" or int(nums.get("max_numbers") or 1) > 1:
            blocked.append("Only one approved number (the CMS registered mobile) is mapped; "
                           "alternate numbers are not available")
        if c.priority == "HIGH":
            warnings.append("High priority: this campaign's calls are dialled before normal campaigns")
        status = "BLOCKED" if blocked else ("WARNING" if warnings else "PASSED")
        return {"status": status, "blocked": blocked, "warnings": warnings}

    def review(self, campaign_id: str) -> dict:
        c = self.campaign(campaign_id)
        if c.status in ("DRAFT", "REJECTED", "APPROVED") or not c.last_preview:
            self.preview(campaign_id)
        summary = self.strategy_summary(c.strategy, c.kind)
        facts = []
        if c.kind == "OFFERS":
            from cms.services.offer_voice import disclosure_for, offer_summary
            summary += offer_summary(c)
            v = self.session.get(CvAgentVersion, c.agent_version_id)
            lang = ((v.config or {}).get("language") or {}).get("primary", "en-IN") if v else "en-IN"
            facts = [{"label": "Product type", "value": K("OFFERS").OFFER_TYPES.get(c.offer_type)},
                     {"label": "Offer program", "value": c.offer_program},
                     {"label": "Disclosure version", "value": disclosure_for(c.offer_type, lang) or "Missing"}]
        return {"campaign": self.to_dict(c, full=True), "validation": self.validate(c),
                "summary": summary, "facts": facts}

    @staticmethod
    def strategy_summary(s: dict, kind: str = "COLLECTIONS") -> list[dict]:
        D, NA = K(kind).DISPOSITIONS, K(kind).NEXT_ACTIONS
        w = s["window"]
        at = s["attempts"]
        gap = (f"{at.get('custom_gap_value')} {str(at.get('custom_gap_unit') or '').lower()}"
               if at.get("min_gap") == "CUSTOM" else (at.get("min_gap") or "").replace("H", " hours"))
        cb = s["callbacks"]
        cap = s["capacity"]
        pr = s["priority"]
        retry = "; ".join(
            f"{D[k]['label']}: {NA.get(r.get('action'), r.get('action'))}"
            + (f" after {r['delay'].replace('H', 'h')}" if r.get("action") in ("RETRY", "RETRY_LATER") and r.get("delay") and r["delay"] != "CUSTOM" else "")
            for k, r in s["retry"].items() if k in D)
        return [
            {"label": "Calling days and window",
             "value": f"{', '.join(s['calendar']['days'])} · {w['start']}–{w['end']} IST"
                      + (" · bank holidays excluded" if s["calendar"].get("exclude_holidays") else "")},
            {"label": "Attempts", "value": f"Max {at['max_campaign']} per customer, {at['max_day']} per day, "
                                           f"at least {gap} apart"},
            {"label": "Retry actions", "value": retry},
            {"label": "Callbacks", "value": "Off" if not cb.get("enabled") else
                f"On · within {cb['horizon'].replace('D', ' days').replace('SAME_DAY', 'same day')} · "
                f"owner: {'same agent' if cb['owner'] == 'SAME_AGENT' else 'human queue'}"},
            {"label": "Capacity", "value": f"{cap['max_calls_day']} calls/day · {cap['max_unique_day']} customers/day · "
                                           f"{cap['max_concurrent']} concurrent · "
                                           f"{'gradual ramp-up' if cap['mode'] == 'GRADUAL' else 'full capacity'}"},
            {"label": "Priority", "value": f"{SORT_LABELS.get(pr['sort'], pr['sort'])} {pr['order'].lower()}"
                                           + (f", then {C.TIE_BREAKERS[pr['tie']].lower()}" if pr.get("tie") in C.TIE_BREAKERS else "")},
            {"label": "Contact numbers", "value": "CMS registered mobile only"},
            {"label": "Mandatory stop conditions", "value": "; ".join(x[0] for x in C.MANDATORY_STOPS)},
        ]

    # -- approval and launch ---------------------------------------------------
    def submit(self, campaign_id: str, notes: str | None, actor: str) -> dict:
        c = self.campaign(campaign_id)
        if c.status not in ("DRAFT", "REJECTED"):
            raise IllegalState("only a draft campaign can be submitted", details={"status": c.status})
        self.preview(campaign_id)
        val = self.validate(c)
        if val["blocked"]:
            raise ValidationFailed("the campaign has blocking validation errors", code="CAMPAIGN_BLOCKED",
                                   details=val)
        if notes is not None:
            c.notes = notes or None
        c.status = "PENDING_APPROVAL"
        c.submitted_by, c.submitted_at = actor, _now()
        c.decided_by = c.decided_at = c.decision_note = None
        self.session.flush()
        return self.to_dict(c, full=True)

    def decide(self, campaign_id: str, decision: str, comments: str | None, actor: str) -> dict:
        c = self.campaign(campaign_id)
        if c.status != "PENDING_APPROVAL":
            raise IllegalState("this campaign is not waiting for approval", details={"status": c.status})
        if actor == c.submitted_by:
            raise Conflict("you submitted this campaign; another approver must decide",
                           code="MAKER_CHECKER_VIOLATION")
        decision = decision.upper()
        if decision not in ("APPROVE", "REJECT", "SEND_BACK"):
            raise ValidationFailed("decision must be APPROVE, REJECT or SEND_BACK")
        if decision != "APPROVE" and not (comments or "").strip():
            raise ValidationFailed("comments are required to reject or send back", code="COMMENTS_REQUIRED")
        c.status = {"APPROVE": "APPROVED", "REJECT": "REJECTED", "SEND_BACK": "DRAFT"}[decision]
        c.decided_by, c.decided_at, c.decision_note = actor, _now(), comments or None
        self.session.flush()
        return self.to_dict(c, full=True)

    def launch(self, campaign_id: str, mode: str, at: str | None, confirmed: bool, actor: str) -> dict:
        c = self.campaign(campaign_id)
        # Campaigns launch straight from the editor: the audience is refreshed and validation must
        # pass, with no separate review or approval step.
        direct = c.status in ("DRAFT", "REJECTED", "PENDING_APPROVAL", "APPROVED")
        if not direct and c.status != "APPROVED":
            raise IllegalState("only an approved campaign can be launched", details={"status": c.status})
        if direct:
            self.preview(campaign_id)
        if not confirmed:
            raise ValidationFailed("confirm that the audience, agent version and calling strategy were reviewed",
                                   code="CONFIRMATION_REQUIRED")
        val = self.validate(c)
        if val["blocked"]:
            raise ValidationFailed("the campaign no longer passes validation", code="CAMPAIGN_BLOCKED",
                                   details=val)
        mode = mode.upper()
        if mode == "SCHEDULED":
            if not at:
                raise ValidationFailed("choose the launch date and time", code="LAUNCH_TIME_REQUIRED")
            when = datetime.fromisoformat(at)
            when = when.replace(tzinfo=TZ) if when.tzinfo is None else when
            local = when.astimezone(TZ)
            if not (c.start_date <= local.date() <= c.end_date):
                raise ValidationFailed("the launch time must be within the campaign dates")
            if when.astimezone(timezone.utc) < _now() - timedelta(minutes=1):
                raise ValidationFailed("the launch time is in the past")
            c.scheduled_launch_at = when.astimezone(timezone.utc)
            c.status = "SCHEDULED"
        elif mode == "NOW":
            c.status = "RUNNING"
        else:
            raise ValidationFailed("launch mode must be NOW or SCHEDULED")
        c.launch_mode, c.launched_by, c.launched_at = mode, actor, _now()
        self._build_contacts(c)
        self.session.flush()
        return self.to_dict(c, full=True)

    def _build_contacts(self, c: CvCampaign) -> None:
        if self.session.scalar(select(func.count()).select_from(CvCampaignContact)
                               .where(CvCampaignContact.campaign_id == c.campaign_id)):
            return
        res = self.evaluate(c)
        for rank, r in enumerate(res["rows"], start=1):
            self.session.add(CvCampaignContact(
                contact_id=new("cv_contact"), campaign_id=c.campaign_id, account_id=r["account_id"],
                customer_id=r["customer_id"], priority_rank=rank, status="PENDING", snapshot=r,
                offer_id=r.get("offer_id")))
        res.pop("rows")
        c.last_preview = res

    def set_state(self, campaign_id: str, action: str, actor: str, confirmed: bool = False) -> dict:
        c = self.campaign(campaign_id)
        action = action.upper()
        if action == "PAUSE":
            if c.status not in ("RUNNING", "SCHEDULED"):
                raise IllegalState("only a running or scheduled campaign can be paused")
            c.status = "PAUSED"
        elif action == "RESUME":
            if c.status != "PAUSED":
                raise IllegalState("only a paused campaign can be resumed")
            if clock.today() > c.end_date:
                raise IllegalState("the campaign end date has passed; it cannot resume", code="CAMPAIGN_ENDED")
            val = self.validate(c)
            hard = [b for b in val["blocked"] if "Preview" not in b and "start date" not in b]
            if hard:
                raise ValidationFailed("policy or limits no longer permit this campaign", details={"blocked": hard})
            c.status = "RUNNING"
        elif action == "STOP":
            if c.status not in ("RUNNING", "PAUSED", "SCHEDULED"):
                raise IllegalState("only a launched campaign can be stopped")
            if not confirmed:
                raise ValidationFailed("confirm stopping the campaign", code="CONFIRMATION_REQUIRED")
            c.status = "STOPPED"
            for ct in self.session.scalars(select(CvCampaignContact).where(
                    CvCampaignContact.campaign_id == c.campaign_id,
                    CvCampaignContact.status.in_(["PENDING", "CALLBACK"]))):
                ct.status, ct.stop_reason = "STOPPED", "Campaign stopped"
        else:
            raise ValidationFailed("action must be PAUSE, RESUME or STOP")
        c.status_changed_by, c.status_changed_at = actor, _now()
        self.session.flush()
        return self.to_dict(c, full=True)

    # -- monitoring ------------------------------------------------------------
    def monitor(self, campaign_id: str) -> dict:
        c = self.campaign(campaign_id)
        contacts = list(self.session.scalars(select(CvCampaignContact).where(
            CvCampaignContact.campaign_id == campaign_id)))
        attempts = list(self.session.scalars(select(CvCallAttempt).where(
            CvCallAttempt.campaign_id == campaign_id).order_by(CvCallAttempt.started_at.desc())))
        by_disp: dict[str, int] = {}
        for at in attempts:
            by_disp[at.disposition] = by_disp.get(at.disposition, 0) + 1
        placed = [a for a in attempts if a.disposition != "TECHNICAL_FAILURE"]
        connected = [a for a in placed if a.connected]
        rpc = [a for a in placed if a.disposition in K(c.kind).RIGHT_PARTY_DISPOSITIONS]
        ptps = [ct for ct in contacts if ct.ptp_amount_paise]
        verified = self._verified_payments(c, contacts)
        by_status: dict[str, int] = {}
        for ct in contacts:
            by_status[ct.status] = by_status.get(ct.status, 0) + 1
        names = {ct.contact_id: ct.snapshot for ct in contacts}
        recent = [{
            "attempt_id": a.attempt_id, "contact_id": a.contact_id,
            "customer": (names.get(a.contact_id) or {}).get("name"),
            "account_ref": f"…{str((names.get(a.contact_id) or {}).get('account_number', ''))[-4:]}",
            "time": _iso(a.started_at), "disposition": a.disposition,
            "disposition_label": disp_label(c.kind, a.disposition),
            "duration_seconds": a.duration_seconds, "action_status": a.action_status,
            "next_action": K(c.kind).NEXT_ACTIONS.get(a.next_action, a.next_action),
            "offer_ref": f"…{(names.get(a.contact_id) or {}).get('offer_id', '')[-6:]}" if c.kind == "OFFERS" else None,
            "product": K("OFFERS").OFFER_TYPES.get(c.offer_type) if c.kind == "OFFERS" else None,
            "intent": a.disposition if a.disposition in ("ACCEPTED", "DECLINED", "DEFERRED") else None,
            "voice_session_id": a.voice_session_id, "engine": a.engine, "simulated": a.simulated,
            "number": a.number_masked, "attempt_no": a.attempt_no,
        } for a in attempts[:50]]
        return {
            "campaign": self.to_dict(c, full=True),
            "metrics": {
                "audience": len(contacts), "attempted": len(placed), "connected": len(connected),
                "right_party": len(rpc), "ptp_count": len(ptps),
                "ptp_amount_paise": sum(int(ct.ptp_amount_paise or 0) for ct in ptps),
                "payments_count": verified["count"], "payments_amount_paise": verified["amount_paise"],
                "active_calls": 0, "technical_failures": by_disp.get("TECHNICAL_FAILURE", 0),
            },
            "by_disposition": [{"code": k, "label": disp_label(c.kind, k), "count": n}
                               for k, n in sorted(by_disp.items(), key=lambda x: -x[1])],
            "contacts_by_status": by_status,
            "recent": recent,
            "next_due": self._next_due(c),
            "simulated": True,
        } | (self._offer_monitor(c, contacts, attempts) if c.kind == "OFFERS" else {})

    def _offer_monitor(self, c, contacts, attempts) -> dict:
        from cms.services.offer_voice import offer_monitor
        return offer_monitor(self.session, c, contacts, attempts)

    def _verified_payments(self, c: CvCampaign, contacts: list[CvCampaignContact]) -> dict:
        """Payments reconciled from the CMS: repayments received after the first call."""
        count = amount = 0
        for ct in contacts:
            if not ct.last_attempt_at:
                continue
            acc = self.session.get(Account, ct.account_id)
            first = self.session.scalar(select(func.min(CvCallAttempt.started_at)).where(
                CvCallAttempt.contact_id == ct.contact_id))
            if acc and acc.last_payment_date and first and acc.last_payment_date >= _utc(first).astimezone(TZ).date():
                count += 1
                amount += int(acc.last_payment_paise or 0)
        return {"count": count, "amount_paise": amount}

    def _next_due(self, c: CvCampaign) -> str | None:
        due = self.session.scalar(select(func.min(CvCampaignContact.next_attempt_at)).where(
            CvCampaignContact.campaign_id == c.campaign_id,
            CvCampaignContact.status.in_(["PENDING", "CALLBACK"])))
        return _iso(due)

    def overview(self, kind: str = "COLLECTIONS") -> dict:
        camps = list(self.session.scalars(select(CvCampaign).where(CvCampaign.kind == kind)))
        camp_ids = [c.campaign_id for c in camps] or ["-"]
        live = [c for c in camps if c.status in ("RUNNING", "PAUSED", "SCHEDULED")]
        attempts = list(self.session.scalars(select(CvCallAttempt).where(CvCallAttempt.campaign_id.in_(camp_ids))
                                             .order_by(CvCallAttempt.started_at.desc()).limit(25)))
        contacts = {ct.contact_id: ct for ct in self.session.scalars(select(CvCampaignContact).where(
            CvCampaignContact.contact_id.in_([a.contact_id for a in attempts])))} if attempts else {}
        camp_names = {c.campaign_id: c.name for c in camps}
        in_kind = CvCallAttempt.campaign_id.in_(camp_ids)
        all_attempts = self.session.scalar(select(func.count()).select_from(CvCallAttempt).where(
            in_kind, CvCallAttempt.disposition.notin_(["TECHNICAL_FAILURE", "OFFER_UNAVAILABLE"]))) or 0
        connected = self.session.scalar(select(func.count()).select_from(CvCallAttempt).where(
            in_kind, CvCallAttempt.connected.is_(True))) or 0
        ptp = self.session.execute(select(func.count(), func.coalesce(func.sum(CvCampaignContact.ptp_amount_paise), 0))
                                   .where(CvCampaignContact.ptp_amount_paise.is_not(None),
                                          CvCampaignContact.campaign_id.in_(camp_ids))).one()
        agent_ids = list(self.session.scalars(select(CvAgent.agent_id).where(CvAgent.kind == kind))) or ["-"]
        out = {
            "counts": {s: sum(1 for c in camps if c.status == s)
                       for s in ("DRAFT", "PENDING_APPROVAL", "APPROVED", "SCHEDULED", "RUNNING", "PAUSED",
                                 "COMPLETED", "STOPPED", "REJECTED")},
            "agents": {"total": len([a for a in agent_ids if a != "-"]),
                       "published": self.session.scalar(select(func.count()).select_from(CvAgent).where(
                           CvAgent.kind == kind, CvAgent.status == "PUBLISHED")) or 0,
                       "pending": self.session.scalar(select(func.count()).select_from(CvAgentVersion).where(
                           CvAgentVersion.agent_id.in_(agent_ids), CvAgentVersion.status == "PENDING_APPROVAL")) or 0},
            "totals": {"attempted": all_attempts, "connected": connected, "ptp_count": ptp[0],
                       "ptp_amount_paise": int(ptp[1] or 0)},
            "live": [self.to_dict(c) | {"next_due": self._next_due(c)} for c in live],
            "recent": [{
                "attempt_id": a.attempt_id,
                "campaign": camp_names.get(a.campaign_id), "campaign_id": a.campaign_id,
                "customer": (contacts.get(a.contact_id).snapshot or {}).get("name") if contacts.get(a.contact_id) else None,
                "time": _iso(a.started_at), "disposition": a.disposition,
                "disposition_label": disp_label(kind, a.disposition),
                "duration_seconds": a.duration_seconds, "action_status": a.action_status,
                "voice_session_id": a.voice_session_id,
            } for a in attempts],
            "simulated": True,
        }
        if kind == "OFFERS":
            from cms.models_collections import CvOfferIntent
            rows = self.session.execute(select(CvOfferIntent.intent, func.count()).where(
                CvOfferIntent.campaign_id.in_(camp_ids)).group_by(CvOfferIntent.intent)).all()
            out["intents"] = {k: 0 for k in ("ACCEPTED", "DECLINED", "DEFERRED")} | {k: n for k, n in rows}
        return out

    def attempt(self, attempt_id: str) -> dict:
        a = self.session.get(CvCallAttempt, attempt_id)
        if not a:
            raise NotFound("call attempt not found")
        try:
            turns = json.loads(a.summary) if a.summary else []
        except ValueError:
            turns = [{"speaker": "AGENT", "text": a.summary}]
        return {"attempt_id": a.attempt_id, "disposition": a.disposition, "transcript": turns,
                "voice_session_id": a.voice_session_id, "engine": a.engine, "simulated": a.simulated}


# ===========================================================================
# Simulated dialler
# ===========================================================================
TELEPHONY_ODDS = [("CONNECTED", 60), ("NO_ANSWER", 17), ("BUSY", 8), ("UNREACHABLE", 6),
                  ("REJECTED", 4), ("WRONG_NUMBER", 2), ("TECHNICAL_FAILURE", 3)]
PERSONA_ODDS = [("WILLING_TO_PAY", 34), ("UNABLE_TO_PAY", 16), ("REQUESTS_CALLBACK", 14),
                ("ALREADY_PAID", 8), ("DISPUTES_DUES", 7), ("REQUESTS_HUMAN", 7), ("WRONG_PARTY", 9),
                ("NO_RESPONSE", 5)]


def _draw(seed: str, odds: list[tuple[str, int]]) -> str:
    n = int(hashlib.sha256(seed.encode()).hexdigest()[:8], 16) % sum(w for _, w in odds)
    for k, w in odds:
        if n < w:
            return k
        n -= w
    return odds[-1][0]


def _close_session(session: Session, session_id: str | None) -> None:
    """End a finished call's conversation: duration, summary and the automatic session score."""
    if not session_id:
        return
    from cms.models import VoiceSession

    vs = session.get(VoiceSession, session_id)
    if vs is None or vs.session_status != "ACTIVE":
        return
    from agents.runtime import _close_voice_session_sync

    _close_voice_session_sync(session_id)
    session.expire_all()


class Dialler:
    """Runs one calling slot of a campaign on a simulated clock."""

    def __init__(self, session: Session):
        self.session = session
        self.campaigns = CampaignService(session)

    # -- the calling calendar ----------------------------------------------------
    @staticmethod
    def _window_for(s: dict, d: date) -> tuple[time, time] | None:
        code = C.WEEKDAYS[d.weekday()]
        if code not in s["calendar"]["days"] or code not in C.POLICY_LIMITS["permitted_days"]:
            return None
        if s["calendar"].get("exclude_holidays"):
            cal = C.HOLIDAY_CALENDARS.get(s["calendar"].get("holiday_calendar") or "IN_NATIONAL")
            if cal and d in cal[1]:
                return None
        w = s["window"]
        if code == "SAT" and not w.get("same_all_days") and w.get("saturday"):
            w = w["saturday"]
        lo, hi = C.POLICY_LIMITS["calling_hours"]
        start, end = max(w["start"], lo), min(w["end"], hi)
        return (_hm(start), _hm(end)) if start < end else None

    def next_permitted(self, c: CvCampaign, after: datetime) -> datetime | None:
        local = _utc(after).astimezone(TZ)
        d = max(local.date(), c.start_date)
        if d > local.date():
            local = datetime.combine(d, time(0, 0), TZ)
        while d <= c.end_date:
            w = self._window_for(c.strategy, d)
            if w:
                start = datetime.combine(d, w[0], TZ)
                end = datetime.combine(d, w[1], TZ)
                cand = max(start, local) if d == local.date() else start
                if cand < end:
                    return cand.astimezone(timezone.utc)
            d += timedelta(days=1)
        return None

    # -- one slot ------------------------------------------------------------------
    def run_slot(self, campaign_id: str, actor: str) -> dict:
        c = self.campaigns.campaign(campaign_id)
        if c.status == "SCHEDULED":
            if _utc(c.scheduled_launch_at) and _utc(c.scheduled_launch_at) > _now():
                raise IllegalState("the campaign is scheduled for later; it starts at its launch time",
                                   code="NOT_YET_LAUNCHED", details={"at": _iso(c.scheduled_launch_at)})
            c.status = "RUNNING"
        if c.status != "RUNNING":
            raise IllegalState("only a running campaign can dial", details={"status": c.status})
        s = c.strategy
        base = max(_now(), (_utc(c.last_slot_at) + timedelta(minutes=30)) if c.last_slot_at else _now())
        due_q = select(func.min(CvCampaignContact.next_attempt_at)).where(
            CvCampaignContact.campaign_id == campaign_id,
            CvCampaignContact.status.in_(["PENDING", "CALLBACK"]))
        open_count = self.session.scalar(select(func.count()).select_from(CvCampaignContact).where(
            CvCampaignContact.campaign_id == campaign_id, CvCampaignContact.status.in_(["PENDING", "CALLBACK"])))
        if not open_count:
            return self._complete(c, actor, "Every customer has reached a final outcome")
        earliest = self.session.scalar(due_q.where(CvCampaignContact.next_attempt_at.is_not(None)))
        has_now = self.session.scalar(select(func.count()).select_from(CvCampaignContact).where(
            CvCampaignContact.campaign_id == campaign_id, CvCampaignContact.status.in_(["PENDING", "CALLBACK"]),
            CvCampaignContact.next_attempt_at.is_(None)))
        target = base if has_now or not earliest else max(base, _utc(earliest))
        slot = self.next_permitted(c, target)
        if slot is None:
            return self._complete(c, actor, "The campaign end date has passed")
        slot_day = slot.astimezone(TZ).date()
        day_start = datetime.combine(slot_day, time(0, 0), TZ).astimezone(timezone.utc)
        day_end = day_start + timedelta(days=1)
        calls_today = self.session.scalar(select(func.count()).select_from(CvCallAttempt).where(
            CvCallAttempt.campaign_id == campaign_id, CvCallAttempt.started_at >= day_start,
            CvCallAttempt.started_at < day_end, CvCallAttempt.disposition != "TECHNICAL_FAILURE")) or 0
        uniques_today = set(self.session.scalars(select(CvCallAttempt.contact_id).where(
            CvCallAttempt.campaign_id == campaign_id, CvCallAttempt.started_at >= day_start,
            CvCallAttempt.started_at < day_end)))
        cap = s["capacity"]
        first_day = not self.session.scalar(select(func.count()).select_from(CvCallAttempt).where(
            CvCallAttempt.campaign_id == campaign_id, CvCallAttempt.started_at < day_start))
        concurrent = int(cap["max_concurrent"])
        if cap.get("mode") == "GRADUAL" and first_day:
            concurrent = max(1, math.ceil(concurrent / 2))
        room = min(concurrent, int(cap["max_calls_day"]) - calls_today)
        if room <= 0:
            c.last_slot_at = day_end
            self.session.commit()
            return {"slot_at": slot.isoformat(), "calls": [], "skipped": [],
                    "note": "Daily call limit reached; the next slot is tomorrow", "campaign": self.campaigns.to_dict(c)}
        due = list(self.session.scalars(select(CvCampaignContact).where(
            CvCampaignContact.campaign_id == campaign_id,
            CvCampaignContact.status.in_(["PENDING", "CALLBACK"]),
            (CvCampaignContact.next_attempt_at.is_(None)) | (CvCampaignContact.next_attempt_at <= slot))
            .order_by((CvCampaignContact.status == "CALLBACK").desc(), CvCampaignContact.priority_rank)))
        picked, skipped = [], []
        at = s["attempts"]
        for ct in due:
            if len(picked) >= room:
                break
            if ct.attempts_day != slot_day:
                ct.attempts_day, ct.attempts_on_day = slot_day, 0
            if ct.attempts_on_day >= int(at["max_day"]):
                ct.next_attempt_at = self.next_permitted(c, day_end)
                skipped.append({"contact_id": ct.contact_id, "reason": "Daily attempt limit reached"})
                continue
            if ct.contact_id not in uniques_today and len(uniques_today) >= int(cap["max_unique_day"]):
                skipped.append({"contact_id": ct.contact_id, "reason": "Unique customers per day limit reached"})
                continue
            stop = self._mandatory_stop(ct)
            if stop:
                ct.status, ct.stop_reason = stop
                skipped.append({"contact_id": ct.contact_id, "reason": stop[1]})
                continue
            uniques_today.add(ct.contact_id)
            picked.append(ct)
        c.last_slot_at = slot
        self.session.commit()

        calls = []
        for i, ct in enumerate(picked):
            started = slot + timedelta(seconds=40 * i)
            calls.append(self._dial(c, ct, started, actor))
        if not self.session.scalar(select(func.count()).select_from(CvCampaignContact).where(
                CvCampaignContact.campaign_id == campaign_id,
                CvCampaignContact.status.in_(["PENDING", "CALLBACK"]))):
            self._complete(c, actor, "Every customer has reached a final outcome")
        self.session.commit()
        return {"slot_at": slot.isoformat(), "calls": calls, "skipped": skipped,
                "campaign": self.campaigns.to_dict(c), "simulated": True}

    def _complete(self, c: CvCampaign, actor: str, why: str) -> dict:
        c.status = "COMPLETED"
        c.status_changed_by, c.status_changed_at = actor, _now()
        for ct in self.session.scalars(select(CvCampaignContact).where(
                CvCampaignContact.campaign_id == c.campaign_id,
                CvCampaignContact.status.in_(["PENDING", "CALLBACK"]))):
            ct.status, ct.stop_reason = "EXHAUSTED", why
        self.session.commit()
        return {"slot_at": None, "calls": [], "skipped": [], "note": f"Campaign completed: {why}",
                "campaign": self.campaigns.to_dict(c)}

    def _mandatory_stop(self, ct: CvCampaignContact) -> tuple[str, str] | None:
        acc = self.session.get(Account, ct.account_id)
        if not acc or acc.account_status in CLOSED_STATUSES:
            return ("STOPPED", "Account closed or ineligible")
        d = self.session.scalar(select(Delinquency).where(Delinquency.account_id == ct.account_id))
        if not d or int(d.overdue_amount_paise or 0) <= 0:
            return ("DONE", "Payment confirmed in CMS: no overdue")
        aud = AudienceService(self.session)
        restricted = aud._restricted([ct.account_id], [ct.customer_id])
        if restricted:
            return ("STOPPED", "Contact restricted by bank policy or a care signal")
        return None

    def _task_for(self, c: CvCampaign, ct: CvCampaignContact) -> str:
        if ct.task_id and self.session.get(OutboundCampaignTask, ct.task_id):
            return ct.task_id
        snap = ct.snapshot or {}
        acc = self.session.get(Account, ct.account_id)
        t = OutboundCampaignTask(
            task_id=new("campaign_task"), program_id=acc.program_id, account_id=ct.account_id,
            customer_id=ct.customer_id, campaign_type="CV_COLLECTIONS", policy_code=c.campaign_id,
            trigger_reason=f"Campaign '{c.name}' ({snap.get('dpd', 0)} DPD)"[:240],
            delinquency_bucket=snap.get("bucket"), dpd=int(snap.get("dpd") or 0),
            due_date=date.fromisoformat(snap["due_date"]) if snap.get("due_date") else None,
            amount_due_paise=int(snap.get("overdue_paise") or 0), status="QUEUED",
            scheduled_for=clock.today(), reference_type="CV_CONTACT", reference_id=ct.contact_id)
        self.session.add(t)
        ct.task_id = t.task_id
        self.session.commit()
        return t.task_id

    def _dial(self, c: CvCampaign, ct: CvCampaignContact, started: datetime, actor: str) -> dict:
        from agents.collections_sim import run_simulated_call

        s = c.strategy
        attempt_no = ct.attempts + 1
        outcome = _draw(f"{ct.contact_id}:{attempt_no}:tel", TELEPHONY_ODDS)
        snap = ct.snapshot or {}
        session_id, engine, transcript, traces, persona = None, None, [], [], None
        duration = 0
        if outcome == "CONNECTED":
            persona = _draw(f"{ct.contact_id}:{attempt_no}:persona", PERSONA_ODDS)
            task_id = self._task_for(c, ct)
            v = self.session.get(CvAgentVersion, c.agent_version_id)
            self.session.commit()
            res = run_simulated_call(account_id=ct.account_id, task_id=task_id, config=v.config,
                                     scenario=persona, snapshot=snap, as_of=started)
            session_id, engine, transcript, traces = res["session_id"], res["engine"], res["transcript"], res["actions"]
            duration = 45 + 25 * len(transcript)
            disposition = self._disposition_from(persona, traces)
        else:
            disposition = outcome
            duration = {"NO_ANSWER": 30, "BUSY": 5, "UNREACHABLE": 3, "REJECTED": 8, "WRONG_NUMBER": 20}.get(outcome, 0)
        return self._finish(c, ct.contact_id, disposition=disposition, connected=outcome == "CONNECTED",
                            started=started, duration=duration, traces=traces, session_id=session_id,
                            engine=engine, transcript=transcript, attempt_no=attempt_no, actor=actor,
                            persona=persona)

    def _finish(self, c: CvCampaign, contact_id: str, *, disposition: str, connected: bool, started: datetime,
                duration: int, traces: list[dict], session_id: str | None, engine: str | None,
                transcript: list[dict], attempt_no: int, actor: str, persona: str | None = None,
                presented: bool = False, payload: dict | None = None) -> dict:
        """Record one call: attempt counters, the campaign's outcome rule and the attempt row."""
        s = c.strategy
        ct = self.session.get(CvCampaignContact, contact_id)
        snap = ct.snapshot or {}
        counts = disposition != "TECHNICAL_FAILURE" and (
            s["attempts"].get("count_unanswered", True)
            or disposition not in ("NO_ANSWER", "BUSY", "UNREACHABLE", "REJECTED"))
        if counts:
            ct.attempts += 1
            if ct.attempts_day != started.astimezone(TZ).date():
                ct.attempts_day, ct.attempts_on_day = started.astimezone(TZ).date(), 0
            ct.attempts_on_day += 1
        ct.last_attempt_at = started
        ct.last_disposition = disposition
        if disposition in C.RIGHT_PARTY_DISPOSITIONS:
            ct.right_party_reached = True
        next_action, status_text = self._apply_outcome(c, ct, disposition, traces, started, actor)
        mobile = snap.get("mobile_masked")
        att = CvCallAttempt(
            attempt_id=new("cv_attempt"), campaign_id=c.campaign_id, contact_id=ct.contact_id,
            account_id=ct.account_id, attempt_no=ct.attempts if counts else attempt_no,
            number_masked=mobile, number_kind="PRIMARY", started_at=started, duration_seconds=duration,
            connected=connected, disposition=disposition, next_action=next_action,
            action_status=status_text[:120] if status_text else None, voice_session_id=session_id,
            engine=engine or "simulated_telephony", simulated=True,
            summary=(json.dumps(transcript) if transcript else None))
        self.session.add(att)
        self.session.commit()
        _close_session(self.session, session_id)
        return {"attempt_id": att.attempt_id, "contact_id": ct.contact_id, "customer": snap.get("name"),
                "disposition": disposition,
                "disposition_label": C.DISPOSITIONS.get(disposition, {}).get("label", disposition),
                "next_action": C.NEXT_ACTIONS.get(next_action, next_action), "action_status": status_text,
                "persona": C.TEST_SCENARIOS.get(persona) if persona else None,
                "voice_session_id": session_id, "engine": engine, "time": started.isoformat()}

    @staticmethod
    def _disposition_from(persona: str, traces: list[dict]) -> str:
        ok = {t["tool"] for t in traces if isinstance(t.get("result"), dict) and t["result"].get("ok", True)}
        if "record_promise_to_pay" in ok:
            return "PTP_RECORDED"
        if "log_complaint_or_dispute" in ok:
            return "DISPUTE_RAISED"
        if "schedule_callback" in ok:
            return "CALLBACK_REQUESTED"
        if "escalate_to_human_agent" in ok or "flag_customer_vulnerability" in ok:
            return "HUMAN_REQUESTED"
        return {"ALREADY_PAID": "CLAIMS_PAID", "WRONG_PARTY": "NOT_VERIFIED", "NO_RESPONSE": "NO_ANSWER",
                "DISPUTES_DUES": "DISPUTE_RAISED", "REQUESTS_HUMAN": "HUMAN_REQUESTED",
                "REQUESTS_CALLBACK": "CALLBACK_REQUESTED"}.get(persona, "UNABLE_OR_REFUSES")

    def _follow_up(self, ct: CvCampaignContact, kind: str, note: str, actor: str) -> str:
        from cms.services.collections import CollectionsService

        a = CollectionsService(self.session).note(ct.account_id, note=note[:400], actor=actor,
                                                  action_type=kind, reference_id=ct.contact_id)
        a.next_action_date = clock.today()
        return a.action_id

    def _apply_outcome(self, c: CvCampaign, ct: CvCampaignContact, disposition: str, traces: list[dict],
                       started: datetime, actor: str) -> tuple[str | None, str]:
        from cms.services.collections import CollectionsService

        s = c.strategy
        row = (s.get("retry") or {}).get(disposition) or {"action": C.DISPOSITIONS[disposition]["actions"][0]}
        action = row.get("action")
        at = s["attempts"]
        gap = _minutes(at.get("min_gap"), at.get("custom_gap_value"), at.get("custom_gap_unit"))
        who = f"cv.campaign:{c.campaign_id}"
        cb = s["callbacks"]
        was_callback = ct.status == "CALLBACK"
        status_text = ""

        if was_callback and disposition in ("NO_ANSWER", "BUSY", "UNREACHABLE", "REJECTED"):
            missed = cb.get("missed")
            snap = dict(ct.snapshot or {})
            if missed == "RETRY_ONCE" and not snap.get("callback_retried") and ct.attempts < int(at["max_campaign"]):
                snap["callback_retried"] = True
                ct.snapshot = snap
                ct.next_attempt_at = self.next_permitted(c, started + timedelta(minutes=30))
                return "RETRY", "Callback missed: retrying once in the next permitted slot"
            if missed == "HUMAN_FOLLOW_UP":
                self._follow_up(ct, "HUMAN_FOLLOW_UP", "Missed callback from voice campaign", who)
                ct.status = "DONE"
                return "HUMAN_FOLLOW_UP", "Callback missed: human follow-up created"
            ct.status, ct.stop_reason = "DONE", "Callback missed and closed"
            return "END", "Callback task closed"

        def retry(minutes: int, label: str) -> str:
            wait = max(minutes, gap)
            if ct.attempts >= int(at["max_campaign"]):
                ct.status, ct.stop_reason = "EXHAUSTED", "Maximum campaign attempts reached"
                return "Maximum attempts reached: no further calls"
            ct.status = "PENDING"
            ct.next_attempt_at = self.next_permitted(c, started + timedelta(minutes=wait))
            if ct.next_attempt_at is None:
                ct.status, ct.stop_reason = "EXHAUSTED", "No permitted calling slot left before the end date"
                return "No calling slot left before the campaign ends"
            return f"{label} at {ct.next_attempt_at.astimezone(TZ).strftime('%d %b %H:%M')}"

        tool = {t["tool"]: t.get("result") or {} for t in traces}
        if action in ("RETRY", "RETRY_LATER"):
            status_text = retry(_minutes(row.get("delay"), row.get("custom_value"), row.get("custom_unit")),
                                "Retry scheduled")
        elif action in ("STOP", "END", "MARK_FAILED"):
            ct.status, ct.stop_reason = "DONE", C.NEXT_ACTIONS[action]
            status_text = C.NEXT_ACTIONS[action]
        elif action == "PLATFORM_RETRY":
            ct.next_attempt_at = self.next_permitted(c, started + timedelta(minutes=30))
            status_text = "Technical failure: platform retry (does not count as an attempt)"
        elif action == "SUPPRESS_NUMBER":
            ct.status, ct.stop_reason = "SUPPRESSED", "Wrong or invalid number suppressed"
            status_text = "Number suppressed"
        elif action == "CONTACT_DATA_FOLLOW_UP":
            self._follow_up(ct, "CONTACT_DATA_FOLLOW_UP", "Wrong number reached by voice campaign; update contact data", who)
            ct.status, ct.stop_reason = "STOPPED", "Contact-data follow-up created"
            status_text = "Contact-data follow-up created"
        elif action in ("HUMAN_FOLLOW_UP", "TRANSFER"):
            self._follow_up(ct, "HUMAN_FOLLOW_UP", f"Voice campaign: {C.DISPOSITIONS[disposition]['label']}", who)
            ct.status = "DONE"
            status_text = "Human follow-up created" + (" (live transfer not supported in simulation)" if action == "TRANSFER" else "")
        elif action == "VERIFY_PAYMENT":
            d = self.session.scalar(select(Delinquency).where(Delinquency.account_id == ct.account_id))
            acc = self.session.get(Account, ct.account_id)
            recent = acc.last_payment_date and (clock.today() - acc.last_payment_date).days <= 7
            if not d or int(d.overdue_amount_paise or 0) <= 0:
                ct.status, ct.stop_reason = "DONE", "Payment confirmed in CMS"
                ct.last_disposition = "PAYMENT_CONFIRMED"
                status_text = "Payment verified in CMS: calls stopped"
            else:
                self._follow_up(ct, "PAYMENT_VERIFICATION", "Customer says already paid; CMS still shows overdue"
                                + (" (a payment was received in the last 7 days)" if recent else ""), who)
                ct.status, ct.stop_reason = "DONE", "Payment claim sent for verification"
                status_text = "CMS still shows overdue: verification follow-up created"
        elif action == "FOLLOW_UP":
            self._follow_up(ct, "FOLLOW_UP", f"Voice campaign: {C.DISPOSITIONS[disposition]['label']}", who)
            ct.status = "DONE"
            status_text = "Follow-up created"
        elif action == "STOP_CUSTOMER":
            ct.status, ct.stop_reason = "DONE", "Payment confirmed"
            status_text = "Calls stopped"
        elif action == "STOP_AND_TRACK_PTP":
            r = tool.get("record_promise_to_pay") or {}
            ptp_date = r.get("ptp_date")
            amount = int(r.get("ptp_amount_paise") or 0)
            ct.status, ct.stop_reason = "DONE", "PTP recorded"
            if ptp_date and amount:
                ct.ptp_date, ct.ptp_amount_paise = date.fromisoformat(ptp_date), amount
                try:
                    CollectionsService(self.session).promise_to_pay(
                        ct.account_id, ptp_date=ct.ptp_date, amount_paise=amount, actor=who,
                        note=f"Promise captured on voice campaign '{c.name}'", channel="CALL")
                    status_text = f"PTP ₹{amount / 100:,.2f} by {ptp_date} tracked in Collections"
                except Exception as exc:          # an open PTP already exists, or amount too high
                    status_text = f"PTP recorded on the call; not added to Collections ({getattr(exc, 'message', exc)})"
            else:
                status_text = "PTP recorded"
        elif action == "CASE_AND_STOP":
            r = tool.get("log_complaint_or_dispute") or {}
            sr = r.get("service_request_id")
            if not sr:
                self._follow_up(ct, "DISPUTE_FOLLOW_UP", "Customer disputed dues on a voice campaign call", who)
            ct.service_request_id = sr
            ct.status, ct.stop_reason = "STOPPED", "Dispute/complaint pending handling"
            status_text = f"Case {r.get('request_number') or sr or 'follow-up'} created; calls stopped"
        elif action == "SCHEDULE_CALLBACK":
            if not cb.get("enabled"):
                status_text = retry(1440, "Callbacks are off: retry scheduled")
            else:
                r = tool.get("schedule_callback") or {}
                when = None
                if cb.get("scheduling") == "CUSTOMER_SELECTED" and r.get("callback_at"):
                    try:
                        when = datetime.fromisoformat(r["callback_at"])
                        when = when.replace(tzinfo=TZ) if when.tzinfo is None else when
                    except ValueError:
                        when = None
                horizon = started + timedelta(days=HORIZON_DAYS.get(cb.get("horizon"), 3) or 0.5)
                if not when or when < started or when > horizon:
                    when = started + timedelta(hours=2)
                when = self.next_permitted(c, when)
                if cb.get("owner") == "HUMAN_QUEUE" or when is None:
                    self._follow_up(ct, "CALLBACK", "Customer asked for a callback on a voice campaign call", who)
                    ct.status = "DONE"
                    status_text = "Callback passed to the human follow-up queue"
                else:
                    ct.status, ct.callback_at, ct.next_attempt_at = "CALLBACK", when, when
                    status_text = f"Callback booked for {when.astimezone(TZ).strftime('%d %b %H:%M')}"
        else:
            status_text = C.NEXT_ACTIONS.get(action, action or "")
        if ct.status in ("PENDING", "CALLBACK") and ct.attempts >= int(at["max_campaign"]) and action != "PLATFORM_RETRY":
            ct.status, ct.stop_reason = "EXHAUSTED", "Maximum campaign attempts reached"
            status_text += " · maximum attempts reached"
        return action, status_text
