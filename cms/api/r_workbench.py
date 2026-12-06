"""Operator workbench: home, collections, audit trail, statement e-mail log,
rewards, the client-wide disputes register, policy versions and program metrics.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.api import serializers as s
from cms.api.deps import actor, db, idempotency_key, run_operation
from cms.core.errors import NotFound
from cms.models import (Account, Customer, Dispute, LedgerEntry, Operation, Policy,
                        Program, ServiceRequest)
from cms.services.audit import AuditService
from cms.services.collections import CollectionsService
from cms.services.communications import CommunicationService, smtp_status
from cms.services.insights import InsightService
from cms.services.rewards import RewardService
from cms.services.lookups import owners

router = APIRouter(tags=["Workbench"])


# ---- home -------------------------------------------------------------------
@router.get("/home", summary="The operator's home: what needs doing now")
def home(session: Session = Depends(db), actor_name: str = Depends(actor)):
    return InsightService(session).home(actor_name)


# ---- collections --------------------------------------------------------------
class ContactIn(BaseModel):
    channel: str = "CALL"
    outcome: str
    note: str | None = Field(default=None, max_length=2000)
    next_action_date: date | None = None


class PtpIn(BaseModel):
    ptp_date: date
    amount_paise: int = Field(gt=0)
    note: str | None = Field(default=None, max_length=2000)
    channel: str | None = None


class AssignIn(BaseModel):
    assigned_to: str | None = None
    queue: str | None = None
    note: str | None = None


class NoteIn(BaseModel):
    note: str = Field(min_length=1, max_length=2000)


class OtsIn(BaseModel):
    settlement_amount_paise: int = Field(gt=0)
    payment_due_date: date
    reason: str = Field(min_length=1, max_length=400)


class WriteOffIn(BaseModel):
    reason: str = Field(min_length=3, max_length=400)


@router.get("/collections/queue", summary="Delinquent accounts with ownership, PTPs and last touch")
def collections_queue(scope: str = "all", bucket: str | None = None, ptp: str | None = None,
                      session: Session = Depends(db), actor_name: str = Depends(actor)):
    return CollectionsService(session).queue(actor=actor_name, scope=scope,
                                             bucket=bucket, ptp=ptp)


@router.get("/collections/accounts/{account_id}", summary="Collections case for one account")
def collections_detail(account_id: str, session: Session = Depends(db)):
    return CollectionsService(session).detail(account_id)


@router.post("/collections/accounts/{account_id}/contacts", status_code=201,
             summary="Log a contact attempt and its outcome")
def collections_contact(account_id: str, payload: ContactIn, session: Session = Depends(db),
                        actor_name: str = Depends(actor),
                        key: str | None = Depends(idempotency_key)):
    def work(op):
        svc = CollectionsService(session)
        action = svc.log_contact(account_id, channel=payload.channel, outcome=payload.outcome,
                                 note=payload.note, next_action_date=payload.next_action_date,
                                 actor=actor_name)
        return {"action": svc.action_dict(action)}

    return run_operation(session, operation_type="COLLECTION_CONTACT", key=key,
                         payload={**payload.model_dump(mode="json"), "account_id": account_id},
                         actor_name=actor_name, account_id=account_id, fn=work)


@router.post("/collections/accounts/{account_id}/ptp", status_code=201,
             summary="Record a promise to pay")
def collections_ptp(account_id: str, payload: PtpIn, session: Session = Depends(db),
                    actor_name: str = Depends(actor),
                    key: str | None = Depends(idempotency_key)):
    def work(op):
        svc = CollectionsService(session)
        action = svc.promise_to_pay(account_id, ptp_date=payload.ptp_date,
                                    amount_paise=payload.amount_paise, note=payload.note,
                                    channel=payload.channel, actor=actor_name)
        return {"action": svc.action_dict(action)}

    return run_operation(session, operation_type="COLLECTION_PTP", key=key,
                         payload={**payload.model_dump(mode="json"), "account_id": account_id},
                         actor_name=actor_name, account_id=account_id, fn=work)


@router.post("/collections/accounts/{account_id}/assign", summary="Assign a collector")
def collections_assign(account_id: str, payload: AssignIn, session: Session = Depends(db),
                       actor_name: str = Depends(actor),
                       key: str | None = Depends(idempotency_key)):
    def work(op):
        a = CollectionsService(session).assign(account_id, assigned_to=payload.assigned_to,
                                               queue=payload.queue, note=payload.note,
                                               actor=actor_name)
        return {"assigned_to": a.assigned_to, "queue": a.queue}

    return run_operation(session, operation_type="COLLECTION_ASSIGN", key=key,
                         payload={**payload.model_dump(mode="json"), "account_id": account_id},
                         actor_name=actor_name, account_id=account_id, fn=work)


@router.post("/collections/accounts/{account_id}/notes", status_code=201,
             summary="Add a collector note")
def collections_note(account_id: str, payload: NoteIn, session: Session = Depends(db),
                     actor_name: str = Depends(actor),
                     key: str | None = Depends(idempotency_key)):
    def work(op):
        svc = CollectionsService(session)
        return {"action": svc.action_dict(svc.note(account_id, note=payload.note,
                                                   actor=actor_name))}

    return run_operation(session, operation_type="COLLECTION_NOTE", key=key,
                         payload={**payload.model_dump(mode="json"), "account_id": account_id},
                         actor_name=actor_name, account_id=account_id, fn=work)


@router.post("/collections/accounts/{account_id}/ots", status_code=201,
             summary="Offer a one-time settlement - raised as an NSTP request")
def collections_ots(account_id: str, payload: OtsIn, session: Session = Depends(db),
                    actor_name: str = Depends(actor),
                    key: str | None = Depends(idempotency_key)):
    from cms.services.service_requests import ServiceRequestService

    def work(op):
        request = ServiceRequestService(session).create(
            account_id=account_id, catalogue_code="ONE_TIME_SETTLEMENT", actor=actor_name,
            subject="One-time settlement offer", description=payload.reason,
            parameters={"settlement_amount_paise": payload.settlement_amount_paise,
                        "payment_due_date": payload.payment_due_date.isoformat(),
                        "reason": payload.reason})
        CollectionsService(session).note(
            account_id, action_type="OTS", actor=actor_name,
            reference_id=request.service_request_id,
            note=f"OTS offered for ₹{payload.settlement_amount_paise / 100:,.2f}, pay by "
                 f"{payload.payment_due_date.isoformat()} — awaiting approval "
                 f"(SR #{request.request_number})")
        return {"request": s.service_request(request)}

    return run_operation(session, operation_type="COLLECTION_OTS_OFFER", key=key,
                         payload={**payload.model_dump(mode="json"), "account_id": account_id},
                         actor_name=actor_name, account_id=account_id, fn=work)


@router.post("/collections/accounts/{account_id}/write-off",
             summary="Write the account off (irreversible)")
def collections_write_off(account_id: str, payload: WriteOffIn, session: Session = Depends(db),
                          actor_name: str = Depends(actor),
                          key: str | None = Depends(idempotency_key)):
    from cms.services.delinquency import DelinquencyService

    def work(op):
        result = DelinquencyService(session).write_off(
            account_id, reason=payload.reason, actor=actor_name, approval_ref=None,
            operation_id=op.operation_id)
        CollectionsService(session).note(account_id, action_type="WRITE_OFF",
                                         actor=actor_name, note=payload.reason)
        return result if isinstance(result, dict) else {"result": str(result)}

    return run_operation(session, operation_type="ACCOUNT_WRITE_OFF", key=key,
                         payload={**payload.model_dump(mode="json"), "account_id": account_id},
                         actor_name=actor_name, account_id=account_id, fn=work)


# ---- audit ----------------------------------------------------------------------
@router.get("/audit/events", summary="Every mutation: who, what, on which account, when")
def audit_events(actor_code: str | None = Query(default=None, alias="actor"),
                 operation_type: str | None = None, group: str | None = None,
                 account_id: str | None = None, date_from: date | None = None,
                 date_to: date | None = None, q: str | None = None,
                 limit: int = Query(default=300, le=2000), session: Session = Depends(db)):
    items = AuditService(session).events(
        actor=actor_code, operation_type=operation_type, group=group, account_id=account_id,
        date_from=date_from, date_to=date_to, q=q, limit=limit)
    return {"items": items, "count": len(items)}


@router.get("/audit/summary", summary="Audit volume by group, actor and day")
def audit_summary(session: Session = Depends(db)):
    return AuditService(session).summary()


# ---- communications ---------------------------------------------------------------
class ResendStatementIn(BaseModel):
    recipient_email: str | None = None
    trigger: str = "RESEND"


@router.get("/communications", summary="Statement e-mail delivery log")
def communications(account_id: str | None = None, status: str | None = None,
                   q: str | None = None, limit: int = Query(default=300, le=2000),
                   session: Session = Depends(db)):
    items = CommunicationService(session).list(account_id=account_id, status=status,
                                               q=q, limit=limit)
    by_status: dict[str, int] = {}
    for i in items:
        by_status[i["delivery_status"]] = by_status.get(i["delivery_status"], 0) + 1
    return {"items": items, "count": len(items), "by_status": by_status, "smtp": smtp_status()}


@router.get("/communications/{communication_id}/preview",
            summary="Preview the branded HTML statement e-mail",
            response_class=HTMLResponse)
def preview_communication_html(communication_id: str, session: Session = Depends(db)):
    html = CommunicationService(session).preview_html(communication_id)
    return HTMLResponse(content=html)


@router.get("/bills/{bill_id}/statement-email.html",
            summary="Preview the branded HTML statement e-mail for a bill",
            response_class=HTMLResponse)
def preview_bill_email_html(bill_id: str, trigger: str = "STATEMENT_RUN",
                            session: Session = Depends(db)):
    html = CommunicationService(session).render_bill_email_html(bill_id, trigger=trigger)
    return HTMLResponse(content=html)


@router.post("/bills/{bill_id}/email", status_code=201, summary="E-mail the statement again")
def resend_statement(bill_id: str,
                     payload: ResendStatementIn | None = Body(default=None),
                     session: Session = Depends(db),
                     actor_name: str = Depends(actor),
                     key: str | None = Depends(idempotency_key)):
    from cms.models import Bill

    bill = session.get(Bill, bill_id)
    if not bill:
        raise NotFound("bill not found", details={"bill_id": bill_id})
    req = payload or ResendStatementIn()

    def work(op):
        svc = CommunicationService(session)
        return {
            "communication": svc.to_dict(
                svc.resend(
                    bill_id,
                    actor=actor_name,
                    trigger=req.trigger or "RESEND",
                    recipient_email=req.recipient_email,
                )
            )
        }

    return run_operation(session, operation_type="STATEMENT_EMAIL", key=key,
                         payload={"bill_id": bill_id, "recipient_email": req.recipient_email},
                         actor_name=actor_name, account_id=bill.account_id, fn=work)


# ---- rewards --------------------------------------------------------------------
class RedeemIn(BaseModel):
    points: int = Field(gt=0)


@router.get("/accounts/{account_id}/rewards", summary="Points balance and history")
def rewards(account_id: str, session: Session = Depends(db)):
    return RewardService(session).summary(account_id)


@router.post("/accounts/{account_id}/rewards/redeem", status_code=201,
             summary="Redeem points as a statement credit")
def redeem(account_id: str, payload: RedeemIn, session: Session = Depends(db),
           actor_name: str = Depends(actor), key: str | None = Depends(idempotency_key)):
    def work(op):
        return RewardService(session).redeem(account_id, points=payload.points,
                                             actor=actor_name, operation_id=op.operation_id)

    return run_operation(session, operation_type="REWARD_REDEEM", key=key,
                         payload={**payload.model_dump(mode="json"), "account_id": account_id},
                         actor_name=actor_name, account_id=account_id, fn=work)


# ---- disputes register ----------------------------------------------------------
def _dispute_row(session: Session, d: Dispute, accounts: dict, customers: dict) -> dict[str, Any]:
    from datetime import datetime, timezone

    acct = accounts.get(d.account_id)
    cust = customers.get(acct.customer_id) if acct else None
    entry = session.get(LedgerEntry, d.entry_id) if d.entry_id else None
    opened = d.opened_at if d.opened_at.tzinfo else d.opened_at.replace(tzinfo=timezone.utc)
    end = d.resolved_at or datetime.now(timezone.utc)
    end = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
    return {**s.dispute(d), "dispute_number": d.dispute_number,
            "account_number": acct.account_number if acct else None,
            "customer_id": acct.customer_id if acct else None,
            "customer_name": cust.customer_full_name if cust else None,
            "merchant_name": entry.merchant_name if entry else None,
            "transaction_number": entry.transaction_number if entry else None,
            "transaction_amount_paise": entry.transaction_amount_paise if entry else None,
            "age_days": (end - opened).days,
            "form_submitted": d.dispute_id in _forms_submitted(session)}


def _forms_submitted(session: Session) -> set[str]:
    from cms.models import DisputeForm

    cache = session.info.get("_dispute_forms")
    if cache is None:
        cache = set(session.scalars(select(DisputeForm.dispute_id)))
        session.info["_dispute_forms"] = cache
    return cache


@router.get("/disputes", summary="Client-wide disputes register")
def disputes_register(status: str | None = None, stage: str | None = None,
                      account_id: str | None = None, session: Session = Depends(db)):
    stmt = select(Dispute)
    if status:
        stmt = stmt.where(Dispute.dispute_status == status)
    if stage:
        stmt = stmt.where(Dispute.stage == stage)
    if account_id:
        stmt = stmt.where(Dispute.account_id == account_id)
    rows = list(session.scalars(stmt.order_by(Dispute.opened_at.desc())))
    accounts, customers = owners(session, {d.account_id for d in rows})
    items = [_dispute_row(session, d, accounts, customers) for d in rows]
    open_items = [i for i in items if i["status"] == "OPEN"]
    return {"items": items, "count": len(items),
            "summary": {"open": len(open_items),
                        "open_amount_paise": sum(i["amount_paise"] for i in open_items),
                        "provisional_credit_paise": sum(i["provisional_credit_paise"] or 0
                                                        for i in open_items),
                        "resolved": len(items) - len(open_items),
                        "by_stage": {st: sum(1 for i in open_items if i["stage"] == st)
                                     for st in ("CHARGEBACK", "REPRESENTMENT",
                                                "PRE_ARBITRATION", "ARBITRATION")}}}


@router.get("/disputes/{dispute_id}", summary="One dispute with its timeline")
def dispute_detail(dispute_id: str, session: Session = Depends(db)):
    d = session.get(Dispute, dispute_id)
    if not d:
        raise NotFound("dispute not found", details={"dispute_id": dispute_id})
    accounts, customers = owners(session, {d.account_id})
    ops = [o for o in session.scalars(select(Operation)
                                      .where(Operation.account_id == d.account_id)
                                      .order_by(Operation.created_at))
           if (o.payload or {}).get("dispute_id") == dispute_id
           or (o.result or {}).get("dispute", {}).get("dispute_id") == dispute_id]
    linked = list(session.scalars(select(ServiceRequest).where(
        ServiceRequest.account_id == d.account_id,
        ServiceRequest.service_request_type == "CHARGEBACK")))
    linked = [r for r in linked if (r.response_payload or {}).get("dispute_id") == dispute_id
              or (r.parameters or {}).get("entry_id") == d.entry_id]
    from cms.models import DisputeForm, OutboundCampaignTask
    from cms.services.campaigns import CampaignService

    form = session.scalar(select(DisputeForm).where(DisputeForm.dispute_id == dispute_id))
    tasks = list(session.scalars(select(OutboundCampaignTask).where(
        OutboundCampaignTask.reference_type == "DISPUTE",
        OutboundCampaignTask.reference_id == dispute_id)
        .order_by(OutboundCampaignTask.created_at.desc())))
    return {"dispute": _dispute_row(session, d, accounts, customers),
            "timeline": [{"operation_id": o.operation_id, "operation_type": o.operation_type,
                          "actor": o.actor, "payload": o.payload,
                          "created_at": o.created_at.isoformat()} for o in ops],
            "service_requests": [s.service_request(r) for r in linked],
            "form": _dispute_form(form) if form else None,
            "outbound_tasks": CampaignService(session).serialize_many(tasks)}


def _dispute_form(f) -> dict:
    return {"dispute_form_id": f.dispute_form_id, "reason_code": f.reason_code,
            "description": f.description, "card_in_possession": f.card_in_possession,
            "merchant_contacted": f.merchant_contacted,
            "merchant_contact_date": f.merchant_contact_date.isoformat()
            if f.merchant_contact_date else None,
            "expected_amount_paise": f.expected_amount_paise,
            "submitted_via": f.submitted_via, "submitted_by": f.submitted_by,
            "voice_session_id": f.voice_session_id,
            "submitted_at": f.submitted_at.isoformat() if f.submitted_at else None}


class DisputeFormIn(BaseModel):
    reason_code: str = Field(min_length=2, max_length=32)
    description: str = Field(min_length=3, max_length=1000)
    card_in_possession: bool | None = None
    merchant_contacted: bool | None = None
    merchant_contact_date: date | None = None
    expected_amount_paise: int | None = Field(default=None, gt=0)


@router.post("/disputes/{dispute_id}/form", status_code=201,
             summary="Submit the customer's dispute form")
def submit_dispute_form(dispute_id: str, payload: DisputeFormIn,
                        session: Session = Depends(db), actor_name: str = Depends(actor),
                        key: str | None = Depends(idempotency_key)):
    from cms.services.disputes import DisputeService

    def work(op):
        form = DisputeService(session).submit_form(
            dispute_id, submitted_by=actor_name, submitted_via="CRM",
            **payload.model_dump())
        return {"form": _dispute_form(form)}

    dispute = session.get(Dispute, dispute_id)
    return run_operation(session, operation_type="DISPUTE_FORM_SUBMIT", key=key,
                         payload={**payload.model_dump(mode="json"), "dispute_id": dispute_id},
                         actor_name=actor_name,
                         account_id=dispute.account_id if dispute else None, fn=work)


# ---- eligibility checks & agent briefs ----------------------------------------------
@router.get("/eligibility/checks", summary="Every eligibility check a request policy can use")
def eligibility_checks():
    from cms.services.sr_policy import ELIGIBILITY_CHECKS

    return {"items": ELIGIBILITY_CHECKS}


@router.get("/policies/{policy_id}/agent-brief",
            summary="The instruction text agents receive for this policy version")
def policy_agent_brief(policy_id: str, session: Session = Depends(db)):
    from cms.services.agent_brief import brief_for
    from cms.services.agent_registry import agent_ownership

    p = session.get(Policy, policy_id)
    if not p:
        raise NotFound("policy not found", details={"policy_id": policy_id})
    out = brief_for(p.policy_category, p.rules or {}, policy_name=p.policy_name,
                    policy_code=p.policy_code, owners=agent_ownership(session))
    out["live"] = p.policy_status == "ACTIVE"
    return out


class BriefPreview(BaseModel):
    policy_category: str
    policy_name: str = ""
    policy_code: str = ""
    rules: dict[str, Any]


@router.post("/policies/agent-brief/preview",
             summary="Preview agent instructions for rules that are being edited")
def policy_agent_brief_preview(payload: BriefPreview, session: Session = Depends(db)):
    from cms.services.agent_brief import brief_for
    from cms.services.agent_registry import agent_ownership

    return brief_for(payload.policy_category, payload.rules, policy_name=payload.policy_name,
                     policy_code=payload.policy_code, owners=agent_ownership(session))


# ---- policies: versions & diff ------------------------------------------------------
@router.get("/programs/{program_id}/policies/{policy_code}/versions",
            summary="Every version of one policy, newest first")
def policy_versions(program_id: str, policy_code: str, session: Session = Depends(db)):
    rows = list(session.scalars(select(Policy).where(
        Policy.program_id == program_id, Policy.policy_code == policy_code)
        .order_by(Policy.policy_version.desc())))
    return {"items": [s.policy(p) for p in rows], "count": len(rows)}


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            out.update(_flatten(v, f"{prefix}.{k}" if prefix else str(k)))
        return out
    return {prefix: value}


@router.get("/policies/{policy_id}/diff", summary="Rule-by-rule difference between two versions")
def policy_diff(policy_id: str, against: str | None = None, session: Session = Depends(db)):
    p = session.get(Policy, policy_id)
    if not p:
        raise NotFound("policy not found", details={"policy_id": policy_id})
    if against:
        base = session.get(Policy, against)
    else:
        base = session.scalar(select(Policy).where(
            Policy.program_id == p.program_id, Policy.policy_code == p.policy_code,
            Policy.policy_version < p.policy_version).order_by(Policy.policy_version.desc()))
    left = _flatten(base.rules) if base else {}
    right = _flatten(p.rules)
    changes = []
    for key in sorted(set(left) | set(right)):
        a, b = left.get(key, None), right.get(key, None)
        if key not in left:
            changes.append({"path": key, "change": "ADDED", "before": None, "after": b})
        elif key not in right:
            changes.append({"path": key, "change": "REMOVED", "before": a, "after": None})
        elif a != b:
            changes.append({"path": key, "change": "CHANGED", "before": a, "after": b})
    return {"policy": s.policy(p), "base": s.policy(base) if base else None,
            "changes": changes, "unchanged": len(set(left) & set(right)) - sum(
                1 for c in changes if c["change"] == "CHANGED")}


@router.post("/policies/{policy_id}/reject", summary="Reject a draft policy version")
def reject_policy(policy_id: str, payload: NoteIn, session: Session = Depends(db),
                  actor_name: str = Depends(actor),
                  key: str | None = Depends(idempotency_key)):
    from cms.core.errors import Conflict

    p = session.get(Policy, policy_id)
    if not p:
        raise NotFound("policy not found", details={"policy_id": policy_id})
    if p.policy_status != "DRAFT":
        raise Conflict("only a draft version can be rejected", code="NOT_DRAFT",
                       details={"status": p.policy_status})

    def work(op):
        p.policy_status = "REJECTED"
        p.approved_by = actor_name
        p.description = ((p.description or "") + f"\n[Rejected by {actor_name}: {payload.note}]").strip()
        session.flush()
        return {"policy": s.policy(p)}

    return run_operation(session, operation_type="POLICY_REJECT", key=key,
                         payload={"policy_id": policy_id, "note": payload.note},
                         actor_name=actor_name, account_id=None, fn=work)


# ---- program metrics ----------------------------------------------------------------
@router.get("/program-metrics", summary="Book size, utilisation, delinquency mix and fee income per program")
def program_metrics(session: Session = Depends(db)):
    items = InsightService(session).program_metrics()
    return {"items": items, "count": len(items)}


@router.get("/programs/{program_id}/metrics", summary="Metrics for one program")
def one_program_metrics(program_id: str, session: Session = Depends(db)):
    if not session.get(Program, program_id):
        raise NotFound("program not found", details={"program_id": program_id})
    return InsightService(session).program_metrics(program_id)[0]


# ---- applied block codes (client-wide) -----------------------------------------
@router.get("/block-codes/applied", summary="Block codes applied across all accounts")
def applied_block_codes(status: str | None = "ACTIVE", level: str | None = None,
                        program_id: str | None = None, q: str | None = None,
                        limit: int = Query(default=300, le=2000),
                        session: Session = Depends(db)):
    from cms.models import AppliedBlockCode, BlockCode

    stmt = (select(AppliedBlockCode, BlockCode, Account, Customer)
            .join(BlockCode, BlockCode.block_code_id == AppliedBlockCode.block_code_id)
            .join(Account, Account.account_id == AppliedBlockCode.account_id)
            .join(Customer, Customer.customer_id == Account.customer_id))
    if status:
        stmt = stmt.where(AppliedBlockCode.status == status)
    if level:
        stmt = stmt.where(AppliedBlockCode.block_code_level == level)
    if program_id:
        stmt = stmt.where(Account.program_id == program_id)
    rows = session.execute(stmt.order_by(AppliedBlockCode.entry_timestamp.desc())
                           .limit(limit)).all()
    items = []
    for ab, bc, acc, cust in rows:
        name = " ".join(x for x in (cust.customer_first_name, getattr(cust, "customer_last_name", None)) if x)
        item = {
            "applied_block_code_id": ab.applied_block_code_id, "account_id": acc.account_id,
            "account_number": acc.account_number, "customer_id": cust.customer_id,
            "customer_name": name, "program_id": acc.program_id, "card_id": ab.card_id,
            "level": ab.block_code_level, "status": ab.status, "alias": bc.block_code_alias_name,
            "description": bc.block_code_description, "category": bc.block_code_category,
            "type": bc.block_code_type, "priority": bc.block_code_priority,
            "restricted": sorted(k for k, v in (bc.block_code_function_matrix or {}).items() if not v),
            "entry_event": ab.entry_event, "applied_by": ab.applier_user_id,
            "applied_at": ab.entry_timestamp.isoformat() if ab.entry_timestamp else None,
            "removed_at": ab.exit_timestamp.isoformat() if ab.exit_timestamp else None,
            "reason": ab.reason,
        }
        if q:
            hay = " ".join(str(v) for v in item.values() if v is not None).lower()
            if not all(t in hay for t in q.lower().split()):
                continue
        items.append(item)
    by_alias: dict[str, int] = {}
    for i in items:
        by_alias[i["alias"]] = by_alias.get(i["alias"], 0) + 1
    return {"items": items, "count": len(items), "by_alias": by_alias,
            "accounts": len({i["account_id"] for i in items})}
