"""Admin RBAC (Users, Roles, Teams) and client-wide Operations endpoints."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.api import serializers as s
from cms.api.deps import db, idempotency_key, run_operation
from cms.core.security import require_module
from cms.models import Account, Dispute, Program
from cms.services.authorisations import AuthorisationService, SettlementService
from cms.services.ledger import LedgerService
from cms.services.rbac import DASHBOARDS, MODULES, RbacService
from cms.services.lookups import account_numbers, customers_by_id

router = APIRouter(prefix="/admin", tags=["Admin & Operations"])


class AccessUpdate(BaseModel):
    permissions: dict[str, Any]


class RoleCreate(BaseModel):
    role_code: str = Field(min_length=2, max_length=48)
    role_name: str = Field(min_length=2, max_length=120)
    description: str | None = None
    permissions: dict[str, Any] = Field(default_factory=dict)


class RoleUpdate(BaseModel):
    role_name: str | None = None
    description: str | None = None
    permissions: dict[str, Any] | None = None


class TeamCreateAdmin(BaseModel):
    team_code: str = Field(min_length=2, max_length=48)
    team_name: str = Field(min_length=2, max_length=120)
    description: str | None = None
    role_id: str | None = None
    member_user_ids: list[str] = Field(default_factory=list)


class TeamUpdateAdmin(BaseModel):
    team_name: str | None = None
    description: str | None = None
    role_id: str | None = None
    member_user_ids: list[str] | None = None


class UserCreateAdmin(BaseModel):
    user_code: str = Field(min_length=2, max_length=48)
    full_name: str = Field(min_length=2, max_length=120)
    email: str | None = None
    team_id: str | None = None
    direct_role_id: str | None = None


class UserUpdateAdmin(BaseModel):
    full_name: str | None = None
    email: str | None = None
    status: str | None = None
    team_id: str | None = None
    direct_role_id: str | None = None


class DirectSettlementRequest(BaseModel):
    account_id: str
    amount_paise: int = Field(gt=0)
    channel: str = "ECOM"
    merchant_name: str = "Direct Back-Office Settlement"
    batch_ref: str | None = None


# ---- Modules & Legacy Access ----------------------------------------------
@router.get("/modules", summary="Module and feature permission catalogue")
def list_modules():
    return {"dashboards": DASHBOARDS, "modules": MODULES}


@router.get("/access", summary="List all users, roles, teams, and modules")
def list_access(session: Session = Depends(db)):
    svc = RbacService(session)
    return {
        "items": svc.list_users(),
        "roles": [{"role_id": r.role_id, "role_code": r.role_code,
                   "role_name": r.role_name, "description": r.description,
                   "permissions": r.permissions} for r in svc.list_roles()],
        "teams": svc.list_teams(),
        "dashboards": DASHBOARDS,
        "modules": MODULES,
    }


@router.get("/access/{user_code}", summary="Get effective permissions for one operator")
def get_access(user_code: str, session: Session = Depends(db)):
    data = RbacService(session).get_by_code(user_code)
    return {**data, "modules": MODULES}


@router.put("/access/{user_code}", summary="Update effective role permissions for a user")
def update_access(user_code: str, payload: AccessUpdate,
                  session: Session = Depends(db),
                  actor_name: str = Depends(require_module("admin")),
                  key: str | None = Depends(idempotency_key)):
    def work(op):
        return RbacService(session).update_permissions_by_code(user_code, payload.permissions)

    return run_operation(session, operation_type="RBAC_UPDATE", key=key,
                         payload={"user_code": user_code,
                                  "permissions": payload.permissions},
                         actor_name=actor_name, account_id=None, fn=work)


# ---- Roles CRUD -----------------------------------------------------------
@router.get("/roles", summary="List all roles and module/feature permissions")
def list_roles(session: Session = Depends(db)):
    rows = RbacService(session).list_roles()
    return {
        "items": [{"role_id": r.role_id, "role_code": r.role_code,
                   "role_name": r.role_name, "description": r.description,
                   "permissions": r.permissions} for r in rows],
        "modules": MODULES,
    }


@router.post("/roles", status_code=201, summary="Create a new role")
def create_role(payload: RoleCreate, session: Session = Depends(db),
                actor_name: str = Depends(require_module("admin")),
                key: str | None = Depends(idempotency_key)):
    def work(op):
        r = RbacService(session).create_role(
            role_code=payload.role_code, role_name=payload.role_name,
            description=payload.description, permissions=payload.permissions)
        return {"role": {"role_id": r.role_id, "role_code": r.role_code,
                         "role_name": r.role_name, "description": r.description,
                         "permissions": r.permissions}}

    return run_operation(session, operation_type="ROLE_CREATE", key=key,
                         payload=payload.model_dump(mode="json"),
                         actor_name=actor_name, account_id=None, fn=work)


@router.put("/roles/{role_id}", summary="Edit an existing role and its permissions")
def update_role(role_id: str, payload: RoleUpdate, session: Session = Depends(db),
                actor_name: str = Depends(require_module("admin")),
                key: str | None = Depends(idempotency_key)):
    def work(op):
        r = RbacService(session).update_role(
            role_id, role_name=payload.role_name,
            description=payload.description, permissions=payload.permissions)
        return {"role": {"role_id": r.role_id, "role_code": r.role_code,
                         "role_name": r.role_name, "description": r.description,
                         "permissions": r.permissions}}

    return run_operation(session, operation_type="ROLE_UPDATE", key=key,
                         payload={**payload.model_dump(mode="json"), "role_id": role_id},
                         actor_name=actor_name, account_id=None, fn=work)


# ---- Teams CRUD -----------------------------------------------------------
@router.get("/teams", summary="List all access teams with their assigned role and members")
def list_teams(session: Session = Depends(db)):
    return {"items": RbacService(session).list_teams()}


@router.post("/teams", status_code=201, summary="Create a new team with an assigned role")
def create_team(payload: TeamCreateAdmin, session: Session = Depends(db),
                actor_name: str = Depends(require_module("admin")),
                key: str | None = Depends(idempotency_key)):
    def work(op):
        t = RbacService(session).create_team(
            team_code=payload.team_code, team_name=payload.team_name,
            description=payload.description, role_id=payload.role_id,
            member_user_ids=payload.member_user_ids)
        return {"access_team_id": t.access_team_id, "team_code": t.team_code,
                "team_name": t.team_name, "role_id": t.role_id}

    return run_operation(session, operation_type="ACCESS_TEAM_CREATE", key=key,
                         payload=payload.model_dump(mode="json"),
                         actor_name=actor_name, account_id=None, fn=work)


@router.put("/teams/{access_team_id}", summary="Edit a team's role, details, and members")
def update_team(access_team_id: str, payload: TeamUpdateAdmin,
                session: Session = Depends(db), actor_name: str = Depends(require_module("admin")),
                key: str | None = Depends(idempotency_key)):
    def work(op):
        # An omitted role_id must leave the team's role alone; only an explicit
        # null clears it. Routing every request through `payload.role_id` made a
        # name-only edit silently drop the role.
        t = RbacService(session).update_team(
            access_team_id, team_name=payload.team_name,
            description=payload.description,
            role_id=(payload.role_id if "role_id" in payload.model_fields_set
                     else ...),
            member_user_ids=payload.member_user_ids)
        return {"access_team_id": t.access_team_id, "team_code": t.team_code,
                "team_name": t.team_name, "role_id": t.role_id}

    return run_operation(session, operation_type="ACCESS_TEAM_UPDATE", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "access_team_id": access_team_id},
                         actor_name=actor_name, account_id=None, fn=work)


# ---- Users CRUD -----------------------------------------------------------
@router.get("/users", summary="List all admin RBAC users")
def list_users(session: Session = Depends(db)):
    return {"items": RbacService(session).list_users()}


@router.post("/users", status_code=201, summary="Create a new user (assign either team OR direct role)")
def create_user(payload: UserCreateAdmin, session: Session = Depends(db),
                actor_name: str = Depends(require_module("admin")),
                key: str | None = Depends(idempotency_key)):
    def work(op):
        svc = RbacService(session)
        u = svc.create_user(
            user_code=payload.user_code, full_name=payload.full_name,
            email=payload.email, team_id=payload.team_id,
            direct_role_id=payload.direct_role_id)
        return {"user": svc.serialize_user(u)}

    return run_operation(session, operation_type="ACCESS_USER_CREATE", key=key,
                         payload=payload.model_dump(mode="json"),
                         actor_name=actor_name, account_id=None, fn=work)


@router.put("/users/{access_user_id}", summary="Edit a user (enforces team vs direct role mutual exclusion)")
def update_user(access_user_id: str, payload: UserUpdateAdmin,
                session: Session = Depends(db), actor_name: str = Depends(require_module("admin")),
                key: str | None = Depends(idempotency_key)):
    def work(op):
        svc = RbacService(session)
        # Omitted membership fields must not clear membership: a name-only edit
        # used to wipe the user's team and direct role.
        provided = payload.model_fields_set
        u = svc.update_user(
            access_user_id, full_name=payload.full_name, email=payload.email,
            status=payload.status,
            team_id=(payload.team_id if "team_id" in provided else ...),
            direct_role_id=(payload.direct_role_id
                            if "direct_role_id" in provided else ...))
        return {"user": svc.serialize_user(u)}

    return run_operation(session, operation_type="ACCESS_USER_UPDATE", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "access_user_id": access_user_id},
                         actor_name=actor_name, account_id=None, fn=work)


# ---- Client-wide Operations Helpers (with numeric aliases) ----------------
@router.get("/accounts", summary="Client-wide account directory for Operations")
def list_all_accounts(limit: int = Query(default=500, ge=1, le=2000),
                      session: Session = Depends(db)):
    # Balances are computed per row, so the directory is bounded.
    accounts = list(session.scalars(select(Account).order_by(Account.created_at.desc())
                                    .limit(limit)))
    customers = customers_by_id(session, (a.customer_id for a in accounts))
    programs = {p.program_id: p for p in session.scalars(select(Program))}
    ledger = LedgerService(session)
    items = []
    for a in accounts:
        c = customers.get(a.customer_id)
        p = programs.get(a.program_id)
        bal = ledger.balance(a.account_id)
        items.append({
            "account_id": a.account_id,
            "account_number": a.account_number,
            "customer_id": a.customer_id,
            "customer_number": c.customer_number if c else None,
            "customer_name": c.customer_full_name if c else a.customer_id,
            "customer_cif": c.customer_cif if c else "",
            "program_id": a.program_id,
            "program_name": p.program_name if p else a.program_id,
            "account_status": a.account_status,
            "account_lifecycle": a.account_lifecycle,
            "outstanding_paise": bal.total_outstanding_paise,
            "surplus_paise": bal.surplus_paise,
        })
    return {"items": items, "count": len(items)}


@router.get("/disputes", summary="Client-wide disputes and chargebacks queue")
def list_all_disputes(status: str | None = None, session: Session = Depends(db)):
    stmt = select(Dispute)
    if status:
        stmt = stmt.where(Dispute.dispute_status == status)
    rows = list(session.scalars(stmt.order_by(Dispute.opened_at.desc()).limit(100)))
    accts = account_numbers(session, (d.account_id for d in rows))
    return {
        "items": [{**s.dispute(d), "dispute_number": d.dispute_number,
                   "account_number": accts.get(d.account_id)} for d in rows],
        "count": len(rows),
    }


@router.post("/operations/direct-settlement", status_code=201,
             summary="Back-office direct settlement (authorise + settle on any account)")
def direct_settlement(payload: DirectSettlementRequest,
                      session: Session = Depends(db),
                      actor_name: str = Depends(require_module("admin")),
                      key: str | None = Depends(idempotency_key)):
    def work(op):
        auth = AuthorisationService(session).authorise(
            account_id=payload.account_id,
            amount_paise=payload.amount_paise,
            channel=payload.channel,
            merchant_name=payload.merchant_name,
            operation_id=op.operation_id,
        )
        stl = SettlementService(session).settle(
            auth.authorisation_id,
            settled_amount_paise=payload.amount_paise,
            batch_ref=payload.batch_ref,
            operation_id=op.operation_id,
        )
        return {"authorisation": s.authorisation(auth),
                "settlement": s.settlement(stl),
                "voucher_id": stl.voucher_id}

    return run_operation(session, operation_type="DIRECT_SETTLEMENT", key=key,
                         payload=payload.model_dump(mode="json"),
                         actor_name=actor_name, account_id=payload.account_id, fn=work)
