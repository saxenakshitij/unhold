"""CRM service-request module.

This is the seam where the voice/agent engine (Unhold) will attach. It is stored
beside the CMS but is *not* part of it: a service request is work, not money. The
distinction matters because the CMS must remain valid without any CRM at all.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cms.api import serializers as s
from cms.api.deps import actor, db, idempotency_key, run_operation
from cms.core.errors import IllegalState, NotFound
from cms.core.ids import new
from cms.models import Account, ServiceRequest, ServiceRequestNote
from cms.schemas import NoteCreate, ServiceRequestCreate, ServiceRequestUpdate

router = APIRouter(prefix="/crm/v1", tags=["CRM - Service Requests"])

SLA_HOURS = {"URGENT": 4, "HIGH": 24, "NORMAL": 48, "LOW": 72}

ALLOWED_TRANSITIONS = {
    "OPEN": {"PENDING_CUSTOMER", "PENDING_APPROVAL", "IN_PROGRESS",
             "RESOLVED", "REJECTED", "CANCELLED"},
    "PENDING_CUSTOMER": {"IN_PROGRESS", "RESOLVED", "CANCELLED"},
    "PENDING_APPROVAL": {"IN_PROGRESS", "RESOLVED", "REJECTED"},
    "IN_PROGRESS": {"PENDING_CUSTOMER", "PENDING_APPROVAL", "RESOLVED",
                    "REJECTED", "CANCELLED"},
    "RESOLVED": set(),
    "REJECTED": set(),
    "CANCELLED": set(),
}

from cms.domain import catalogue as cat_domain
from cms.services.lookups import account_numbers

REQUEST_TYPES = {
    "QUERY": {"BILLING_QUERY", "TRANSACTION_QUERY", "LIMIT_QUERY",
              "CARD_STATUS_QUERY", "GENERAL_QUERY", "TICKET_STATUS"}
             | {e.code for e in cat_domain.ENTRIES if e.category == "QUERY"},
    "REQUEST": {"CARD_BLOCK", "CARD_UNBLOCK", "CARD_REPLACEMENT",
                "FEE_WAIVER", "INTEREST_WAIVER", "LIMIT_INCREASE",
                "ACCOUNT_CLOSURE", "LOAN_CONVERSION", "LOAN_FORECLOSURE",
                "LOAN_CANCELLATION", "ADDRESS_CHANGE"}
               | {e.code for e in cat_domain.ENTRIES if e.category == "REQUEST"},
    "COMPLAINT": {"CHARGEBACK", "FRAUD", "INCORRECT_CHARGE", "BUREAU_DISPUTE",
                  "SERVICE_QUALITY"}
                 | {e.code for e in cat_domain.ENTRIES if e.category == "COMPLAINT"},
}


def _sla_due(priority: str) -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=SLA_HOURS.get(priority, 48))


@router.get("/catalog", summary="Request types the CRM can raise")
def catalog():
    return {"catalog": [{"category": k, "types": sorted(v)}
                        for k, v in REQUEST_TYPES.items()]}


@router.post("/service-requests", status_code=201, summary="Raise a service request")
def create_request(payload: ServiceRequestCreate, session: Session = Depends(db),
                   actor_name: str = Depends(actor),
                   key: str | None = Depends(idempotency_key)):
    if payload.request_type not in REQUEST_TYPES.get(payload.category, set()):
        raise IllegalState(f"unknown request type {payload.request_type!r} "
                           f"for category {payload.category}",
                           code="UNKNOWN_REQUEST_TYPE")

    def work(op):
        cat_entry = cat_domain.BY_CODE.get(payload.request_type)
        # Delegate catalogue-backed requests with an account_id to the single
        # authoritative ServiceRequestService so validation & STP execution match.
        if cat_entry and payload.account_id:
            from cms.services.service_requests import ServiceRequestService

            request = ServiceRequestService(session).create(
                account_id=payload.account_id,
                catalogue_code=cat_entry.code,
                actor=actor_name,
                subject=payload.subject,
                description=payload.description,
                priority=payload.priority,
                parameters=payload.parameters,
                channel=payload.channel,
            )
            request.operation_id = op.operation_id
            session.flush()
            return {"request": s.service_request(request)}

        workflow = cat_entry.workflow if cat_entry else "NSTP"
        team_id = None
        if payload.account_id:
            from cms.services.sr_workflow import default_team_code
            from cms.services.teams import TeamService
            acc = session.get(Account, payload.account_id)
            if acc:
                team_code = (cat_entry.team if cat_entry
                             else default_team_code(payload.category, payload.request_type))
                team = TeamService(session).team_by_code(acc.client_id, team_code)
                team_id = team.team_id if team else None
        status = "PENDING_APPROVAL" if (cat_entry and workflow == "NSTP") else "OPEN"
        request = ServiceRequest(
            service_request_id=new("service_request"),
            customer_id=payload.customer_id,
            account_id=payload.account_id,
            service_request_category=payload.category,
            service_request_type=payload.request_type,
            catalogue_code=cat_entry.code if cat_entry else None,
            workflow_type=workflow,
            assigned_team_id=team_id,
            subject=payload.subject,
            description=payload.description,
            service_request_status=status,
            priority=payload.priority,
            channel=payload.channel,
            created_by=actor_name,
            sla_due_at=_sla_due(payload.priority),
            parameters=payload.parameters,
            operation_id=op.operation_id,
        )
        session.add(request)
        session.add(ServiceRequestNote(
            note_id=new("service_request"), service_request_id=request.service_request_id,
            note=f"Created via {payload.channel}: {payload.subject}",
            author=actor_name))
        session.flush()
        return {"request": s.service_request(request)}

    return run_operation(session, operation_type="SR_CREATE", key=key,
                         payload=payload.model_dump(mode="json"),
                         actor_name=actor_name, account_id=payload.account_id, fn=work)


@router.get("/service-requests", summary="List service requests")
def list_requests(status: str | None = None, account_id: str | None = None,
                  customer_id: str | None = None, category: str | None = None,
                  assigned_to: str | None = None, team_id: str | None = None,
                  sla: str | None = None, open_only: bool = False,
                  limit: int = Query(default=100, le=1000), session: Session = Depends(db),
                  actor_name: str = Depends(actor)):
    stmt = select(ServiceRequest)
    if assigned_to:
        stmt = stmt.where(ServiceRequest.assigned_to == (
            actor_name if assigned_to == "me" else assigned_to))
    if team_id:
        stmt = stmt.where(ServiceRequest.assigned_team_id == team_id)
    if open_only:
        stmt = stmt.where(ServiceRequest.service_request_status.notin_(
            ["RESOLVED", "REJECTED", "CANCELLED"]))
    if status:
        stmt = stmt.where(ServiceRequest.service_request_status == status)
    if account_id:
        stmt = stmt.where(ServiceRequest.account_id == account_id)
    if customer_id:
        stmt = stmt.where(ServiceRequest.customer_id == customer_id)
    if category:
        stmt = stmt.where(ServiceRequest.service_request_category == category)
    rows = list(session.scalars(
        stmt.order_by(ServiceRequest.created_at.desc()).limit(limit)))
    accts = account_numbers(session, (r.account_id for r in rows))
    items = [{**s.service_request(r), "account_number": accts.get(r.account_id)}
             for r in rows]
    if sla:
        items = [i for i in items if i["sla_state"] == sla]
    return {"items": items, "count": len(items)}


@router.get("/service-requests/summary", summary="Queue metrics")
def summary(session: Session = Depends(db), actor_name: str = Depends(actor)):
    rows = session.execute(
        select(ServiceRequest.service_request_status,
               ServiceRequest.service_request_category,
               func.count()).group_by(ServiceRequest.service_request_status,
                                      ServiceRequest.service_request_category))
    by_status: dict[str, int] = {}
    by_category: dict[str, int] = {}
    for status, category, count in rows:
        by_status[status] = by_status.get(status, 0) + count
        by_category[category] = by_category.get(category, 0) + count
    total = sum(by_status.values())
    breached = session.scalar(
        select(func.count()).where(ServiceRequest.sla_due_at < datetime.now(timezone.utc),
                                   ServiceRequest.service_request_status.notin_(
                                       ["RESOLVED", "REJECTED", "CANCELLED"]))) or 0
    from cms.services.sr_workflow import TERMINAL, sla_state
    open_rows = list(session.scalars(select(ServiceRequest).where(
        ServiceRequest.service_request_status.notin_(list(TERMINAL)))))
    at_risk = sum(1 for r in open_rows if sla_state(r)["sla_state"] == "AT_RISK")
    mine = sum(1 for r in open_rows if r.assigned_to == actor_name)
    unassigned = sum(1 for r in open_rows if not r.assigned_to)
    escalated = sum(1 for r in open_rows if (r.escalation_level or 0) > 0)
    return {"total": total, "by_status": by_status, "by_category": by_category,
            "sla_breached": int(breached), "sla_at_risk": at_risk,
            "assigned_to_me": mine, "unassigned": unassigned, "escalated": escalated,
            "open": len(open_rows)}


@router.get("/service-requests/{request_id}", summary="Service request detail")
def get_request(request_id: str, session: Session = Depends(db)):
    request = session.get(ServiceRequest, request_id)
    if not request:
        raise NotFound("service request not found",
                       details={"service_request_id": request_id})
    notes = list(session.scalars(
        select(ServiceRequestNote).where(
            ServiceRequestNote.service_request_id == request_id)
        .order_by(ServiceRequestNote.created_at)))
    from cms.domain import catalogue
    from cms.models import Account, Customer, Program

    req_dict = s.service_request(request)
    acc = session.get(Account, request.account_id) if request.account_id else None
    cust = session.get(Customer, request.customer_id or (acc.customer_id if acc else None))
    prog = session.get(Program, acc.program_id) if acc and acc.program_id else None
    cat_entry = catalogue.BY_CODE.get(request.catalogue_code or request.service_request_type or "")
    req_dict.update({
        "alias": f"SR-{request.request_number}" if request.request_number else request.service_request_id,
        "account_number": acc.account_number if acc else None,
        "account_status": acc.account_status if acc else None,
        "program_name": prog.program_name if prog else None,
        "customer_name": cust.customer_full_name if cust else None,
        "customer_mobile": cust.customer_mobile_number if cust else None,
        "catalogue_code": request.catalogue_code or request.service_request_type,
        "catalogue_name": cat_entry.name if cat_entry else None,
        "catalogue_description": cat_entry.description if cat_entry else None,
        "response_payload": request.response_payload,
    })
    return {"request": req_dict,
            "notes": [{"note": n.note, "author": n.author,
                       "created_at": n.created_at.isoformat()} for n in notes]}


def _transition(session: Session, request: ServiceRequest, *, status: str | None,
                resolution: str | None, actor_name: str) -> dict | None:
    """Move a request to a new status, executing it if an NSTP approval."""
    exec_payload = None
    if status and status != request.service_request_status:
        allowed = ALLOWED_TRANSITIONS.get(request.service_request_status, set())
        if status not in allowed:
            raise IllegalState(
                f"cannot move from {request.service_request_status} to {status}",
                details={"from": request.service_request_status,
                         "to": status, "allowed": sorted(allowed)})
        if status in ("RESOLVED", "REJECTED") and not resolution:
            raise IllegalState("a resolution note is required to close a request",
                               code="RESOLUTION_REQUIRED")
        if (status == "RESOLVED"
                and request.service_request_status == "PENDING_APPROVAL"
                and actor_name == request.created_by):
            from cms.core.errors import PolicyDenied
            raise PolicyDenied(
                "maker-checker violation: request creator cannot approve their own request",
                code="MAKER_CHECKER_VIOLATION")
        if (status == "RESOLVED"
                and request.service_request_status == "PENDING_APPROVAL"
                and request.account_id and request.parameters):
            from cms.services.service_requests import ServiceRequestService
            exec_payload = ServiceRequestService(session)._execute_action(
                request, actor_name, resolution or "Approved via Operations")
            if exec_payload:
                request.response_payload = exec_payload
        previous = request.service_request_status
        request.service_request_status = status
        if status in ("RESOLVED", "REJECTED", "CANCELLED"):
            request.resolved_by = actor_name
            request.resolved_at = datetime.now(timezone.utc)
            request.resolution_reason = resolution
        if status == "RESOLVED":
            from cms.services.channel_limits import ChannelLimitService

            ChannelLimitService(session).apply_from_request(request)
        if status in ("RESOLVED", "REJECTED") and request.workflow_type == "NSTP":
            from cms.services.service_requests import maybe_queue_nstp_followup_campaign

            followup_task = maybe_queue_nstp_followup_campaign(session, request)
            if followup_task:
                exec_payload = {
                    **(exec_payload or {}),
                    "followup_campaign_task_id": followup_task.task_id,
                    "followup_campaign_type": followup_task.campaign_type,
                }
        from cms.services.ledger import record_operation
        record_operation(
            session, f"SR_{status}" if status in ("RESOLVED", "REJECTED", "CANCELLED")
            else "SR_STATUS", actor=actor_name, account_id=request.account_id,
            payload={"service_request_id": request.service_request_id,
                     "request_number": request.request_number,
                     "type": request.service_request_type, "from": previous,
                     "to": status, "resolution": resolution},
            result=exec_payload or {"status": status})
    return exec_payload


@router.patch("/service-requests/{request_id}", summary="Update status / assignment")
def update_request(request_id: str, payload: ServiceRequestUpdate,
                   session: Session = Depends(db), actor_name: str = Depends(actor)):
    request = session.get(ServiceRequest, request_id)
    if not request:
        raise NotFound("service request not found",
                       details={"service_request_id": request_id})

    _transition(session, request, status=payload.status, resolution=payload.resolution,
                actor_name=actor_name)

    if payload.assigned_to is not None:
        request.assigned_to = payload.assigned_to or None
    if payload.priority is not None:
        request.priority = payload.priority
        request.sla_due_at = _sla_due(payload.priority)
    if payload.resolution is not None:
        request.resolution = payload.resolution

    session.add(ServiceRequestNote(
        note_id=new("service_request"), service_request_id=request_id,
        note=f"Status -> {request.service_request_status}"
             + (f": {payload.resolution}" if payload.resolution else ""),
        author=actor_name))
    session.flush()
    return s.service_request(request)


class _AssignIn(BaseModel):
    team_id: str | None = None
    assigned_to: str | None = None
    clear_assignee: bool = False


class _EscalateIn(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)
    assigned_to: str | None = None


class _BulkIn(BaseModel):
    service_request_ids: list[str] = Field(min_length=1, max_length=200)
    status: str = Field(pattern=r"^(RESOLVED|REJECTED)$")
    resolution: str = Field(min_length=1, max_length=1000)


def _get(session: Session, request_id: str) -> ServiceRequest:
    request = session.get(ServiceRequest, request_id)
    if not request:
        raise NotFound("service request not found",
                       details={"service_request_id": request_id})
    return request


@router.post("/service-requests/{request_id}/assign", summary="Assign a team and/or an owner")
def assign_request(request_id: str, payload: _AssignIn, session: Session = Depends(db),
                   actor_name: str = Depends(actor)):
    from cms.services.ledger import record_operation
    from cms.services.sr_workflow import assign

    request = assign(session, _get(session, request_id), actor=actor_name,
                     team_id=payload.team_id, assigned_to=payload.assigned_to,
                     clear_assignee=payload.clear_assignee)
    record_operation(session, "SR_ASSIGN", actor=actor_name, account_id=request.account_id,
                     payload={"service_request_id": request_id, **payload.model_dump()},
                     result={"assigned_to": request.assigned_to,
                             "assigned_team_id": request.assigned_team_id})
    return s.service_request(request)


@router.post("/service-requests/{request_id}/escalate",
             summary="Escalate: bump priority one level and tighten the SLA")
def escalate_request(request_id: str, payload: _EscalateIn, session: Session = Depends(db),
                     actor_name: str = Depends(actor)):
    from cms.services.ledger import record_operation
    from cms.services.sr_workflow import escalate

    request = escalate(session, _get(session, request_id), actor=actor_name,
                       reason=payload.reason, assigned_to=payload.assigned_to)
    record_operation(session, "SR_ESCALATE", actor=actor_name, account_id=request.account_id,
                     payload={"service_request_id": request_id, **payload.model_dump()},
                     result={"priority": request.priority,
                             "escalation_level": request.escalation_level})
    return s.service_request(request)


@router.get("/service-requests/{request_id}/preview",
            summary="What approving this request will do, in words")
def preview_request(request_id: str, session: Session = Depends(db)):
    from cms.services.sr_workflow import preview

    return preview(session, _get(session, request_id))


@router.post("/service-requests/bulk-resolve",
             summary="Approve or reject several pending requests with one remark")
def bulk_resolve(payload: _BulkIn, session: Session = Depends(db),
                 actor_name: str = Depends(actor)):
    results = []
    for rid in payload.service_request_ids:
        savepoint = session.begin_nested()
        try:
            request = _get(session, rid)
            out = _transition(session, request, status=payload.status,
                              resolution=payload.resolution, actor_name=actor_name)
            request.resolution = payload.resolution
            session.add(ServiceRequestNote(
                note_id=new("service_request"), service_request_id=rid,
                note=f"Bulk {payload.status.lower()}: {payload.resolution}",
                author=actor_name))
            session.flush()
            savepoint.commit()
            results.append({"service_request_id": rid, "ok": True,
                            "number": request.request_number, "executed": out})
        except Exception as exc:  # one bad item must not sink the batch
            savepoint.rollback()
            code = getattr(exc, "code", "ERROR")
            results.append({"service_request_id": rid, "ok": False, "code": code,
                            "message": str(getattr(exc, "message", exc))})
    return {"results": results,
            "succeeded": sum(1 for r in results if r["ok"]),
            "failed": sum(1 for r in results if not r["ok"])}


@router.post("/service-requests/{request_id}/notes", status_code=201,
             summary="Add a note")
def add_note(request_id: str, payload: NoteCreate, session: Session = Depends(db)):
    if not session.get(ServiceRequest, request_id):
        raise NotFound("service request not found",
                       details={"service_request_id": request_id})
    note = ServiceRequestNote(note_id=new("service_request"),
                              service_request_id=request_id,
                              note=payload.note, author=payload.author)
    session.add(note)
    session.flush()
    return {"note_id": note.note_id, "created_at": note.created_at.isoformat()}


@router.get("/recent-accounts", summary="The last twenty accounts this actor opened")
def recent_accounts(limit: int = Query(default=20, le=50),
                    actor_name: str = Depends(actor), session: Session = Depends(db)):
    from cms.services.recent import RecentService

    items = RecentService(session).list(actor_name, limit=limit)
    return {"items": items, "count": len(items), "actor": actor_name}


@router.get("/customers", summary="Customer directory with their accounts")
def customer_directory(q: str | None = None,
                       limit: int = Query(default=50, le=200),
                       session: Session = Depends(db)):
    from sqlalchemy import func

    from cms.models import Account, Customer

    stmt = select(Customer).order_by(Customer.customer_first_name)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(func.lower(Customer.customer_first_name).like(like)
                          | func.lower(Customer.customer_last_name).like(like)
                          | func.lower(Customer.customer_mobile_number).like(like)
                          | func.lower(Customer.customer_cif).like(like))
    rows = list(session.scalars(stmt.limit(limit)))
    out = []
    for customer in rows:
        accounts = list(session.scalars(
            select(Account).where(Account.customer_id == customer.customer_id)))
        out.append({
            "customer_id": customer.customer_id, "number": customer.customer_number,
            "cif": customer.customer_cif, "name": customer.customer_full_name,
            "mobile": customer.customer_mobile_number,
            "email": customer.customer_email_id,
            "program_id": customer.program_id, "status": customer.customer_status,
            "accounts": [{"account_id": a.account_id, "number": a.account_number,
                          "status": a.account_status,
                          "lifecycle": a.account_lifecycle} for a in accounts],
        })
    return {"items": out, "count": len(out)}


@router.get("/accounts/{account_id}/context", summary="Support workspace context")
def account_context(account_id: str, session: Session = Depends(db),
                    actor_name: str = Depends(actor)):
    """One call for the support agent: balances, limits, cards, restrictions,
    bills, delinquency and open requests. Assembled server-side so the console
    cannot piece together an inconsistent view."""
    from cms.services.accounts import AccountService
    from cms.services.customers import CustomerService
    from cms.services.blockcodes import BlockCodeService
    from cms.services.delinquency import DelinquencyService
    from cms.services.fees import FeeService
    from cms.services.loans import LoanService

    from cms.services.recent import RecentService

    RecentService(session).record(actor_name, account_id)
    view = AccountService(session).view(account_id)
    account = view["account"]
    from cms.models import BucketBalance, Card

    cards = list(session.scalars(select(Card).where(Card.account_id == account_id)))
    delinq = DelinquencyService(session).get(account_id)
    open_requests = list(session.scalars(
        select(ServiceRequest).where(
            ServiceRequest.account_id == account_id,
            ServiceRequest.service_request_status.notin_(
                ["RESOLVED", "REJECTED", "CANCELLED"]))
        .order_by(ServiceRequest.created_at.desc())))

    customer = AccountService(session).get(account_id).customer
    relationship = (CustomerService(session).get_relationship(customer.relationship_id)
                    if customer else None)
    from cms.models import Customer, CustomerAddress, CustomerOvd, Program
    program = session.get(Program, account.program_id)
    sibling_ids = ([c.customer_id for c in session.scalars(
        select(Customer).where(Customer.relationship_id == customer.relationship_id))]
        if customer else [])
    addresses = list(session.scalars(
        select(CustomerAddress).where(CustomerAddress.customer_id.in_(sibling_ids)))) if sibling_ids else []
    ovds = list(session.scalars(
        select(CustomerOvd).where(CustomerOvd.customer_id.in_(sibling_ids)))) if sibling_ids else []
    return {
        "account": s.account(account),
        "program": s.program(program) if program else None,
        "customer": s.customer(customer),
        "relationship": s.relationship(relationship) if relationship else None,
        "addresses": [s.address(a) for a in addresses],
        "ovds": [{"ovd_id": o.customer_ovd_id, "type": o.customer_ovd_id_type,
                  "masked_number": o.customer_ovd_id_number_masked,
                  "valid_till": o.customer_ovd_valid_till.isoformat()
                  if o.customer_ovd_valid_till else None} for o in ovds],
        "limits": view["limits"],
        "balance": view["balance"],
        "books": view["books"],
        "bills": [s.bill(b) for b in view["bills"][:6]],
        "cards": [s.card(c) for c in cards],
        "restrictions": BlockCodeService(session).effective(account_id),
        "delinquency": s.delinquency(delinq) if delinq else None,
        "apportionment": _latest_apportionment(session, account_id),
        "apportionment_groups": _apportionment_groups(session, account_id),
        "bucket_balances": [s.bucket_balance(b) for b in session.scalars(
            select(BucketBalance).where(BucketBalance.account_id == account_id)
            .order_by(BucketBalance.max_dpd.desc()))],
        "fees": [s.fee(f) for f in FeeService(session).list(account_id)][:10],
        "loans": [s.loan(loan) for loan in LoanService(session).list_loans(account_id)],
        "closure_blockers": view["closure_blockers"],
        "open_service_requests": [s.service_request(r) for r in open_requests],
    }


def _apportionment_groups(session, account_id: str, limit: int = 20) -> list[dict]:
    """Every repayment with the lines it paid off, newest first."""
    from sqlalchemy import select as _select

    from cms.models import Bill, RepaymentApportionment

    rows = list(session.scalars(
        _select(RepaymentApportionment)
        .where(RepaymentApportionment.account_id == account_id)
        .order_by(RepaymentApportionment.applied_at.desc(),
                  RepaymentApportionment.sequence_no)))
    bill_ids = {row.bill_id for row in rows if row.bill_id}
    bills = {b.bill_id: b for b in session.scalars(
        _select(Bill).where(Bill.bill_id.in_(bill_ids)))} if bill_ids else {}
    groups: dict[str, dict] = {}
    for row in rows:
        bucket = groups.setdefault(row.repayment_voucher_id, {
            "repayment_voucher_id": row.repayment_voucher_id,
            "applied_at": row.applied_at, "strategy": row.strategy,
            "total_paise": 0, "lines": []})
        bill = bills.get(row.bill_id) if row.bill_id else None
        bucket["lines"].append({
            "component": row.component, "ledger_code": row.ledger_code,
            "amount_paise": row.amount_paise, "bill_id": row.bill_id,
            "bill_number": bill.bill_reference if bill else None,
            "billing_cycle_id": row.billing_cycle_id})
        bucket["total_paise"] += row.amount_paise
    return list(groups.values())[:limit]


def _latest_apportionment(session, account_id: str) -> dict | None:
    from sqlalchemy import select as _select

    from cms.models import RepaymentApportionment

    rows = list(session.scalars(
        _select(RepaymentApportionment)
        .where(RepaymentApportionment.account_id == account_id)
        .order_by(RepaymentApportionment.applied_at.desc(),
                  RepaymentApportionment.sequence_no)))
    if not rows:
        return None
    latest = rows[0].repayment_voucher_id
    lines = [r for r in rows if r.repayment_voucher_id == latest]
    lines.sort(key=lambda r: r.sequence_no)
    return {"repayment_voucher_id": latest,
            "applied_at": lines[0].applied_at.isoformat(),
            "strategy": lines[0].strategy,
            "total_paise": sum(r.amount_paise for r in lines),
            "lines": [{"component": r.component, "ledger_code": r.ledger_code,
                       "amount_paise": r.amount_paise, "bill_id": r.bill_id,
                       "billing_cycle_id": r.billing_cycle_id}
                      for r in lines]}
