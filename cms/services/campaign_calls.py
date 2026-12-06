"""Operator-placed campaign calls (the Voice Footprint screens of Collections Voice and Offer Calls).

An operator picks a contact from a launched campaign and starts a simulated outbound
call. The telephony is simulated; the conversation runs through the campaign's
published agent version with real tools, exactly like a call the dialler connects.
The operator plays the customer by typing (or by browser voice), or lets a scripted
customer answer. Ending the call records a ``cv_call_attempt`` and applies the
campaign's outcome rule through the same dialler code, so retries, callbacks, promises
and offer intents behave the same as on a dialled call.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cms.core.errors import IllegalState, NotFound, ValidationFailed
from cms.domain import collections_voice as C
from cms.domain import offer_voice as O
from cms.models import OutboundCampaignTask, VoiceSession, VoiceTurn
from cms.models_agent import AgentToolCall
from cms.models_collections import CvAgent, CvAgentVersion, CvCallAttempt, CvCampaign, CvCampaignContact
from cms.services.collections_voice import contact_person

#: Campaign states an operator may place a call in.
CALLABLE = ("RUNNING", "PAUSED", "SCHEDULED")
OPEN = ("PENDING", "CALLBACK")
#: Marks attempts placed from this screen (``cv_call_attempt.engine`` prefix).
ENGINE_PREFIX = "operator"
#: Call outcomes that count as a good result on the Sessions screen.
POSITIVE = {"PTP_RECORDED", "PAYMENT_CONFIRMED", "CLAIMS_PAID", "ACCEPTED", "DEFERRED", "CALLBACK_REQUESTED"}
#: Outcomes an operator may set by hand when ending a call that never reached a conversation.
MANUAL_DISPOSITIONS = ("NO_ANSWER", "BUSY", "UNREACHABLE", "REJECTED", "WRONG_NUMBER")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class CampaignCallService:
    def __init__(self, session: Session, kind: str):
        self.session = session
        self.kind = kind
        self.offers = kind == "OFFERS"
        self.mode = "OF_OFFERS" if self.offers else "CV_COLLECTIONS"
        self.D = O if self.offers else C

    # -- lookups ---------------------------------------------------------------
    def _dialler(self):
        from cms.services.collections_voice import Dialler
        from cms.services.offer_voice import OfferDialler

        return OfferDialler(self.session) if self.offers else Dialler(self.session)

    def _campaign(self, campaign_id: str) -> CvCampaign:
        c = self.session.get(CvCampaign, campaign_id)
        if not c or (c.kind or "COLLECTIONS") != self.kind:
            raise NotFound("campaign not found", details={"campaign_id": campaign_id})
        return c

    def _call(self, call_id: str) -> tuple[OutboundCampaignTask, CvCampaignContact, CvCampaign]:
        t = self.session.get(OutboundCampaignTask, call_id)
        if not t or t.reference_type != "CV_CONTACT":
            raise NotFound("call not found", details={"call_id": call_id})
        ct = self.session.get(CvCampaignContact, t.reference_id)
        c = self._campaign(ct.campaign_id) if ct else None
        if not ct or not c:
            raise NotFound("call not found", details={"call_id": call_id})
        return t, ct, c

    def _agent(self, c: CvCampaign) -> tuple[CvAgent | None, CvAgentVersion | None]:
        v = self.session.get(CvAgentVersion, c.agent_version_id) if c.agent_version_id else None
        return (self.session.get(CvAgent, v.agent_id) if v else None), v

    # -- the screen ------------------------------------------------------------
    def overview(self) -> dict[str, Any]:
        from agents.config import has_gemini_api_key

        camps = []
        for c in self.session.scalars(select(CvCampaign).where(
                CvCampaign.kind == self.kind, CvCampaign.status.in_(CALLABLE)).order_by(CvCampaign.created_at.desc())):
            a, v = self._agent(c)
            open_n = self.session.scalar(select(func.count()).select_from(CvCampaignContact).where(
                CvCampaignContact.campaign_id == c.campaign_id, CvCampaignContact.status.in_(OPEN))) or 0
            camps.append({"campaign_id": c.campaign_id, "name": c.name, "status": c.status,
                          "agent_name": a.name if a else None, "agent_version_no": v.version_no if v else None,
                          "offer_type": c.offer_type if self.offers else None,
                          "offer_type_label": O.OFFER_TYPES.get(c.offer_type, c.offer_type) if self.offers else None,
                          "open_contacts": open_n})
        rows = list(self.session.execute(
            select(CvCallAttempt, CvCampaign.name).join(CvCampaign, CvCampaign.campaign_id == CvCallAttempt.campaign_id)
            .where(CvCampaign.kind == self.kind, CvCallAttempt.engine.like(f"{ENGINE_PREFIX}%"))
            .order_by(CvCallAttempt.started_at.desc()).limit(10)))
        recent = []
        for att, name in rows:
            ct = self.session.get(CvCampaignContact, att.contact_id)
            recent.append({"attempt_id": att.attempt_id, "campaign": name, "time": _utc(att.started_at).isoformat(),
                           "customer": contact_person(self.session, ct)[0] if ct else None,
                           "disposition": att.disposition,
                           "disposition_label": self.D.DISPOSITIONS.get(att.disposition, {}).get("label", att.disposition),
                           "action_status": att.action_status, "duration_seconds": att.duration_seconds,
                           "voice_session_id": att.voice_session_id})
        total = self.session.scalar(select(func.count()).select_from(CvCallAttempt).join(
            CvCampaign, CvCampaign.campaign_id == CvCallAttempt.campaign_id).where(
            CvCampaign.kind == self.kind, CvCallAttempt.engine.like(f"{ENGINE_PREFIX}%"))) or 0
        return {"campaigns": camps, "recent": recent, "total_calls": total, "open_calls": self.open_calls(),
                "voice_available": has_gemini_api_key(),
                "manual_dispositions": [{"code": k, "label": self.D.DISPOSITIONS[k]["label"]}
                                        for k in MANUAL_DISPOSITIONS if k in self.D.DISPOSITIONS]}

    def sessions(self, *, campaign_id: str | None = None, source: str | None = None,
                 escalated: bool = False, limit: int = 100) -> dict[str, Any]:
        """Every campaign conversation of this module, newest first, with its call outcome.

        ``source``: DIALLER (the simulated dialler's scripted customer) or FOOTPRINT (an operator
        placed the call on Voice Footprint)."""
        q = (select(CvCallAttempt, CvCampaign, VoiceSession)
             .join(CvCampaign, CvCampaign.campaign_id == CvCallAttempt.campaign_id)
             .join(VoiceSession, VoiceSession.voice_session_id == CvCallAttempt.voice_session_id)
             .where(CvCampaign.kind == self.kind))
        if campaign_id:
            q = q.where(CvCallAttempt.campaign_id == campaign_id)
        if source == "FOOTPRINT":
            q = q.where(CvCallAttempt.engine.like(f"{ENGINE_PREFIX}%"))
        elif source == "DIALLER":
            q = q.where(~CvCallAttempt.engine.like(f"{ENGINE_PREFIX}%"))
        if escalated:
            q = q.where((VoiceSession.escalated.is_(True)) | (CvCallAttempt.disposition == "HUMAN_REQUESTED"))
        rows = list(self.session.execute(q.order_by(CvCallAttempt.started_at.desc()).limit(min(limit, 300))))
        positive = POSITIVE
        from agents.audio_recorder import recording_path

        agent_names = {a.agent_id: a.name for a in self.session.scalars(
            select(CvAgent).where(CvAgent.kind == self.kind))}
        sids = [vs.voice_session_id for _, _, vs in rows]
        tools = dict(self.session.execute(
            select(AgentToolCall.session_id, func.count()).where(AgentToolCall.session_id.in_(sids))
            .group_by(AgentToolCall.session_id)).all()) if sids else {}
        items = []
        for att, c, vs in rows:
            audio = recording_path(vs.voice_session_id).exists()
            ct = self.session.get(CvCampaignContact, att.contact_id)
            operator = (att.engine or "").startswith(ENGINE_PREFIX)
            person, mobile = contact_person(self.session, ct) if ct else (None, None)
            items.append({
                "session_id": vs.voice_session_id, "attempt_id": att.attempt_id,
                "campaign_id": c.campaign_id, "campaign": c.name,
                "customer": person, "mobile": mobile,
                "account_ref": f"…{str((ct.snapshot or {}).get('account_number') or '')[-4:]}" if ct else None,
                "attempt_no": att.attempt_no,
                "agent_id": c.agent_id, "agent_name": agent_names.get(c.agent_id),
                "tool_calls": tools.get(vs.voice_session_id, 0),
                "has_audio": audio,
                "audio_url": f"/api/cms/v1/unhold/sessions/{vs.voice_session_id}/audio" if audio else None,
                "source": ("Voice Footprint · voice" if vs.channel == "VOICE" else "Voice Footprint · typed")
                          if operator else "Dialler · scripted customer",
                "operator": operator,
                "started_at": _utc(att.started_at).isoformat(), "duration_seconds": att.duration_seconds,
                "disposition": att.disposition,
                "disposition_label": self.D.DISPOSITIONS.get(att.disposition, {}).get("label", att.disposition),
                "positive": att.disposition in positive,
                "next_action": self.D.NEXT_ACTIONS.get(att.next_action, att.next_action) if att.next_action else None,
                "action_status": att.action_status,
                "mood": vs.overall_mood or vs.sentiment, "care_flag": vs.care_flag,
                "agent_csat_score": vs.agent_csat_score, "confidence_pct": vs.confidence_pct,
                "escalated": bool(vs.escalated), "language": vs.language,
                "human_eval_rating": vs.human_eval_rating, "human_eval_verdict": vs.human_eval_verdict,
            })
        csat = [x["agent_csat_score"] for x in items if x["agent_csat_score"] is not None]
        camps = [{"campaign_id": c.campaign_id, "name": c.name} for c in self.session.scalars(
            select(CvCampaign).where(CvCampaign.kind == self.kind).order_by(CvCampaign.created_at.desc()))]
        return {"items": items, "count": len(items), "campaigns": camps, "trends": self.trends(),
                "kpis": {"sessions": len(items),
                         "positive": sum(1 for x in items if x["positive"]),
                         "escalated": sum(1 for x in items if x["escalated"] or x["disposition"] == "HUMAN_REQUESTED"),
                         "avg_csat": round(sum(csat) / len(csat), 1) if csat else None,
                         "awaiting_eval": sum(1 for x in items if not x["human_eval_rating"])}}

    def trends(self, days: int = 14) -> dict[str, Any]:
        """Daily campaign conversations of this module for the last ``days`` days (UTC dates), for
        the Sessions screen's KPI sparklines: sessions, positive outcomes, escalations, tool calls."""
        from datetime import timedelta

        rows = list(self.session.execute(
            select(CvCallAttempt.started_at, CvCallAttempt.disposition, VoiceSession.escalated,
                   VoiceSession.voice_session_id)
            .join(CvCampaign, CvCampaign.campaign_id == CvCallAttempt.campaign_id)
            .join(VoiceSession, VoiceSession.voice_session_id == CvCallAttempt.voice_session_id)
            .where(CvCampaign.kind == self.kind)))
        # The dialler stamps calls with the platform clock, which a simulation can move ahead of real time,
        # so the window ends on the newest call when that is later than today.
        today = max([datetime.now(timezone.utc).date()] + [_utc(r[0]).date() for r in rows])
        start = today - timedelta(days=days - 1)
        series = {start + timedelta(days=i): {"sessions": 0, "positive": 0, "escalated": 0, "tool_calls": 0}
                  for i in range(days)}
        sids = [r[3] for r in rows]
        tools = dict(self.session.execute(
            select(AgentToolCall.session_id, func.count()).where(AgentToolCall.session_id.in_(sids))
            .group_by(AgentToolCall.session_id)).all()) if sids else {}
        for started, disp, esc, sid in rows:
            day = series.get(_utc(started).date())
            if day is None:
                continue
            day["sessions"] += 1
            day["positive"] += disp in POSITIVE
            day["escalated"] += bool(esc) or disp == "HUMAN_REQUESTED"
            day["tool_calls"] += tools.get(sid, 0)
        out = [{"date": d.isoformat(), **v} for d, v in sorted(series.items())]
        total = sum(x["sessions"] for x in out)
        return {"days": days, "series": out,
                "positive_bp": round(sum(x["positive"] for x in out) * 10000 / total) if total else 0}

    def open_calls(self) -> list[dict[str, Any]]:
        """Calls started here that were never ended (the page was closed or reloaded mid-call)."""
        from cms.models import Operation

        op = f"{'OF' if self.offers else 'CV'}_OPERATOR_CALL_START"
        out = []
        for o in self.session.scalars(select(Operation).where(Operation.operation_type == op)
                                      .order_by(Operation.created_at.desc()).limit(25)):
            call_id = (o.result or {}).get("call_id")
            t = self.session.get(OutboundCampaignTask, call_id) if call_id else None
            sid = t.voice_session_id if t else None
            vs = self.session.get(VoiceSession, sid) if sid else None
            if not vs or vs.session_status != "ACTIVE" or self.session.scalar(
                    select(CvCallAttempt.attempt_id).where(CvCallAttempt.voice_session_id == sid)):
                continue
            if any(x["call_id"] == call_id for x in out):
                continue
            ct = self.session.get(CvCampaignContact, t.reference_id)
            c = self.session.get(CvCampaign, ct.campaign_id) if ct else None
            out.append({"call_id": call_id, "session_id": sid, "started_at": _utc(vs.started_at).isoformat(),
                        "customer": contact_person(self.session, ct)[0] if ct else None,
                        "campaign": c.name if c else None, "started_by": o.actor})
        return out

    def contacts(self, campaign_id: str) -> dict[str, Any]:
        c = self._campaign(campaign_id)
        d = self._dialler()
        out = []
        for ct in self.session.scalars(select(CvCampaignContact).where(
                CvCampaignContact.campaign_id == campaign_id, CvCampaignContact.status.in_(OPEN))
                .order_by((CvCampaignContact.status == "CALLBACK").desc(), CvCampaignContact.priority_rank).limit(50)):
            snap = ct.snapshot or {}
            stop = d._mandatory_stop(ct)
            name, mobile = contact_person(self.session, ct)
            row = {"contact_id": ct.contact_id, "customer": name, "mobile": mobile,
                   "account_ref": f"…{str(snap.get('account_number') or '')[-4:]}",
                   "status": ct.status, "attempts": ct.attempts,
                   "last_disposition": self.D.DISPOSITIONS.get(ct.last_disposition, {}).get("label")
                   if ct.last_disposition else None,
                   "next_attempt_at": _utc(ct.next_attempt_at).isoformat() if ct.next_attempt_at else None,
                   "blocked": stop[1] if stop else None}
            if self.offers:
                row.update({"offer_type_label": O.OFFER_TYPES.get(snap.get("offer_type"), snap.get("offer_type")),
                            "amount_paise": snap.get("amount_paise"), "offer_expiry": snap.get("offer_expiry")})
            else:
                row.update({"dpd": snap.get("dpd"), "bucket": snap.get("bucket"),
                            "overdue_paise": snap.get("overdue_paise")})
            out.append(row)
        self.session.rollback()          # _mandatory_stop only reads; never keep stray state
        return {"campaign_id": c.campaign_id, "items": out}

    # -- the call --------------------------------------------------------------
    def _turn(self, account_id: str, text: str, session_id: str | None, task_id: str) -> dict[str, Any]:
        from agents.collections_sim import FORCE_FALLBACK
        from agents.runtime import run_agent_turn

        token = FORCE_FALLBACK.set(False)
        try:
            try:
                return asyncio.run(run_agent_turn(account_id, text, session_id=session_id,
                                                  mode=self.mode, task_id=task_id))
            except Exception:                     # model quota or network: the keyword router takes over
                FORCE_FALLBACK.set(True)
                return asyncio.run(run_agent_turn(account_id, text, session_id=session_id,
                                                  mode=self.mode, task_id=task_id))
        finally:
            FORCE_FALLBACK.reset(token)

    def _scripts(self, snap: dict) -> list[dict[str, Any]]:
        if self.offers:
            from agents.offer_sim import customer_script
            names = {"ACCEPTS": "Accepts", "DECLINES": "Declines", "DEFERS": "Wants time",
                     "ASKS_QUESTIONS": "Asks questions", "NOT_VERIFIED": "Will not verify",
                     "NO_MARKETING": "Stop offer calls", "REQUESTS_HUMAN": "Wants a person"}
        else:
            from agents.collections_sim import customer_script
            names = {k: v for k, v in C.TEST_SCENARIOS.items() if k != "NO_RESPONSE"}
        return [{"code": k, "label": v, "lines": customer_script(k, snap)[1:]} for k, v in names.items()]

    def _payload(self, call_id: str, session_id: str | None) -> dict[str, Any]:
        t, ct, c = self._call(call_id)
        a, v = self._agent(c)
        snap = ct.snapshot or {}
        vs = self.session.get(VoiceSession, session_id) if session_id else None
        name, mobile = contact_person(self.session, ct)
        info = {"name": name, "name_masked": name, "mobile": mobile,
                "mobile_last4": (mobile or snap.get("mobile_masked") or "")[-4:],
                "account_ref": f"…{str(snap.get('account_number') or '')[-4:]}"}
        if self.offers:
            info.update({"offer_type_label": O.OFFER_TYPES.get(snap.get("offer_type"), snap.get("offer_type")),
                         "amount_paise": snap.get("amount_paise"), "offer_expiry": snap.get("offer_expiry")})
        else:
            info.update({"dpd": snap.get("dpd"), "bucket": snap.get("bucket"), "overdue_paise": snap.get("overdue_paise")})
        return {"call_id": call_id, "session_id": session_id, "account_id": ct.account_id,
                "campaign": {"campaign_id": c.campaign_id, "name": c.name, "status": c.status},
                "agent": {"name": a.name if a else None, "version_no": v.version_no if v else None},
                "contact": {"contact_id": ct.contact_id, "status": ct.status, "attempts": ct.attempts, **info},
                "mode": self.mode, "status": "ENDED" if vs and vs.session_status != "ACTIVE" else "ACTIVE",
                "transcript": self.transcript(session_id) if session_id else [], "scripts": self._scripts(snap),
                **self._app_part(call_id, session_id)}

    def _app_part(self, call_id: str, session_id: str | None) -> dict[str, Any]:
        """For a call rung to the consumer app: its ringing state and the tools the agent has called."""
        from cms.services.app_calls import AppCallService

        svc = AppCallService(self.session)
        app = svc.for_call(call_id)
        if app is None:
            return {}
        tools = [{"tool": r.tool_name, "status": r.status, "error_code": r.error_code, "result": r.result}
                 for r in self.session.scalars(select(AgentToolCall).where(AgentToolCall.session_id == session_id)
                                               .order_by(AgentToolCall.created_at))] if session_id else []
        out = {"ring_app": True, "app_call": svc.view(app), "live_tools": tools}
        if app.status not in ("RINGING", "ANSWERED"):
            out["status"] = "ENDED"
            sid = app.voice_session_id or session_id
            att = self.session.scalar(select(CvCallAttempt).where(CvCallAttempt.voice_session_id == sid)) if sid else None
            if att is not None:
                out["result"] = {"attempt_id": att.attempt_id, "disposition": att.disposition,
                                 "disposition_label": self.D.DISPOSITIONS.get(att.disposition, {}).get("label", att.disposition),
                                 "action_status": att.action_status,
                                 "next_action": self.D.NEXT_ACTIONS.get(att.next_action, att.next_action) if att.next_action else None}
        return out

    def transcript(self, session_id: str) -> list[dict[str, str]]:
        return [{"speaker": r.speaker, "text": r.text} for r in self.session.scalars(
            select(VoiceTurn).where(VoiceTurn.session_id == session_id).order_by(VoiceTurn.sequence_no))]

    def start(self, campaign_id: str, contact_id: str | None, actor: str, *, voice: bool = False,
              ring_app: bool = False) -> dict[str, Any]:
        """Dial a customer. A typed call opens with the agent's first line here; a voice call
        is opened by the agent over the live voice bridge, which creates the conversation.
        ``ring_app`` rings the customer's consumer app instead: the customer picks up there and
        talks to the agent; the operator follows the conversation (see ``AppCallService``)."""
        from cms.services.offer_voice import offer_payload

        c = self._campaign(campaign_id)
        if c.status not in CALLABLE:
            raise IllegalState("calls can only be placed in a running, paused or scheduled campaign",
                               details={"status": c.status})
        if not c.agent_version_id:
            raise IllegalState("the campaign has no published agent version")
        q = select(CvCampaignContact).where(CvCampaignContact.campaign_id == campaign_id)
        if contact_id:
            ct = self.session.scalar(q.where(CvCampaignContact.contact_id == contact_id))
            if not ct:
                raise NotFound("contact not found in this campaign", details={"contact_id": contact_id})
        d = self._dialler()
        if not contact_id:
            # The next customer the dialler would call who can be called now.
            queue = list(self.session.scalars(q.where(CvCampaignContact.status.in_(OPEN)).order_by(
                (CvCampaignContact.status == "CALLBACK").desc(), CvCampaignContact.priority_rank)))
            ct = next((x for x in queue if not d._mandatory_stop(x)), None)
            self.session.rollback()
            if not ct:
                raise IllegalState("no customer in this campaign can be called now"
                                   if queue else "every customer in this campaign has reached a final outcome",
                                   code="NO_CALLABLE_CONTACT")
            ct = self.session.get(CvCampaignContact, ct.contact_id)
        if ct.status not in OPEN:
            raise IllegalState("this customer has reached a final outcome and cannot be called",
                               details={"status": ct.status, "reason": ct.stop_reason})
        stop = d._mandatory_stop(ct)
        if stop:
            self.session.rollback()
            raise IllegalState(f"this customer cannot be called: {stop[1]}", code="CONTACT_BLOCKED",
                               details={"reason": stop[1]})
        if self.offers:
            p = offer_payload(self.session, ct.offer_id)
            if p["availability"] != "AVAILABLE":
                raise IllegalState("the offer is no longer available, so it cannot be presented",
                                   code="OFFER_UNAVAILABLE", details={"availability": p["availability"]})
        if ring_app:
            from cms.services.app_calls import AppCallService

            if AppCallService(self.session).incoming(ct.customer_id):
                raise IllegalState("this customer's app is already ringing or on a call", code="CUSTOMER_BUSY")
        task_id = d._task_for(c, ct)
        account_id = ct.account_id
        self.session.commit()
        if ring_app:
            from cms.services.app_calls import AppCallService

            t = self.session.get(OutboundCampaignTask, task_id)
            t.voice_session_id = None       # the bridge attaches the conversation when the customer picks up
            ct = self.session.get(CvCampaignContact, ct.contact_id)
            AppCallService(self.session).ring(kind=self.kind, call_id=task_id, campaign_id=c.campaign_id,
                                              contact_id=ct.contact_id, account_id=ct.account_id,
                                              customer_id=ct.customer_id, actor=actor)
            out = self._payload(task_id, None)
            out.update({"engine": "consumer_app", "tools": [], "voice": False, "ring_app": True})
            return out
        if voice:
            from agents.config import has_gemini_api_key

            if not has_gemini_api_key():
                raise IllegalState("voice calls need a Gemini key; place a typed call instead", code="VOICE_UNAVAILABLE")
            t = self.session.get(OutboundCampaignTask, task_id)
            t.voice_session_id = None       # the bridge attaches the new conversation
            self.session.commit()
            out = self._payload(task_id, None)
            out.update({"engine": "gemini_live", "tools": [], "voice": True})
            return out
        # The customer picks up; the agent opens the call.
        res = self._turn(account_id, "Hello?", None, task_id)
        self.session.expire_all()
        out = self._payload(task_id, res["session_id"])
        out.update({"engine": res.get("engine"), "tools": res.get("tool_traces") or []})
        return out

    def get(self, call_id: str) -> dict[str, Any]:
        from cms.services.app_calls import AppCallService

        t, _, _ = self._call(call_id)
        app = AppCallService(self.session).for_call(call_id)
        if app is not None:
            AppCallService(self.session).attach_session(app)
            self.session.expire_all()
            t = self.session.get(OutboundCampaignTask, call_id)
        return self._payload(call_id, t.voice_session_id)

    def turn(self, call_id: str, session_id: str, text: str) -> dict[str, Any]:
        t, ct, _ = self._call(call_id)
        self._check_session(t, session_id, active=True)
        text = (text or "").strip()
        if not text:
            raise ValidationFailed("say something to the agent", details={"field": "text"})
        account_id = ct.account_id
        self.session.close()
        res = self._turn(account_id, text[:1000], session_id, call_id)
        traces = res.get("tool_traces") or []
        closing = {"record_offer_intent", "record_marketing_preference", "escalate_to_human_agent"} if self.offers \
            else {"record_promise_to_pay", "log_complaint_or_dispute", "schedule_callback", "escalate_to_human_agent"}
        done = any(tr["tool"] in closing and isinstance(tr.get("result"), dict) and tr["result"].get("ok", True)
                   for tr in traces)
        return {"reply": res["reply"], "engine": res.get("engine"), "tools": traces,
                "confidence": res.get("confidence"), "suggest_end": done}

    def _check_session(self, t: OutboundCampaignTask, session_id: str, *, active: bool) -> VoiceSession:
        vs = self.session.get(VoiceSession, session_id)
        if not vs or vs.voice_session_id != t.voice_session_id:
            raise NotFound("this conversation does not belong to the call", details={"session_id": session_id})
        if active and vs.session_status != "ACTIVE":
            raise IllegalState("the call has ended", code="CALL_ENDED")
        return vs

    def end(self, call_id: str, session_id: str | None, actor: str, disposition: str | None = None) -> dict[str, Any]:
        from agents.runtime import _close_voice_session_sync
        from cms.services.app_calls import LIVE, AppCallService
        from cms.services.offer_voice import offer_payload

        t, ct, c = self._call(call_id)
        app = AppCallService(self.session).for_call(call_id)
        if app is not None and app.status in LIVE:
            # A call rung to the customer's app: cancel it while ringing, hang it up once picked up.
            return AppCallService(self.session).hang_up(app, actor)
        session_id = session_id or t.voice_session_id
        if not session_id:
            raise IllegalState("this call has not started a conversation yet", code="CALL_NOT_STARTED")
        self._check_session(t, session_id, active=False)
        done = self.session.scalar(select(CvCallAttempt).where(CvCallAttempt.voice_session_id == session_id))
        if done:                                   # ending twice returns the first result
            return {"attempt_id": done.attempt_id, "disposition": done.disposition,
                    "disposition_label": self.D.DISPOSITIONS.get(done.disposition, {}).get("label", done.disposition),
                    "action_status": done.action_status, "repeated": True}
        if disposition and disposition not in MANUAL_DISPOSITIONS:
            raise ValidationFailed("this outcome is set by the conversation, not by hand",
                                   details={"field": "disposition", "allowed": list(MANUAL_DISPOSITIONS)})
        vs = self.session.get(VoiceSession, session_id)
        started = _utc(vs.started_at) or _now()
        traces = [{"tool": r.tool_name, "result": r.result} for r in self.session.scalars(
            select(AgentToolCall).where(AgentToolCall.session_id == session_id).order_by(AgentToolCall.created_at))]
        transcript = self.transcript(session_id)
        engine = f"{ENGINE_PREFIX}:{self.mode.lower()}"
        contact_id, attempt_no = ct.contact_id, ct.attempts + 1
        self.session.commit()
        _close_voice_session_sync(session_id)
        self.session.expire_all()
        c = self.session.get(CvCampaign, c.campaign_id)
        d = self._dialler()
        duration = max(1, int((_now() - started).total_seconds()))
        presented = any(tr["tool"] == "get_offer_details" and isinstance(tr["result"], dict) and tr["result"].get("ok")
                        for tr in traces)
        if disposition:
            disp, connected = disposition, False
        elif self.offers:
            disp, connected = d._offer_disposition("LIVE", traces, presented), True
        else:
            disp, connected = d._disposition_from("LIVE", traces), True
        payload = None
        if self.offers:
            ct = self.session.get(CvCampaignContact, contact_id)
            payload = offer_payload(self.session, ct.offer_id)
        res = d._finish(c, contact_id, disposition=disp, connected=connected, started=started, duration=duration,
                        traces=traces, session_id=session_id, engine=engine, transcript=transcript,
                        attempt_no=attempt_no, actor=actor, presented=presented, payload=payload)
        att = self.session.get(CvCallAttempt, res["attempt_id"])
        att.engine = engine
        tk = self.session.get(OutboundCampaignTask, call_id)
        if tk and tk.status in ("QUEUED", "IN_PROGRESS"):
            tk.status = "COMPLETED"
        self.session.commit()
        return res
