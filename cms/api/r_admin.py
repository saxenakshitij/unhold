"""Admin RBAC (Users, Roles, Teams) and client-wide Operations endpoints."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, Query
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


# ---- Console Operator Authentication & Persona Directory -------------------
import base64
import hashlib
import hmac
import os
import time

_CONSOLE_TOKEN_TTL = 86400  # 24 hours


def _console_secret() -> bytes:
    return (os.getenv("CMS_ACTOR_SECRET") or os.getenv("CMS_CONSOLE_SECRET") or "unhold-console-dev-secret").encode()


def _console_password() -> str:
    return os.getenv("CMS_CONSOLE_PASSWORD", "unhold2026")


def _issue_console_token(user_code: str) -> tuple[str, int]:
    exp = int(time.time()) + _CONSOLE_TOKEN_TTL
    body = base64.urlsafe_b64encode(f"{user_code}|{exp}".encode()).decode().rstrip("=")
    sig = hmac.new(_console_secret(), body.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{body}.{sig}", exp


def _verify_console_token(token: str) -> str | None:
    if not token or "." not in token:
        return None
    body, sig = token.rsplit(".", 1)
    expected = hmac.new(_console_secret(), body.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        padded = body + "=" * (-len(body) % 4)
        raw = base64.urlsafe_b64decode(padded.encode()).decode()
        user_code, exp_s = raw.rsplit("|", 1)
        if int(exp_s) < int(time.time()):
            return None
        return user_code
    except Exception:
        return None


class ConsoleLoginRequest(BaseModel):
    identifier: str = Field(min_length=1, max_length=120)
    password: str = Field(default="", max_length=120)
    quick_demo: bool = False


@router.get("/auth/directory", summary="List active Console personas, roles, and teams for sign-in")
def console_auth_directory(session: Session = Depends(db)):
    svc = RbacService(session)
    users = svc.list_users()
    roles_by_code = {r.role_code: r for r in svc.list_roles()}
    items = []
    for u in users:
        if (u.get("status") or "ACTIVE") != "ACTIVE":
            continue
        rc = u.get("effective_role_code") or u.get("role") or ""
        role_obj = roles_by_code.get(rc)
        enabled_mods = [k for k, v in (u.get("permissions") or {}).items() if v.get("enabled")]
        items.append({
            "user_code": u["user_code"],
            "full_name": u["full_name"],
            "email": u.get("email") or f"{u['user_code']}@unhold.bank",
            "role_code": rc,
            "role_name": u.get("effective_role_name") or (role_obj.role_name if role_obj else rc),
            "role_description": role_obj.description if role_obj else "",
            "team_id": u.get("team_id"),
            "team_name": u.get("team_name"),
            "module_count": len(enabled_mods),
        })
    return {
        "items": items,
        "roles": [{"role_code": r.role_code, "role_name": r.role_name, "description": r.description}
                  for r in roles_by_code.values()],
        "demo_password_hint": _console_password(),
    }


@router.post("/auth/login", summary="Authenticate a Console operator and issue a session token")
def console_login(payload: ConsoleLoginRequest, session: Session = Depends(db)):
    from cms.core.errors import ApiError

    ident = payload.identifier.strip().lower()
    svc = RbacService(session)
    svc.ensure_defaults()
    users = svc.list_users()
    matched = None
    for u in users:
        if (u.get("user_code") or "").lower() == ident or (u.get("email") or "").lower() == ident:
            matched = u
            break
    if not matched:
        raise ApiError("No active Console user matches that email or username.", code="INVALID_CREDENTIALS", status_code=401)
    if (matched.get("status") or "ACTIVE") != "ACTIVE":
        raise ApiError("This operator account is inactive.", code="ACCOUNT_INACTIVE", status_code=403)
    if not payload.quick_demo:
        expected_pw = _console_password()
        if not payload.password or not hmac.compare_digest(payload.password, expected_pw):
            raise ApiError("Invalid password. Use the workspace password or pick a persona.", code="INVALID_CREDENTIALS", status_code=401)

    token, exp = _issue_console_token(matched["user_code"])
    return {
        "token": token,
        "expires_at": exp,
        "user": {
            "user_code": matched["user_code"],
            "full_name": matched["full_name"],
            "email": matched.get("email"),
            "role_code": matched.get("effective_role_code") or matched.get("role"),
            "role_name": matched.get("effective_role_name") or matched.get("role"),
            "team_id": matched.get("team_id"),
            "team_name": matched.get("team_name"),
            "permissions": matched.get("permissions") or {},
        },
    }


@router.get("/auth/me", summary="Resolve the currently authenticated Console operator")
def console_auth_me(
    authorization: str | None = Header(default=None),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
    session: Session = Depends(db),
):
    from cms.core.errors import ApiError

    user_code = None
    if authorization and authorization.lower().startswith("bearer "):
        user_code = _verify_console_token(authorization[7:].strip())
    if not user_code and x_actor:
        user_code = x_actor.strip()
    if not user_code:
        raise ApiError("Not signed in.", code="UNAUTHENTICATED", status_code=401)
    svc = RbacService(session)
    u = svc.user_by_code(user_code)
    if not u:
        raise ApiError("Unknown operator.", code="UNAUTHENTICATED", status_code=401)
    ser = svc.serialize_user(u)
    return {"user": ser}


@router.post("/auth/logout", summary="Sign out of the Operations Console")
def console_logout():
    return {"ok": True}
