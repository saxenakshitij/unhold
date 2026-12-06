"""Outbound Product Offers voice agent: offer payload, audience, intent, dialler.

Builds on ``collections_voice`` (versioning, approval, calendar, attempts, capacity,
dialler loop). Rules specific to offers:

* Terms come only from the offer engine and the loan engine, revalidated at call
  start. A payload version (hash of the terms) is stored with every intent.
* Intent is recorded, never fulfilled: no limit change, EMI conversion or booking.
  Declined writes the decision to the offer engine; Accepted creates the configured
  next-step task; Deferred schedules a callback or follow-up.
* Mandatory exclusions: no valid offer, unavailable offer, ineligible account,
  marketing suppression, withdrawn consent, complaint/restriction, duplicates,
  presentation frequency and decline suppression.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cms.core import clock
from cms.core.errors import NotFound, ValidationFailed
from cms.core.ids import new
from cms.domain import collections_voice as C
from cms.domain import offer_voice as O
from cms.models import (
    Account, AccountLimits, Customer, CustomerAddress, CustomerConsent, LedgerEntry, Offer, Policy,
    Program,
)
from cms.models_collections import (
    CvAgent, CvAgentVersion, CvCallAttempt, CvCampaign, CvCampaignContact, CvContactPreference,
    CvFollowUp, CvOfferIntent,
)

OPEN = ("GENERATED", "QUEUED")
STATUS_LABEL = {"GENERATED": "AVAILABLE", "QUEUED": "AVAILABLE", "ACCEPTED": "ACCEPTED_PREVIOUSLY",
                "DECLINED": "DECLINED", "EXPIRED": "EXPIRED", "WITHDRAWN": "WITHDRAWN"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _rupees(p: int | None) -> str:
    return "not supplied" if p is None else f"INR {int(p) / 100:,.2f}"


# ===========================================================================
# Offer payload (bank offer engine + loan engine), revalidated at call start
# ===========================================================================
def offer_payload(session: Session, offer_id: str, *, as_of: date | None = None) -> dict[str, Any]:
    """Every term the agent may quote, from bank sources only, plus availability."""
    from cms.services.fees import FeeService
    from cms.services.loans import LoanService, build_schedule, _add_months

    o = session.get(Offer, offer_id)
    if not o:
        return {"offer_id": offer_id, "availability": "SOURCE_ERROR", "reason": "Offer not found in the offer engine"}
    today = as_of or clock.today()
    status = STATUS_LABEL.get(o.status, o.status)
    if o.status in OPEN and o.valid_until < today:
        status = "EXPIRED"
    acc = session.get(Account, o.account_id)
    if status == "AVAILABLE" and (not acc or acc.account_status != "ACTIVE"):
        status = "INELIGIBLE"
    accepted_intent = session.scalar(select(CvOfferIntent.intent_id).where(
        CvOfferIntent.offer_id == offer_id, CvOfferIntent.intent == "ACCEPTED"))
    if status == "AVAILABLE" and accepted_intent:
        status = "ACCEPTED_PREVIOUSLY"
    prog = session.get(Program, o.program_id)
    terms = dict(o.terms or {})
    p: dict[str, Any] = {
        "offer_id": o.offer_id, "offer_ref_masked": f"…{o.offer_id[-6:]}", "offer_type": o.offer_type,
        "offer_type_label": O.OFFER_TYPES.get(o.offer_type, o.offer_type), "offer_status": o.status,
        "availability": status, "valid_until": o.valid_until.isoformat(), "program_id": o.program_id,
        "product_name": prog.program_name if prog else None, "policy_code": o.policy_code,
        "policy_version": o.policy_version, "account_id": o.account_id,
        "terms_ref": f"{o.policy_code} v{o.policy_version} · bank terms and conditions",
    }
    loans = LoanService(session)
    if o.offer_type == "CREDIT_LIMIT_INCREASE":
        lim = session.scalar(select(AccountLimits).where(AccountLimits.account_id == o.account_id))
        current = int(lim.account_allocated_limit or 0) if lim else int(o.current_limit_paise or 0)
        p |= {"existing_limit_paise": current, "increase_paise": int(o.amount_paise),
              "offered_limit_paise": current + int(o.amount_paise), "fees": "No fee for the limit increase",
              "effective_date": "On completion of the bank's process"}
        p["summary"] = (f"Pre-approved credit limit increase of {_rupees(o.amount_paise)}, from "
                        f"{_rupees(current)} to {_rupees(current + int(o.amount_paise))}, valid until "
                        f"{o.valid_until:%d %b %Y}.")
    elif o.offer_type in ("EMI_CONVERSION", "PERSONAL_LOAN"):
        program_id = terms.get("target_program_id") if o.offer_type == "PERSONAL_LOAN" else o.program_id
        lp_prog = session.get(Program, program_id) if program_id else None
        tenures = [int(t) for t in (terms.get("tenure_options") or [o.tenure_months] if o.offer_type == "EMI_CONVERSION"
                                    else [o.tenure_months])] if (terms.get("tenure_options") or o.tenure_months) else []
        options, fee, rate_any = [], None, None
        try:
            pol = loans.loan_policy(program_id)
            rules = pol.rules or {}
            fee_code = rules.get("processing_fee_code")
            if fee_code:
                fs = FeeService(session)
                fpol = fs.fee_policy(program_id, fee_code)
                fee_amt = fs.compute(fpol, int(o.amount_paise))
                gst = fee_amt * int(fs.gst_rate_bp(fpol, lp_prog)) // 10000 if lp_prog else 0
                fee = {"amount_paise": fee_amt, "gst_paise": gst, "code": fee_code}
            else:
                fee = {"amount_paise": 0, "gst_paise": 0, "code": None, "confirmed_zero": True}
            for t in tenures:
                try:
                    rate_bp = loans.rate_for(pol, t, program_id)
                except Exception:
                    continue
                emi, rows = build_schedule(int(o.amount_paise), rate_bp, t, _add_months(today, 1),
                                           lp_prog.gst_bp if lp_prog else 1800, rules.get("day_count", "ACTUAL_365"),
                                           start_date=today)
                interest = sum(r["interest_paise"] for r in rows)
                gst_i = sum(r["gst_paise"] for r in rows)
                options.append({"tenure_months": t, "rate_pct_annual": round(rate_bp / 100, 2),
                                "emi_paise": int(emi), "total_interest_paise": int(interest),
                                "gst_on_interest_paise": int(gst_i),
                                "total_payable_paise": int(o.amount_paise) + int(interest) + int(gst_i),
                                "first_emi_date": rows[0]["due_date"].isoformat() if rows and hasattr(rows[0].get("due_date"), "isoformat") else None})
                rate_any = rate_any or round(rate_bp / 100, 2)
        except Exception as exc:                      # no loan policy / rate card
            p["calc_error"] = str(getattr(exc, "message", exc))[:160]
        p |= {"amount_paise": int(o.amount_paise), "tenure_options": options, "processing_fee": fee,
              "prepayment_terms": "Allowed under the bank's foreclosure policy"}
        if not options:
            p["availability"] = "SOURCE_ERROR" if status == "AVAILABLE" else status
            p["reason"] = p.get("calc_error") or "The loan engine returned no priced tenure"
        if o.offer_type == "EMI_CONVERSION":
            e = session.get(LedgerEntry, o.reference_id) if o.reference_id else None
            p |= {"txn_ref_masked": f"…{(o.reference_id or '')[-4:]}", "txn_date": terms.get("transaction_date"),
                  "merchant": terms.get("merchant"), "txn_amount_paise": int(e.transaction_amount_paise) if e else int(o.amount_paise),
                  "conversion_amount_paise": int(o.amount_paise)}
            first = options[0] if options else None
            p["summary"] = (f"Convert {_rupees(o.amount_paise)} spent at {terms.get('merchant') or 'a merchant'} into "
                            f"monthly EMIs over {', '.join(str(x['tenure_months']) for x in options) or '—'} months, "
                            f"valid until {o.valid_until:%d %b %Y}.")
        else:
            net = int(o.amount_paise) - (fee["amount_paise"] + fee["gst_paise"] if fee else 0)
            p |= {"net_disbursal_paise": net, "loan_program": terms.get("target_program_name"),
                  "final_approval": "Pre-approved, subject to the bank's final validation; nothing is sanctioned or disbursed on this call."}
            p["summary"] = (f"Pre-approved personal loan of {_rupees(o.amount_paise)} over "
                            f"{', '.join(str(x['tenure_months']) for x in options) or '—'} months, valid until "
                            f"{o.valid_until:%d %b %Y}, subject to final validation.")
    canon = {k: v for k, v in p.items() if k not in ("availability", "offer_status", "reason")}
    p["payload_version"] = hashlib.sha256(json.dumps(canon, sort_keys=True, default=str).encode()).hexdigest()[:12]
    return p


def disclosure_for(offer_type: str, language: str) -> str | None:
    return O.DISCLOSURES.get((offer_type, language))


# ===========================================================================
# Audience
# ===========================================================================
class OfferAudience:
    def __init__(self, session: Session):
        self.session = session

    def candidates(self, program_id: str, offer_type: str, policy_code: str | None = None) -> list[dict]:
        today = clock.today()
        q = select(Offer, Account, Customer).join(Account, Account.account_id == Offer.account_id).join(
            Customer, Customer.customer_id == Offer.customer_id).where(
            Offer.program_id == program_id, Offer.offer_type == offer_type)
        if policy_code:
            q = q.where(Offer.policy_code == policy_code)
        out = []
        for o, a, cu in self.session.execute(q.order_by(Offer.created_at.desc())):
            addr = self.session.scalar(select(CustomerAddress).where(CustomerAddress.customer_id == cu.customer_id))
            lim = self.session.scalar(select(AccountLimits).where(AccountLimits.account_id == a.account_id))
            current = int(lim.account_allocated_limit or 0) if lim else int(o.current_limit_paise or 0)
            terms = o.terms or {}
            from cms.services.collections_voice import mask_mobile, mask_name
            tenures = [str(t) for t in (terms.get("tenure_options") or ([o.tenure_months] if o.tenure_months else []))]
            open_ = o.status in OPEN and o.valid_until >= today
            out.append({
                "offer_id": o.offer_id, "account_id": a.account_id, "customer_id": cu.customer_id,
                "account_number": a.account_number, "name": cu.customer_full_name,
                "name_masked": mask_name(cu.customer_full_name), "mobile_masked": mask_mobile(cu.customer_mobile_number),
                "mobile": cu.customer_mobile_number,
                "account_status": a.account_status, "offer_status": STATUS_LABEL.get(o.status, o.status) if open_ or o.status not in OPEN else "EXPIRED",
                "raw_status": o.status, "offer_expiry": o.valid_until.isoformat(), "offer_type": o.offer_type,
                "language": "en-IN", "state": addr.customer_address_state if addr else None,
                "existing_limit": current, "offered_limit": current + int(o.amount_paise) if o.offer_type == "CREDIT_LIMIT_INCREASE" else None,
                "increase_amount": int(o.amount_paise) if o.offer_type == "CREDIT_LIMIT_INCREASE" else None,
                "txn_amount": int(o.amount_paise) if o.offer_type == "EMI_CONVERSION" else None,
                "txn_date": terms.get("transaction_date"), "tenures": tenures,
                "loan_amount": int(o.amount_paise) if o.offer_type == "PERSONAL_LOAN" else None,
                "amount_paise": int(o.amount_paise), "program_id": o.program_id,
            })
        return out

    KEYS = {"OFFER_EXPIRY": "offer_expiry", "LANGUAGE": "language", "ACCOUNT_STATUS": "account_status",
            "STATE": "state", "EXISTING_LIMIT": "existing_limit", "OFFERED_LIMIT": "offered_limit",
            "INCREASE_AMOUNT": "increase_amount", "TXN_AMOUNT": "txn_amount", "TXN_DATE": "txn_date",
            "TENURE": "tenures", "LOAN_AMOUNT": "loan_amount"}

    def _match(self, row: dict, f: dict) -> bool:
        spec = O.AUDIENCE_FIELDS[f["field"]]
        v, op, val = row.get(self.KEYS[f["field"]]), f["op"], f["value"]
        if spec["type"] == "multi":
            vals = val if isinstance(val, list) else [val]
            if isinstance(v, list):
                return bool(set(v) & set(vals))
            return v in vals
        if v is None:
            return False
        if spec["type"] == "amount":
            v = int(v)
            if op == "BETWEEN":
                return int(val[0]) <= v <= int(val[1])
            return {"GT": v > int(val), "LT": v < int(val), "EQ": v == int(val)}[op]
        if spec["type"] == "date":
            if op == "BETWEEN":
                return val[0] <= v <= val[1]
            return {"ON": v == val, "BEFORE": v < val, "AFTER": v > val}[op]
        return (v == val) if op == "IS" else (v != val)

    @staticmethod
    def validate_filters(filters: list[dict], offer_type: str | None) -> None:
        for f in filters:
            spec = O.AUDIENCE_FIELDS.get(f.get("field"))
            if not spec:
                raise ValidationFailed("unknown filter field", details={"field": f.get("field")})
            if spec.get("product") and offer_type and spec["product"] != offer_type:
                raise ValidationFailed(f"{spec['label']} applies only to {O.OFFER_TYPES[spec['product']]} campaigns")
            if f.get("op") not in spec["ops"]:
                raise ValidationFailed(f"operator not allowed for {spec['label']}", details={"allowed": spec["ops"]})
            if f.get("value") in (None, "", []):
                raise ValidationFailed(f"{spec['label']} filter needs a value")
            if f["op"] == "BETWEEN" and (not isinstance(f["value"], list) or len(f["value"]) != 2):
                raise ValidationFailed(f"{spec['label']} 'between' needs a from and a to value")

    def evaluate(self, c: CvCampaign) -> dict:
        from cms.services.collections_voice import AudienceService, CLOSED_STATUSES

        aud = c.audience or {}
        filters, exclusions = aud.get("filters") or [], aud.get("exclusions") or []
        self.validate_filters(filters + exclusions, c.offer_type)
        rows = self.candidates(c.program_id, c.offer_type, c.offer_program)
        if filters:
            rows = [r for r in rows if (any if aud.get("logic") == "OR" else all)(self._match(r, f) for f in filters)]
        matched = len(rows)
        user_excluded = 0
        if exclusions:
            keep = [r for r in rows if not any(self._match(r, f) for f in exclusions)]
            user_excluded = len(rows) - len(keep)
            rows = keep
        reasons = {k: 0 for k in O.MANDATORY_EXCLUSIONS}
        reasons["INVALID_NUMBER"] = 0
        cust_ids = [r["customer_id"] for r in rows]
        acc_ids = [r["account_id"] for r in rows]
        base = AudienceService(self.session)
        restricted = base._restricted(acc_ids, cust_ids) if acc_ids else set()
        disputes = base._open_disputes(acc_ids) if acc_ids else set()
        suppressed = set(self.session.scalars(select(CvContactPreference.customer_id).where(
            CvContactPreference.status == "ACTIVE", CvContactPreference.customer_id.in_(cust_ids)))) if cust_ids else set()
        withdrawn = set(self.session.scalars(select(CustomerConsent.customer_id).where(
            CustomerConsent.customer_id.in_(cust_ids),
            CustomerConsent.customer_consent_type.in_(["MARKETING_OPT_OUT", "DND", "CONSENT_WITHDRAWN"])))) if cust_ids else set()
        max_pres = int(((c.strategy or {}).get("frequency") or {}).get("max_presentations") or 1)
        supp_days = O.SUPPRESSION_OPTIONS.get(((c.strategy or {}).get("intent") or {}).get("decline_suppression") or "90D", ("", 90))[1]
        presented = dict(self.session.execute(select(CvCampaignContact.offer_id, func.sum(CvCampaignContact.presentations))
                                              .where(CvCampaignContact.offer_id.in_([r["offer_id"] for r in rows]))
                                              .group_by(CvCampaignContact.offer_id)).all()) if rows else {}
        since = _now() - timedelta(days=supp_days)
        declined = set(self.session.scalars(select(CvOfferIntent.customer_id).where(
            CvOfferIntent.intent == "DECLINED", CvOfferIntent.offer_type == c.offer_type,
            CvOfferIntent.recorded_at >= since))) if supp_days else set()
        accepted = set(self.session.scalars(select(CvOfferIntent.offer_id).where(CvOfferIntent.intent == "ACCEPTED")))
        eligible, seen = [], set()
        for r in rows:
            reason = None
            if r["raw_status"] not in OPEN:
                reason = "OFFER_UNAVAILABLE"
            elif r["offer_expiry"] < clock.today().isoformat():
                reason = "NO_VALID_OFFER"
            elif r["offer_id"] in accepted:
                reason = "OFFER_UNAVAILABLE"
            elif r["account_status"] in CLOSED_STATUSES or r["account_status"] != "ACTIVE":
                reason = "NOT_ELIGIBLE"
            elif r["customer_id"] in suppressed:
                reason = "MARKETING_SUPPRESSED"
            elif r["customer_id"] in withdrawn:
                reason = "NO_CONSENT"
            elif r["account_id"] in restricted or f"cust:{r['customer_id']}" in restricted or r["account_id"] in disputes:
                reason = "COMPLAINT_OR_RESTRICTION"
            elif not r["mobile_masked"]:
                reason = "INVALID_NUMBER"
            elif int(presented.get(r["offer_id"]) or 0) >= max_pres:
                reason = "FREQUENCY_CAP"
            elif r["customer_id"] in declined:
                reason = "DECLINE_SUPPRESSED"
            elif (r["customer_id"], r["offer_type"]) in seen:
                reason = "DUPLICATE"
            if reason:
                reasons[reason] += 1
                continue
            seen.add((r["customer_id"], r["offer_type"]))
            eligible.append(r)
        prio = (c.strategy or {}).get("priority") or {}
        desc = (prio.get("order") or "DESC") == "DESC"
        key = {"OFFER_EXPIRY": lambda r: r["offer_expiry"], "OFFER_AMOUNT": lambda r: r["amount_paise"]}.get(
            prio.get("sort") or "OFFER_AMOUNT", lambda r: r["amount_paise"])
        eligible.sort(key=key, reverse=desc)
        labels = {**O.MANDATORY_EXCLUSIONS, "INVALID_NUMBER": "Missing or invalid contact number"}
        sample = [{"name": r["name"], "account_ref": f"…{str(r['account_number'])[-4:]}",
                   "product": O.OFFER_TYPES[r["offer_type"]], "offer_status": r["offer_status"].replace("_", " ").title(),
                   "offer_expiry": r["offer_expiry"], "amount_paise": r["amount_paise"],
                   "language": r["language"], "mobile": r["mobile"],
                   "contact_status": "Valid · CMS registered mobile"} for r in eligible[:10]]
        return {
            "matched": matched, "eligible": len(eligible),
            "excluded": user_excluded + sum(reasons.values()), "excluded_by_filters": user_excluded,
            "offer_unavailable": reasons["NO_VALID_OFFER"] + reasons["OFFER_UNAVAILABLE"],
            "invalid_contact": reasons["INVALID_NUMBER"], "duplicates": reasons["DUPLICATE"],
            "exclusion_breakdown": [{"code": k, "label": labels[k], "count": n} for k, n in reasons.items()],
            "sample": sample, "rows": eligible, "as_of": _now().isoformat(),
            "sample_columns": [{"key": "name", "label": "Customer"}, {"key": "account_ref", "label": "Account"},
                               {"key": "product", "label": "Product"}, {"key": "offer_status", "label": "Offer status"},
                               {"key": "offer_expiry", "label": "Expiry", "type": "date"},
                               {"key": "amount_paise", "label": "Offer amount", "type": "money"},
                               {"key": "mobile", "label": "Contact"}],
        }


# ===========================================================================
# Intent recording (called by the agent's tool and the dialler)
# ===========================================================================
def task_offer_context(session: Session, task_id: str) -> dict[str, Any] | None:
    from cms.models import OutboundCampaignTask

    t = session.get(OutboundCampaignTask, task_id)
    if not t or t.campaign_type not in ("OF_OFFER", "OF_TEST"):
        return None
    if t.reference_type == "CV_CONTACT":
        ct = session.get(CvCampaignContact, t.reference_id)
        camp = session.get(CvCampaign, ct.campaign_id)
        v = session.get(CvAgentVersion, camp.agent_version_id)
        return {"task": t, "contact": ct, "campaign": camp, "version": v, "offer_id": ct.offer_id, "dry_run": False}
    v = session.get(CvAgentVersion, t.reference_id)
    # Test calls carry the test offer in policy_code (no campaign contact exists).
    return {"task": t, "contact": None, "campaign": None, "version": v, "offer_id": t.policy_code, "dry_run": True}


def record_intent(session: Session, task_id: str, *, intent: str, reason: str | None, note: str | None,
                  callback_at: datetime | None, confirmation_quote: str, voice_session_id: str | None) -> dict:
    intent = intent.upper()
    if intent not in O.INTENTS:
        raise ValidationFailed("intent must be ACCEPTED, DECLINED or DEFERRED")
    ctx = task_offer_context(session, task_id)
    if not ctx or not ctx["offer_id"]:
        raise NotFound("no offer is attached to this call")
    cfg = ctx["version"].config or {}
    ic = cfg.get("intent") or {}
    if intent == "DECLINED" and ic.get("capture_decline_reason", True) and reason and reason not in O.DECLINE_REASONS:
        reason = "OTHER"
    if intent == "DEFERRED" and reason and reason not in O.DEFERRAL_REASONS:
        reason = "OTHER"
    if not (confirmation_quote or "").strip():
        raise ValidationFailed("quote the customer's confirming words before recording intent",
                               code="CONFIRMATION_REQUIRED")
    payload = offer_payload(session, ctx["offer_id"])
    if payload["availability"] != "AVAILABLE":
        raise ValidationFailed(f"the offer is not available ({payload['availability']}); do not record intent",
                               code="OFFER_NOT_AVAILABLE")
    lang = (cfg.get("language") or {}).get("primary", "en-IN")
    row = CvOfferIntent(
        intent_id=new("cv_intent"), campaign_id=ctx["campaign"].campaign_id if ctx["campaign"] else None,
        contact_id=ctx["contact"].contact_id if ctx["contact"] else None,
        agent_id=ctx["version"].agent_id, agent_version_id=ctx["version"].version_id,
        account_id=ctx["task"].account_id, customer_id=ctx["task"].customer_id, offer_id=ctx["offer_id"],
        offer_type=payload["offer_type"], payload_version=payload["payload_version"],
        offer_valid_until=date.fromisoformat(payload["valid_until"]),
        disclosure_version=disclosure_for(payload["offer_type"], lang), intent=intent, reason=reason,
        reason_note=(note or None) and note[:240], callback_at=callback_at,
        confirmation_quote=confirmation_quote[:400], voice_session_id=voice_session_id, task_id=task_id,
        write_status="RECORDED", recorded_at=_now())
    if ctx["dry_run"]:
        return {"dry_run": True, "intent": intent, "reason": reason, "payload_version": row.payload_version,
                "offer_id": row.offer_id, "callback_at": callback_at.isoformat() if callback_at else None}
    session.add(row)
    session.flush()
    return {"intent_id": row.intent_id, "intent": intent, "reason": reason, "payload_version": row.payload_version,
            "offer_id": row.offer_id, "callback_at": callback_at.isoformat() if callback_at else None,
            "write_status": "RECORDED"}


def record_preference(session: Session, task_id: str, voice_session_id: str | None, actor: str) -> dict:
    from cms.models import OutboundCampaignTask

    t = session.get(OutboundCampaignTask, task_id)
    if not t:
        raise NotFound("no such call")
    ctx = task_offer_context(session, task_id)
    if ctx and ctx["dry_run"]:
        return {"dry_run": True, "preference": "NO_MARKETING_CALLS"}
    existing = session.scalar(select(CvContactPreference).where(
        CvContactPreference.customer_id == t.customer_id, CvContactPreference.status == "ACTIVE"))
    if existing:
        return {"preference_id": existing.preference_id, "preference": existing.preference, "already": True}
    p = CvContactPreference(preference_id=new("cv_preference"), customer_id=t.customer_id, account_id=t.account_id,
                            preference="NO_MARKETING_CALLS", voice_session_id=voice_session_id, raised_by=actor)
    session.add(p)
    session.flush()
    return {"preference_id": p.preference_id, "preference": p.preference}


def follow_up(session: Session, *, kind: str, destination: str, account_id: str, campaign_id: str | None,
              offer_id: str | None, intent_id: str | None, note: str, due_at: datetime | None, actor: str) -> CvFollowUp:
    f = CvFollowUp(follow_up_id=new("cv_follow_up"), kind=kind, destination=destination, campaign_id=campaign_id,
                   account_id=account_id, offer_id=offer_id, intent_id=intent_id, note=note[:400], due_at=due_at,
                   created_by=actor)
    session.add(f)
    session.flush()
    return f


# ===========================================================================
# Campaign rules specific to offers
# ===========================================================================
def offer_programs(session: Session) -> list[dict]:
    """Active offer programs (B2 catalogue): one per program and offer type."""
    out = []
    for pol, prog in session.execute(select(Policy, Program).join(Program, Program.program_id == Policy.program_id)
                                     .where(Policy.policy_category == "OFFER", Policy.policy_status == "ACTIVE")):
        rules = pol.rules or {}
        otype = rules.get("offer_type")
        today = clock.today()
        open_q = select(func.count()).select_from(Offer).where(
            Offer.program_id == prog.program_id, Offer.offer_type == otype, Offer.policy_code == pol.policy_code,
            Offer.status.in_(OPEN), Offer.valid_until >= today)
        open_n = session.scalar(open_q) or 0
        latest = session.scalar(select(func.max(Offer.valid_until)).where(
            Offer.program_id == prog.program_id, Offer.offer_type == otype, Offer.status.in_(OPEN)))
        if otype == "CREDIT_LIMIT_INCREASE":
            summary = (f"{rules.get('increase_pct')}% of the current limit, min ₹{int(rules.get('min_increase_paise') or 0) / 100:,.0f}"
                       + (f", max ₹{int(rules['max_increase_paise']) / 100:,.0f}" if rules.get("max_increase_paise") else ""))
        elif otype == "EMI_CONVERSION":
            ten = rules.get("tenure_months") or []
            summary = (f"Purchases ≥ ₹{int(rules.get('min_txn_amount_paise') or 0) / 100:,.0f} in the last "
                       f"{rules.get('max_txn_age_days')} days; tenures {', '.join(str(t) for t in (ten if isinstance(ten, list) else [ten]))} months")
        elif otype == "PERSONAL_LOAN":
            summary = (f"₹{int(rules.get('min_amount_paise') or 0) / 100:,.0f}–₹{int(rules.get('max_amount_paise') or 0) / 100:,.0f}"
                       f" over {rules.get('tenure_months')} months")
        else:
            summary = ""
        out.append({
            "code": f"{prog.program_id}:{pol.policy_code}", "program_id": prog.program_id, "program_name": prog.program_name,
            "offer_type": otype, "offer_type_label": O.OFFER_TYPES.get(otype, otype), "policy_code": pol.policy_code,
            "policy_version": pol.policy_version, "label": f"{prog.program_name} · {pol.policy_name or pol.policy_code} v{pol.policy_version}",
            "source": O.OFFER_SOURCES["OFFER_ENGINE"], "availability": "AVAILABLE" if open_n else "NO_OPEN_OFFERS",
            "open_offers": open_n, "validity_days": rules.get("validity_days"),
            "latest_expiry": latest.isoformat() if latest else None, "terms_preview": summary,
            "disclosures": {lang: O.DISCLOSURES.get((otype, lang)) for lang in ("en-IN", "hi-IN")},
        })
    return out


def validate_offer_campaign(session: Session, c: CvCampaign, blocked: list[str], warnings: list[str]) -> None:
    v = session.get(CvAgentVersion, c.agent_version_id)
    a = session.get(CvAgent, c.agent_id)
    if a and c.offer_type not in (a.products or []):
        blocked.append("The selected agent is not enabled for this product type")
    progs = {p["code"]: p for p in offer_programs(session)}
    prog = progs.get(f"{c.program_id}:{c.offer_program}")
    if not prog or prog["offer_type"] != c.offer_type:
        blocked.append("No valid offer source: the offer program is not active for this product type")
    if v:
        cfg = v.config or {}
        lang = (cfg.get("language") or {}).get("primary", "en-IN")
        if not disclosure_for(c.offer_type, lang):
            blocked.append(f"No approved disclosure for {O.OFFER_TYPES.get(c.offer_type)} in {C.LANGUAGES.get(lang, lang)}")
    ih = (c.strategy or {}).get("intent") or {}
    for k, label in (("accepted_action", "Accepted outcome action"), ("decline_suppression", "Decline suppression period"),
                     ("deferred_action", "Deferred outcome action"), ("deferred_owner", "Deferred callback owner"),
                     ("deferred_horizon", "Deferred callback horizon"), ("no_time", "No-callback-time handling"),
                     ("write_failure", "Intent write failure handling")):
        if not ih.get(k):
            blocked.append(f"Missing intent handling: {label}")
    if ih.get("accepted_action") in ("SALES_LEAD", "FOLLOW_UP") and not ih.get("accepted_destination"):
        blocked.append("Choose the destination for Accepted intents")
    if ih.get("accepted_action") == "SECURE_LINK" or ih.get("accepted_destination") == "DIGITAL_JOURNEY":
        blocked.append("Secure links and digital journeys are not integrated; choose a lead or follow-up task")
    if not (ih.get("accepted_message") or "").strip():
        blocked.append("Enter the Accepted confirmation message")
    elif any(w in ih["accepted_message"].lower() for w in ("approved", "sanctioned", "disbursed", "booked", "increased", "converted")):
        warnings.append("The Accepted message mentions approval, booking or disbursal; it must not imply fulfilment")
    fq = (c.strategy or {}).get("frequency") or {}
    if int(fq.get("max_presentations") or 0) < 1:
        blocked.append("Maximum offer presentations per customer must be at least 1")
    if prog and prog.get("latest_expiry"):
        if prog["latest_expiry"] < c.start_date.isoformat():
            blocked.append("Every open offer expires before the campaign starts")
        elif prog["latest_expiry"] < c.end_date.isoformat():
            warnings.append(f"Offers expire by {prog['latest_expiry']}, before the campaign end; expired offers are "
                            "never presented (revalidated at every call)")


def offer_summary(c: CvCampaign) -> list[dict]:
    ih = (c.strategy or {}).get("intent") or {}
    fq = (c.strategy or {}).get("frequency") or {}
    return [
        {"label": "Presentation frequency", "value": f"Max {fq.get('max_presentations', 1)} presentation(s) per customer · "
         f"after Deferred: {O.REPRESENT_AFTER_DEFERRED.get(fq.get('after_deferred'), '—').lower()} · "
         "revalidate before every call · stop after Accepted"},
        {"label": "Accepted", "value": f"{O.ACCEPTED_ACTIONS.get(ih.get('accepted_action'), '—')}"
         + (f" → {O.DESTINATIONS.get(ih.get('accepted_destination'), '')}" if ih.get("accepted_action") in ("SALES_LEAD", "FOLLOW_UP") else "")},
        {"label": "Declined", "value": f"Record reason; suppress {O.SUPPRESSION_OPTIONS.get(ih.get('decline_suppression'), ('—',))[0].lower()}"},
        {"label": "Deferred", "value": f"{O.DEFERRED_ACTIONS.get(ih.get('deferred_action'), '—')} · owner "
         f"{O.DEFERRED_OWNERS.get(ih.get('deferred_owner'), '—').lower()} · within "
         f"{str(ih.get('deferred_horizon') or '').replace('D', ' days').replace('SAME_DAY', 'same day')} · no time given: "
         f"{O.NO_TIME_OPTIONS.get(ih.get('no_time'), '—').lower()}"},
        {"label": "Intent write failure", "value": O.WRITE_FAILURE.get(ih.get("write_failure"), "—")},
    ]


def offer_monitor(session: Session, c: CvCampaign, contacts: list, attempts: list) -> dict:
    intents = list(session.scalars(select(CvOfferIntent).where(CvOfferIntent.campaign_id == c.campaign_id)))
    placed = [a for a in attempts if a.disposition not in ("TECHNICAL_FAILURE", "OFFER_UNAVAILABLE")]
    connected = [a for a in placed if a.connected]
    verified = [a for a in placed if a.disposition in O.RIGHT_PARTY_DISPOSITIONS]
    presented = [a for a in placed if a.disposition in O.PRESENTED_DISPOSITIONS]
    n = {k: sum(1 for i in intents if i.intent == k) for k in O.INTENTS}
    pct = lambda k: f"{(100 * n[k] / len(presented)):.0f}% of presented" if presented else "—"
    fus = list(session.scalars(select(CvFollowUp).where(CvFollowUp.campaign_id == c.campaign_id)))
    by_dest: dict[str, int] = {}
    for f in fus:
        by_dest[f.destination] = by_dest.get(f.destination, 0) + 1
    no_intent = [a for a in placed if a.disposition not in ("ACCEPTED", "DECLINED", "DEFERRED")]
    nd: dict[str, int] = {}
    for a in no_intent:
        nd[a.disposition] = nd.get(a.disposition, 0) + 1
    return {
        "kpis": [
            {"label": "Customers targeted", "value": len(contacts)},
            {"label": "Calls attempted", "value": len(placed), "note": f"{len(connected)} connected"},
            {"label": "Customers verified", "value": len(verified)},
            {"label": "Offers presented", "value": len(presented)},
            {"label": "Accepted intents", "value": n["ACCEPTED"], "note": pct("ACCEPTED")},
            {"label": "Declined intents", "value": n["DECLINED"], "note": pct("DECLINED")},
            {"label": "Deferred intents", "value": n["DEFERRED"], "note": pct("DEFERRED")},
            {"label": "No-intent / incomplete", "value": len(no_intent)},
            {"label": "Follow-up tasks created", "value": len(fus),
             "note": " · ".join(f"{O.DESTINATIONS.get(k, k.replace('_', ' ').title())}: {v}" for k, v in by_dest.items()) or "—"},
            {"label": "Secure links sent", "value": "—", "note": "Not integrated"},
            {"label": "Product fulfilments", "value": "—", "note": "Not integrated: intent is not fulfilment"},
        ],
        "breakdowns": [
            {"title": "Intent by product type", "rows": [{"label": f"{O.OFFER_TYPES.get(c.offer_type)} — {O.INTENTS[k]}", "count": n[k]} for k in O.INTENTS]},
            {"title": "No-intent calls by disposition", "rows": [{"label": O.DISPOSITIONS.get(k, {}).get("label", k), "count": v} for k, v in nd.items()]},
        ],
        "intents": [{"intent": i.intent, "reason": i.reason, "offer_ref": f"…{i.offer_id[-6:]}", "payload_version": i.payload_version,
                     "disclosure": i.disclosure_version, "at": i.recorded_at.isoformat(), "quote": i.confirmation_quote,
                     "callback_at": i.callback_at.isoformat() if i.callback_at else None, "next_step": i.next_step_status,
                     "write_status": i.write_status, "fulfilment": i.fulfilment_status} for i in intents[-25:]],
    }


# ===========================================================================
# Simulated dialler for offer campaigns
# ===========================================================================
from cms.services.collections_voice import (  # noqa: E402  (after module-level helpers)
    TZ, Dialler, HORIZON_DAYS, _close_session, _draw, _minutes, _utc, TELEPHONY_ODDS,
)

OFFER_PERSONAS = [("ACCEPTS", 30), ("DECLINES", 20), ("DEFERS", 18), ("ASKS_QUESTIONS", 10),
                  ("NOT_VERIFIED", 7), ("WRONG_PARTY", 4), ("NO_MARKETING", 4), ("REQUESTS_HUMAN", 4),
                  ("NO_RESPONSE", 3)]


class OfferDialler(Dialler):
    def _mandatory_stop(self, ct: CvCampaignContact) -> tuple[str, str] | None:
        from cms.services.collections_voice import AudienceService, CLOSED_STATUSES

        acc = self.session.get(Account, ct.account_id)
        if not acc or acc.account_status in CLOSED_STATUSES:
            return ("STOPPED", "Account closed or ineligible")
        if self.session.scalar(select(CvContactPreference.preference_id).where(
                CvContactPreference.customer_id == ct.customer_id, CvContactPreference.status == "ACTIVE")):
            return ("SUPPRESSED", "Marketing calls suppressed by customer preference")
        if AudienceService(self.session)._restricted([ct.account_id], [ct.customer_id]):
            return ("STOPPED", "Contact restricted by bank policy or a care signal")
        c = self.session.get(CvCampaign, ct.campaign_id)
        fq = (c.strategy or {}).get("frequency") or {}
        cap = int(fq.get("max_presentations") or 1)
        callback_ok = ct.status == "CALLBACK" and fq.get("after_deferred", "CALLBACK_ONLY") == "CALLBACK_ONLY"
        if ct.presentations >= cap and not callback_ok:
            return ("DONE", "Offer presentation frequency reached")
        return None

    def _task_for(self, c: CvCampaign, ct: CvCampaignContact) -> str:
        from cms.models import OutboundCampaignTask

        if ct.task_id and self.session.get(OutboundCampaignTask, ct.task_id):
            return ct.task_id
        o = self.session.get(Offer, ct.offer_id)
        t = OutboundCampaignTask(
            task_id=new("campaign_task"), program_id=c.program_id, account_id=ct.account_id,
            customer_id=ct.customer_id, campaign_type="OF_OFFER", policy_code=c.offer_program or "",
            trigger_reason=f"Offer campaign '{c.name}'"[:240], amount_due_paise=int(o.amount_paise) if o else 0,
            status="QUEUED", scheduled_for=clock.today(), reference_type="CV_CONTACT", reference_id=ct.contact_id)
        self.session.add(t)
        ct.task_id = t.task_id
        self.session.commit()
        return t.task_id

    def _dial(self, c: CvCampaign, ct: CvCampaignContact, started: datetime, actor: str) -> dict:
        from agents.offer_sim import run_offer_call

        s = c.strategy
        snap = ct.snapshot or {}
        payload = offer_payload(self.session, ct.offer_id, as_of=started.astimezone(TZ).date())
        attempt_no = ct.attempts + 1
        session_id = engine = None
        transcript, traces, persona = [], [], None
        presented = False
        if payload["availability"] != "AVAILABLE":
            disposition, connected, duration = "OFFER_UNAVAILABLE", False, 0
        else:
            outcome = _draw(f"{ct.contact_id}:{attempt_no}:tel", TELEPHONY_ODDS)
            connected = outcome == "CONNECTED"
            if connected:
                persona = _draw(f"{ct.contact_id}:{attempt_no}:persona", OFFER_PERSONAS)
                task_id = self._task_for(c, ct)
                self.session.commit()
                res = run_offer_call(account_id=ct.account_id, task_id=task_id, scenario=persona,
                                     snapshot=snap, as_of=started)
                session_id, engine, transcript, traces = res["session_id"], res["engine"], res["transcript"], res["actions"]
                presented = res["presented"]
                disposition = self._offer_disposition(persona, traces, presented)
                duration = 50 + 22 * len(transcript)
            else:
                disposition = outcome
                duration = {"NO_ANSWER": 30, "BUSY": 5, "UNREACHABLE": 3, "REJECTED": 8, "WRONG_NUMBER": 20}.get(outcome, 0)
        return self._finish(c, ct.contact_id, disposition=disposition, connected=connected, started=started,
                            duration=duration, traces=traces, session_id=session_id, engine=engine,
                            transcript=transcript, attempt_no=attempt_no, actor=actor, persona=persona,
                            presented=presented, payload=payload)

    def _finish(self, c: CvCampaign, contact_id: str, *, disposition: str, connected: bool, started: datetime,
                duration: int, traces: list[dict], session_id: str | None, engine: str | None,
                transcript: list[dict], attempt_no: int, actor: str, persona: str | None = None,
                presented: bool = False, payload: dict | None = None) -> dict:
        """Record one offer call: counters, presentations, the outcome rule and the attempt row."""
        s = c.strategy
        self.session.expire_all()
        ct = self.session.get(CvCampaignContact, contact_id)
        snap = ct.snapshot or {}
        if payload is None:
            payload = offer_payload(self.session, ct.offer_id, as_of=started.astimezone(TZ).date())
        counts = disposition not in ("TECHNICAL_FAILURE", "OFFER_UNAVAILABLE") and (
            s["attempts"].get("count_unanswered", True)
            or disposition not in ("NO_ANSWER", "BUSY", "UNREACHABLE", "REJECTED"))
        if counts:
            ct.attempts += 1
            day = started.astimezone(TZ).date()
            if ct.attempts_day != day:
                ct.attempts_day, ct.attempts_on_day = day, 0
            ct.attempts_on_day += 1
        if presented:
            ct.presentations += 1
        ct.last_attempt_at = started
        ct.last_disposition = disposition
        if disposition in O.RIGHT_PARTY_DISPOSITIONS:
            ct.right_party_reached = True
        next_action, status_text = self._apply_offer_outcome(c, ct, disposition, traces, started, actor, payload)
        att = CvCallAttempt(
            attempt_id=new("cv_attempt"), campaign_id=c.campaign_id, contact_id=ct.contact_id,
            account_id=ct.account_id, attempt_no=ct.attempts if counts else attempt_no,
            number_masked=snap.get("mobile_masked"), number_kind="PRIMARY", started_at=started,
            duration_seconds=duration, connected=connected, disposition=disposition, next_action=next_action,
            action_status=(status_text or "")[:120] or None, voice_session_id=session_id,
            engine=engine or ("offer_revalidation" if disposition == "OFFER_UNAVAILABLE" else "simulated_telephony"),
            simulated=True, summary=json.dumps(transcript) if transcript else None)
        self.session.add(att)
        self.session.commit()
        _close_session(self.session, session_id)
        return {"attempt_id": att.attempt_id, "contact_id": ct.contact_id, "customer": snap.get("name"),
                "disposition": disposition,
                "disposition_label": O.DISPOSITIONS.get(disposition, {}).get("label", disposition),
                "next_action": O.NEXT_ACTIONS.get(next_action, next_action), "action_status": status_text,
                "persona": O.TEST_SCENARIOS.get(persona) or (persona or "").replace("_", " ").title() or None,
                "voice_session_id": session_id, "engine": engine, "time": started.isoformat()}

    @staticmethod
    def _offer_disposition(persona: str, traces: list[dict], presented: bool) -> str:
        def ok(t):
            r = t.get("result")
            return isinstance(r, dict) and r.get("ok", True) is not False
        for t in traces:
            if t["tool"] == "record_offer_intent" and ok(t):
                return (t["result"].get("intent") or "").upper() or "PRESENTED_NO_INTENT"
        names = {t["tool"] for t in traces if ok(t)}
        if "record_marketing_preference" in names:
            return "NO_MARKETING"
        if "escalate_to_human_agent" in names or "flag_customer_vulnerability" in names:
            return "HUMAN_REQUESTED"
        if persona == "WRONG_PARTY":
            return "WRONG_NUMBER"
        if persona == "NOT_VERIFIED":
            return "NOT_VERIFIED"
        if persona == "NO_RESPONSE":
            return "NO_ANSWER"
        return "PRESENTED_NO_INTENT" if presented else "NOT_VERIFIED"

    def _apply_offer_outcome(self, c, ct, disposition, traces, started, actor, payload) -> tuple[str | None, str]:
        from cms.services.offers import OfferService

        s = c.strategy
        ih = s.get("intent") or {}
        row = (s.get("retry") or {}).get(disposition) or {"action": O.DISPOSITIONS[disposition]["actions"][0]}
        action = row.get("action")
        at = s["attempts"]
        gap = _minutes(at.get("min_gap"), at.get("custom_gap_value"), at.get("custom_gap_unit"))
        who = f"of.campaign:{c.campaign_id}"
        intent_row = self.session.scalar(select(CvOfferIntent).where(
            CvOfferIntent.contact_id == ct.contact_id).order_by(CvOfferIntent.recorded_at.desc()))
        failed_write = any(t["tool"] == "record_offer_intent" and isinstance(t.get("result"), dict)
                           and t["result"].get("ok") is False for t in traces)

        def fu(kind, dest, note, due=None):
            return follow_up(self.session, kind=kind, destination=dest, account_id=ct.account_id,
                             campaign_id=c.campaign_id, offer_id=ct.offer_id,
                             intent_id=intent_row.intent_id if intent_row else None, note=note, due_at=due, actor=who)

        def retry(minutes: int, label: str) -> str:
            if ct.attempts >= int(at["max_campaign"]):
                ct.status, ct.stop_reason = "EXHAUSTED", "Maximum campaign attempts reached"
                return "Maximum attempts reached: no further calls"
            ct.status = "PENDING"
            ct.next_attempt_at = self.next_permitted(c, started + timedelta(minutes=max(minutes, gap)))
            if ct.next_attempt_at is None:
                ct.status, ct.stop_reason = "EXHAUSTED", "No permitted calling slot left before the end date"
                return "No calling slot left before the campaign ends"
            return f"{label} at {ct.next_attempt_at.astimezone(TZ).strftime('%d %b %H:%M')}"

        if failed_write and disposition in ("PRESENTED_NO_INTENT",):
            wf = ih.get("write_failure", "FOLLOW_UP")
            if wf == "RETRY":
                return "RETRY_LATER", retry(1440, "Intent could not be written: retry scheduled")
            f = fu("OPS_EXCEPTION" if wf == "OPS_REVIEW" else "FOLLOW_UP",
                   "OPERATIONS" if wf == "OPS_REVIEW" else "SALES_QUEUE", "Intent could not be recorded on the call")
            ct.status = "DONE"
            return wf, f"Intent write failed: {O.WRITE_FAILURE[wf].lower()} ({f.follow_up_id[-6:]})"

        if action in ("RETRY", "RETRY_LATER"):
            return action, retry(_minutes(row.get("delay"), row.get("custom_value"), row.get("custom_unit")), "Retry scheduled")
        if action in ("STOP", "END", "MARK_FAILED", "STOP_CUSTOMER"):
            ct.status, ct.stop_reason = ("STOPPED" if action == "STOP_CUSTOMER" else "DONE"), O.NEXT_ACTIONS[action]
            if disposition == "OFFER_UNAVAILABLE":
                return action, f"Offer {payload['availability'].replace('_', ' ').lower()}: not presented"
            return action, O.NEXT_ACTIONS[action]
        if action == "PLATFORM_RETRY":
            ct.next_attempt_at = self.next_permitted(c, started + timedelta(minutes=30))
            return action, "Technical failure: platform retry (does not count as an attempt)"
        if action == "OPS_EXCEPTION":
            f = fu("OPS_EXCEPTION", "OPERATIONS", f"Offer {payload['availability']} at call time: {payload.get('reason') or ''}")
            ct.status, ct.stop_reason = "STOPPED", f"Offer {payload['availability'].lower()}"
            return action, f"Offer {payload['availability'].replace('_', ' ').lower()}: operations exception created"
        if action == "SUPPRESS_NUMBER":
            ct.status, ct.stop_reason = "SUPPRESSED", "Wrong person or number suppressed"
            return action, "Number suppressed; offer not disclosed"
        if action == "CONTACT_DATA_FOLLOW_UP":
            fu("FOLLOW_UP", "OPERATIONS", "Wrong person reached on an offer call; update contact data")
            ct.status = "STOPPED"
            return action, "Contact-data follow-up created"
        if action == "RECORD_PREFERENCE":
            t = self.session.get(__import__("cms.models", fromlist=["OutboundCampaignTask"]).OutboundCampaignTask, ct.task_id) if ct.task_id else None
            if t:
                record_preference(self.session, ct.task_id, None, who)
            ct.status, ct.stop_reason = "SUPPRESSED", "Customer asked for no further marketing calls"
            return action, "Preference recorded: marketing calls suppressed"
        if action == "HUMAN_SALES_FOLLOW_UP":
            fu("HUMAN_SALES", "SALES_QUEUE", "Customer asked to speak to a person about the offer")
            ct.status = "DONE"
            return action, "Human sales follow-up created"
        if action == "RECORD_AND_NEXT_STEP":
            ct.intent, ct.status, ct.stop_reason = "ACCEPTED", "DONE", "Accepted: stop presenting this offer"
            act = ih.get("accepted_action", "SALES_LEAD")
            if act in ("SALES_LEAD", "FOLLOW_UP"):
                dest = ih.get("accepted_destination") or "SALES_QUEUE"
                f = fu("SALES_LEAD" if act == "SALES_LEAD" else "FOLLOW_UP", dest,
                       f"Customer accepted {O.OFFER_TYPES.get(c.offer_type)} offer; complete the bank's next step")
                text_ = f"Accepted intent recorded; {O.ACCEPTED_ACTIONS[act].lower()} → {O.DESTINATIONS.get(dest, dest)}"
                if intent_row:
                    intent_row.next_step_action, intent_row.next_step_status, intent_row.follow_up_id = act, "CREATED", f.follow_up_id
            else:
                text_ = "Accepted intent recorded (intent only)"
                if intent_row:
                    intent_row.next_step_action, intent_row.next_step_status = act, "NOT_REQUIRED"
            return action, text_ + " · not fulfilled"
        if action == "RECORD_AND_SUPPRESS":
            ct.intent, ct.status, ct.stop_reason = "DECLINED", "DONE", "Declined"
            sup = O.SUPPRESSION_OPTIONS.get(ih.get("decline_suppression", "90D"), ("", 0))
            reason = intent_row.reason if intent_row else None
            try:
                OfferService(self.session).decline(ct.offer_id, actor=who, reason=O.DECLINE_REASONS.get(reason or "", reason or ""),
                                                   via="VOICE")
                engine_note = "written to the offer engine"
            except Exception as exc:
                engine_note = f"offer engine not updated ({getattr(exc, 'message', exc)})"
            if intent_row:
                intent_row.next_step_action, intent_row.next_step_status = "SUPPRESS", f"{sup[0]} · {engine_note}"
            return action, (f"Declined ({O.DECLINE_REASONS.get(reason or '', 'no reason')}); suppressed "
                            f"{sup[0].lower()}; {engine_note}")
        if action == "RECORD_AND_CALLBACK":
            ct.intent = "DEFERRED"
            fq = s.get("frequency") or {}
            when = _utc(intent_row.callback_at) if intent_row and intent_row.callback_at else None
            horizon = started + timedelta(days=HORIZON_DAYS.get(ih.get("deferred_horizon", "3D"), 3) or 0.5)
            if when and (when < started or when > horizon):
                when = None
            if ih.get("deferred_action") == "FOLLOW_UP" or ih.get("deferred_owner") == "HUMAN_SALES" \
                    or fq.get("after_deferred") == "NO_REPRESENT":
                f = fu("CALLBACK", "SALES_QUEUE", "Customer deferred the offer and asked for a follow-up", due=when)
                ct.status = "DONE"
                if intent_row:
                    intent_row.next_step_action, intent_row.next_step_status, intent_row.follow_up_id = "FOLLOW_UP", "CREATED", f.follow_up_id
                return action, "Deferred: follow-up task created for the sales queue"
            if when is None:
                if ih.get("no_time") == "HUMAN_FOLLOW_UP":
                    fu("CALLBACK", "SALES_QUEUE", "Customer deferred without a callback time")
                    ct.status = "DONE"
                    return action, "Deferred without a time: human follow-up created"
                when = started + timedelta(hours=24)
            when = self.next_permitted(c, when)
            if when is None:
                fu("CALLBACK", "SALES_QUEUE", "Deferred callback falls after the campaign end")
                ct.status = "DONE"
                return action, "Callback falls after the campaign: follow-up created"
            ct.status, ct.callback_at, ct.next_attempt_at = "CALLBACK", when, when
            if intent_row:
                intent_row.next_step_action, intent_row.next_step_status = "SCHEDULE_CALLBACK", f"Callback {when.astimezone(TZ):%d %b %H:%M}"
            return action, f"Deferred: callback booked for {when.astimezone(TZ).strftime('%d %b %H:%M')}"
        return action, O.NEXT_ACTIONS.get(action, action or "")


def dialler_for(session: Session, campaign_id: str) -> Dialler:
    c = session.get(CvCampaign, campaign_id)
    return OfferDialler(session) if c and c.kind == "OFFERS" else Dialler(session)
