"""Campaign calls rung through to the customer's consumer app.

Voice Footprint can place a Collections or Offers campaign call to the customer's phone app
instead of the operator's own microphone. The call rings in the consumer app; the customer
picks it up (the live voice bridge then runs the campaign's agent, as for any outbound call),
declines it, or lets it ring out. Every ending goes through ``CampaignCallService.end`` so the
campaign records the attempt and applies its outcome rule:

* picked up and hung up      -> the outcome the conversation produced
* declined                   -> REJECTED
* not picked up in time      -> NO_ANSWER
* cancelled by the operator  -> NO_ANSWER
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.core.errors import IllegalState, NotFound
from cms.core.ids import new
from cms.models import OutboundCampaignTask, VoiceSession
from cms.models_collections import CvAppCall

#: How long the consumer app rings before the call counts as not answered.
RING_SECONDS = 45
LIVE = ("RINGING", "ANSWERED")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    return _utc(dt).isoformat() if dt else None


class AppCallService:
    def __init__(self, session: Session):
        self.session = session

    # ---------------------------------------------------------------- reading
    def view(self, a: CvAppCall | None) -> dict[str, Any] | None:
        if a is None:
            return None
        left = max(0, RING_SECONDS - int((_now() - _utc(a.rang_at)).total_seconds())) if a.status == "RINGING" else 0
        return {"app_call_id": a.app_call_id, "status": a.status, "call_id": a.call_id, "kind": a.kind,
                "session_id": a.voice_session_id, "rang_at": _iso(a.rang_at), "answered_at": _iso(a.answered_at),
                "ended_at": _iso(a.ended_at), "ended_by": a.ended_by, "ring_seconds": RING_SECONDS,
                "ring_seconds_left": left}

    def for_call(self, call_id: str) -> CvAppCall | None:
        a = self.session.scalar(select(CvAppCall).where(CvAppCall.call_id == call_id)
                                .order_by(CvAppCall.rang_at.desc()))
        return self._expire(a)

    def get_for_customer(self, app_call_id: str, customer_id: str) -> CvAppCall:
        a = self.session.get(CvAppCall, app_call_id)
        if not a or a.customer_id != customer_id:
            raise NotFound("call not found")
        return self._expire(a)

    def incoming(self, customer_id: str) -> CvAppCall | None:
        """The call ringing (or already picked up) on this customer's app, if any."""
        rows = list(self.session.scalars(select(CvAppCall).where(
            CvAppCall.customer_id == customer_id, CvAppCall.status.in_(LIVE)).order_by(CvAppCall.rang_at.desc())))
        for a in rows:
            a = self._expire(a)
            if a.status in LIVE:
                return a
        return None

    # ---------------------------------------------------------------- ringing
    def ring(self, *, kind: str, call_id: str, campaign_id: str, contact_id: str, account_id: str,
             customer_id: str, actor: str) -> CvAppCall:
        busy = self.incoming(customer_id)
        if busy:
            raise IllegalState("this customer's app is already ringing or on a call",
                               code="CUSTOMER_BUSY", details={"app_call_id": busy.app_call_id})
        a = CvAppCall(app_call_id=new("cv_app_call"), kind=kind, call_id=call_id, campaign_id=campaign_id,
                      contact_id=contact_id, account_id=account_id, customer_id=customer_id,
                      status="RINGING", placed_by=actor, rang_at=_now())
        self.session.add(a)
        self.session.commit()
        return a

    def answer(self, a: CvAppCall) -> CvAppCall:
        if a.status == "ANSWERED":
            return a
        if a.status != "RINGING":
            raise IllegalState("this call is no longer ringing", code="CALL_ENDED", details={"status": a.status})
        a.status, a.answered_at = "ANSWERED", _now()
        self.session.commit()
        return a

    def attach_session(self, a: CvAppCall) -> None:
        """Record the conversation the live bridge opened for a picked-up call."""
        t = self.session.get(OutboundCampaignTask, a.call_id)
        if t and t.voice_session_id and a.voice_session_id != t.voice_session_id:
            a.voice_session_id = t.voice_session_id
            self.session.commit()

    # ---------------------------------------------------------------- ending
    def decline(self, a: CvAppCall, actor: str) -> dict[str, Any]:
        if a.status != "RINGING":
            raise IllegalState("this call is no longer ringing", code="CALL_ENDED", details={"status": a.status})
        return self._finish(a, "DECLINED", actor, "REJECTED")

    def hang_up(self, a: CvAppCall, actor: str) -> dict[str, Any]:
        """The customer or the operator ends a call. Before pick-up this is a cancelled call."""
        if a.status == "RINGING":
            return self._finish(a, "CANCELLED", actor, "NO_ANSWER")
        if a.status != "ANSWERED":
            return {"status": a.status, "repeated": True}
        return self._finish(a, "ENDED", actor, None)

    def _expire(self, a: CvAppCall | None) -> CvAppCall | None:
        if a is not None and a.status == "RINGING" and _now() - _utc(a.rang_at) > timedelta(seconds=RING_SECONDS):
            self._finish(a, "MISSED", "system:ring-timeout", "NO_ANSWER")
            a = self.session.get(CvAppCall, a.app_call_id)
        return a

    def _finish(self, a: CvAppCall, status: str, actor: str, disposition: str | None) -> dict[str, Any]:
        from cms.services.campaign_calls import CampaignCallService

        app_call_id, call_id, kind = a.app_call_id, a.call_id, a.kind
        # Claim the call first, so two enders (customer and operator) cannot both close it.
        a.status, a.ended_at, a.ended_by = status, _now(), actor
        self.session.commit()
        session_id = self._session_for(a)
        self.session.expire_all()
        out = CampaignCallService(self.session, kind).end(call_id, session_id, actor, disposition)
        a = self.session.get(CvAppCall, app_call_id)
        a.voice_session_id = session_id
        self.session.commit()
        return {**out, "status": a.status}

    def _session_for(self, a: CvAppCall) -> str:
        """The call's conversation. A call nobody picked up still gets one, so the attempt
        is recorded the same way as every other campaign call."""
        from agents.runtime import _ensure_voice_session

        t = self.session.get(OutboundCampaignTask, a.call_id)
        sid = t.voice_session_id if t else None
        if sid and self.session.get(VoiceSession, sid):
            return sid
        mode = "OF_OFFERS" if a.kind == "OFFERS" else "CV_COLLECTIONS"
        self.session.commit()
        sid, _ = _ensure_voice_session(a.account_id, session_id=None, mode=mode, channel="VOICE", task_id=a.call_id)
        return sid
