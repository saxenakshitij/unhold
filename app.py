"""Application factory.

Two API surfaces in one process, deliberately separated:

* ``/api/cms/v1`` - the credit management system. Ledger, limits, billing, fees,
  loans, block codes, delinquency. Has no concept of a conversation or a ticket.
* ``/api/crm/v1`` - the relationship layer: support context and service requests.
  This is where the agent engine attaches; it consumes CMS APIs rather than
  reaching into CMS tables.

The console under ``/console`` is a static client of these two APIs only. There is
no server-rendered business state anywhere.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from cms.api import (r_accounts, r_admin, r_billing, r_blockcodes, r_care, r_config,
                     r_customers, r_catalogue, r_consumer, r_consumer_actions, r_consumer_calls,
                     r_delinquency, r_disputes, r_evals, r_fees,
                     r_jobs, r_actions, r_ledger, r_loans, r_offers, r_operations, r_prompts, r_search,
                     r_collections_voice, r_offer_voice, r_voice,
                     r_simulator, r_telephony, r_unhold, r_vkyc, r_workbench)
from cms.core.config import BASE_DIR, settings
from cms.core.db import init_db
from cms.core.errors import ApiError
from crm.api import router as crm_router

logger = logging.getLogger(__name__)

# Mask card numbers, account numbers, mobiles, e-mails and birth dates in every log
# record from here on, whatever logger emits it (including tracebacks).
from cms.core.pii import install_log_masking  # noqa: E402

install_log_masking()

TAGS_METADATA = [
    {"name": "Customer Management", "description": "Relationships and per-program customers."},
    {"name": "Authorisation", "description": "Spend requests. Places a hold; posts nothing."},
    {"name": "Settlement", "description": "Settlement of an authorisation. This is where the ledger moves."},
    {"name": "Waivers", "description": "Fee, charge and EMI interest waivers, gated by program policy."},
    {"name": "Account Management", "description": "Lifecycle, closure readiness, account 360."},
    {"name": "Limit Management", "description": "Allocation, holds, consumption, over-limit."},
    {"name": "Transaction Management", "description": "Append-only ledger, authorise/settle/reverse."},
    {"name": "Bill Management", "description": "Statements, minimum due, repayments, ageing."},
    {"name": "Fee and Charges Management", "description": "Programme-configured fees, GST, waivers."},
    {"name": "EMI and Loan Management", "description": "Quotes, conversions, schedules, foreclosure."},
    {"name": "Block Code Management", "description": "Function matrices, application, effective restrictions."},
    {"name": "Delinquency Management", "description": "DPD ageing, buckets, NPA staging."},
    {"name": "Configuration", "description": "Programmes, fee definitions, versioned policies."},
    {"name": "Search", "description": "Resolve a numeric id to its record."},
    {"name": "Catalogue", "description": "Query, request and complaint types with their workflow."},
    {"name": "Unhold", "description": "Voice agents, sessions and their footprint."},
    {"name": "Simulator", "description": "Sandbox book driven by the real EOD/SOD batch."},
    {"name": "Teams", "description": "User-defined groups that own the work."},
    {"name": "Queries", "description": "Answer and log every customer question."},
    {"name": "Service Requests", "description": "Catalogue-driven requests and complaints."},
    {"name": "Disputes", "description": "Chargebacks, provisional credits and hold resolution."},
    {"name": "Offers", "description": "Pre-approved offers generated under OFFER policies, and their calls."},
    {"name": "Batch - End of Day", "description": "EOD and SOD job runs, sequences and day types."},
    {"name": "Operations", "description": "Idempotent operation read-back."},
    {"name": "CRM - Service Requests", "description": "Support workspace and request queue."},
    {"name": "Workbench", "description": "Home, collections, audit trail, statement e-mails, rewards, disputes register."},
]

_BOOTSTRAP_STATE: dict = {"status": "idle", "result": None, "error": None}


@asynccontextmanager
async def lifespan(_: FastAPI):
    import asyncio

    if settings.environment not in ("local", "test"):
        if not settings.actor_secret:
            raise RuntimeError(
                "CMS_ACTOR_SECRET must be configured in non-local environments"
            )
        if not settings.enforce_rbac:
            raise RuntimeError(
                "CMS_ENFORCE_RBAC=1 must be enabled in non-local environments"
            )
    init_db()
    seed_task = None
    if settings.auto_seed:
        from cms.bootstrap import ensure_seeded

        async def _bg_seed() -> None:
            _BOOTSTRAP_STATE["status"] = "in_progress"
            try:
                res = await asyncio.to_thread(ensure_seeded)
                _BOOTSTRAP_STATE["status"] = "complete"
                _BOOTSTRAP_STATE["result"] = res
            except Exception as exc:  # pragma: no cover - runtime safety
                logger.exception("Background bootstrap seeding failed")
                _BOOTSTRAP_STATE["status"] = "error"
                _BOOTSTRAP_STATE["error"] = f"{type(exc).__name__}: {exc}"

        # Run seeding asynchronously so Cloud Run binds PORT=8080 immediately
        # and passes startup health checks while Postgres populates.
        seed_task = asyncio.create_task(_bg_seed())
    else:
        _BOOTSTRAP_STATE["status"] = "skipped"
    try:
        yield
    finally:
        if seed_task and not seed_task.done():
            seed_task.cancel()


PUBLIC_PATHS = ("/health", "/console", "/docs", "/openapi.json", "/redoc")


async def _auth_middleware(request, call_next):
    """Verify the caller once, for every API route.

    Authentication is global so a new endpoint cannot accidentally ship without
    it; authorisation (which module/feature) stays per route.
    """
    path = request.scope.get("path", "")
    if path.startswith("/api"):
        from cms.core import security

        try:
            actor = security.authenticate(
                x_actor=request.headers.get("X-Actor"),
                x_actor_signature=request.headers.get("X-Actor-Signature"))
            if security.settings.enforce_rbac:
                _authorise(request.method, path, actor)
        except ApiError as exc:
            # Exception handlers do not run for middleware, so answer here.
            return JSONResponse(status_code=exc.status_code, content=exc.to_dict())
    return await call_next(request)


def _authorise(method: str, path: str, actor: str) -> None:
    """Enforce server-side RBAC when CMS_ENFORCE_RBAC=1.

    - Public health/webhooks and self-access lookup (`GET /admin/access/{actor}`) are allowed.
    - A user with NO role or an empty role (zero enabled permissions) is refused on
      EVERY other read and write endpoint.
    - Every write needs a matching permission in `cms.core.permissions`; guarded reads
      check `read_rule_for`.
    """
    from cms.core import permissions as perms
    from cms.core.db import SessionLocal
    from cms.core.security import Forbidden, permissions_for

    api_path = path[len("/api"):]
    # The consumer app has its own authentication (a signed token bound to one
    # customer) and its own ownership checks; the operator RBAC map does not apply.
    if api_path.startswith("/app/"):
        return
    if perms.is_public_or_self_access(method, api_path, actor):
        return

    try:
        pairs = perms.rule_for(method, api_path)
    except perms.Unmapped:
        logger.warning("no permission rule for %s %s; refusing", method, path)
        raise Forbidden("This action is not available to any role yet",
                        details={"method": method, "path": path}) from None

    session = SessionLocal()
    try:
        granted = permissions_for(session, actor)
        session.commit()
    finally:
        session.close()

    if not perms.has_any_permission(granted):
        raise Forbidden(
            "Your account has no role or permissions assigned",
            details={"actor": actor, "method": method, "path": path},
        )

    if pairs:
        if not perms.allowed(granted, pairs):
            raise Forbidden("Your role does not allow this action",
                            details={"actor": actor,
                                     "needs_any_of": [f"{m}.{f}" for m, f in pairs]})
    elif method.upper() == "GET":
        read_pairs = perms.read_rule_for(api_path)
        if read_pairs and not perms.allowed(granted, read_pairs):
            raise Forbidden("Your role does not allow viewing this resource",
                            details={"actor": actor,
                                     "needs_any_of": [f"{m}.{f}" for m, f in read_pairs]})


async def _alias_middleware(request, call_next):
    """Accept a numeric id anywhere a canonical id would go."""
    if request.method in ("GET", "POST", "PATCH", "PUT", "DELETE"):
        path = request.scope.get("path", "")
        if path.startswith("/api/") and any(part.isdigit() for part in path.split("/")):
            from cms.api.aliasing import rewrite
            from cms.core.db import SessionLocal

            session = SessionLocal()
            try:
                rewritten = rewrite(path, session)
            except Exception:  # a lookup failure must not fail the request
                logger.exception("alias rewrite failed for %s; using the path as given",
                                 path)
                rewritten = None
            finally:
                session.close()
            if rewritten:
                request.scope["path"] = rewritten
                request.scope["raw_path"] = rewritten.encode()
    return await call_next(request)


app = FastAPI(
    lifespan=lifespan,
    title=settings.app_name,
    version="2.0.0",
    description=(
        "Unhold — API-first credit management system for card, loan, and "
        "credit-line-on-UPI programmes.\n\n"
        "**Money on the wire is integer paise** with a `_paise` suffix. "
        "**Mutations accept an `Idempotency-Key`** and return an `operation_id`; "
        "`GET /operations/{id}` reads back what actually happened."
    ),
    openapi_tags=TAGS_METADATA,
    docs_url="/docs" if settings.expose_docs else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.expose_docs else None,
)

app.middleware("http")(_auth_middleware)
app.middleware("http")(_alias_middleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content=exc.to_dict())


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Malformed input gets the same error shape as every other refusal."""
    fields = []
    for err in exc.errors():
        loc = [str(p) for p in err.get("loc", ()) if p not in ("body", "query", "path")]
        fields.append({"field": ".".join(loc) or "body", "message": err.get("msg", "invalid")})
    first = fields[0] if fields else {"field": "body", "message": "invalid request"}
    message = (f"{first['field'].replace('_', ' ')}: {first['message']}"
               if first["field"] != "body" else "The request body is missing or not valid JSON")
    return JSONResponse(status_code=422, content={"error": {
        "code": "VALIDATION_FAILED", "message": message, "details": {"fields": fields}}})


@app.get("/health", tags=["Operations"], summary="Liveness and build info")
def health():
    return {
        "status": "ok",
        "app": settings.app_name,
        "version": "1.0.0",
        "environment": settings.environment,
        "currency": settings.default_currency,
        "bootstrap": _BOOTSTRAP_STATE,
    }


for module in (r_customers, r_accounts, r_care, r_admin, r_ledger, r_billing, r_fees, r_loans,
               r_blockcodes, r_delinquency, r_config, r_jobs, r_disputes,
               r_actions, r_catalogue, r_search, r_simulator, r_telephony, r_unhold, r_prompts, r_evals,
               r_workbench, r_offers, r_operations, r_collections_voice, r_offer_voice, r_voice):
    app.include_router(module.router, prefix=settings.api_prefix)
app.include_router(r_vkyc.console_router, prefix=settings.api_prefix)

# The consumer app has its own namespace and its own authentication model; it must
# not inherit the operator API's prefix or session handling.
app.include_router(r_consumer.router, prefix="/api")
app.include_router(r_consumer_actions.router, prefix="/api")
app.include_router(r_consumer_calls.router, prefix="/api")
app.include_router(r_vkyc.consumer_router, prefix="/api")

app.include_router(crm_router, prefix="/api")

WEB_DIR = BASE_DIR / "crm" / "web"
if WEB_DIR.exists():
    app.mount("/console", StaticFiles(directory=WEB_DIR, html=True), name="console")

APP_DIR = BASE_DIR / "consumer"
if APP_DIR.exists():
    app.mount("/app", StaticFiles(directory=APP_DIR, html=True), name="app")


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse(url="/console/")
