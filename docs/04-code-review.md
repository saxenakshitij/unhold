# Code review — Unhold CMS

Reviewed: `cms/` (services, API, domain, core), `crm/` (API and console), `app.py`.
Method: manual reading plus static analysis (`ruff` with E/F/W/B/S/C4/SIM/RET/ARG/PL),
the test suite (244 tests), `cms.verify`, and live API checks.

Severity: **C**ritical (data loss, auth bypass, runtime crash) · **H**igh (wrong
money, silent failure, privilege escalation) · **M**edium (maintainability,
performance, duplicated logic) · **L**ow (style).

## Critical — fixed

| # | Finding | Fix |
|---|---|---|
| C1 | **No authentication.** Any caller could claim any identity with `X-Actor`; the console's actor picker was the only "auth". | `cms/core/security.py`: optional HMAC-SHA256 actor signature (`CMS_ACTOR_SECRET`), enforced globally by middleware on every `/api` route. Unset = local demo mode. |
| C2 | **Unknown actor received admin permissions.** `RbacService.get_by_code` returned `_all_perms(True)` for a code it had never seen, so a typo was a superuser. | Unknown actor now resolves to `role=None` and all modules disabled. |
| C3 | **Admin endpoints unauthenticated.** `PUT /admin/access/{user}` and every other admin mutation could be called by anyone — trivial privilege escalation. | Every admin write route now depends on `require_module("admin")`, enforced server-side when `CMS_ENFORCE_RBAC=1`. |
| C4 | **`NameError` in seeding.** `cms/seed.py` annotated a return as `LedgerEntry` without importing it, crashing any code path that imported the module under `from __future__ import annotations` evaluation. | Imported; `ruff` clean. |

## High — fixed

| # | Finding | Fix |
|---|---|---|
| H1 | **CORS wildcard and docs always on.** `allow_origins=["*"]`, `/docs` exposed unconditionally. | Origins come from `CMS_ALLOWED_ORIGINS` (default: the local UI); docs follow `CMS_EXPOSE_DOCS`. |
| H2 | **Silent job failures.** Three accrual/liquidation handlers used `except Exception: continue`, so a broken policy or calendar silently skipped accounts with no trace. | Catch `NotFound` / `Conflict` only, and log at debug with the account and program. |
| H3 | **Duplicate keys in the loan policy literal.** `min_tenure_months` / `max_tenure_months` appeared twice; Python silently kept the last. | De-duplicated; the ladder supplies the bounds. |
| H4 | **Unvalidated payloads.** UPI issue/update accepted a raw `dict`, so any key type reached the service. | Typed `UpiIssue` / `UpiStatus` models with patterns and length limits. |
| H5 | **Middleware could take the API down.** The numeric-alias lookup opened a session with no error handling; a DB hiccup failed the request. | Fail open: log and use the path as given. |
| H6 | **Calendar-dependent tests.** `cycle_date(60)` and `cycle_date(30)` could resolve to the same date early in a month, making the suite pass or fail by date. | The multicycle test picks three distinct published dates explicitly. |

## Medium — fixed

| # | Finding | Fix |
|---|---|---|
| M1 | **N+1 queries** on the apportionment groups (a `Bill` per row), recent accounts (account + customer per row) and Unhold agents (two queries per agent). | Batched into set-based loads. |
| M2 | **Broad `except Exception`** in the card/account unblock endpoints swallowed programming errors as "permanent block kept". | Catch `PolicyDenied` only. |
| M3 | **106 unused imports and dead code.** | `ruff --fix`, suite green. |
| M4 | **Duplicated lookup tables**: `r_search` kept its own copy of the alias map, so the two could drift (and did, when `transactions` was missing). | One table in `aliasing.ALIASES`, carrying the canonical kind; search derives from it. |
| M6 | **Partial admin updates wiped membership.** `PUT /admin/users/{id}` and `/admin/teams/{id}` passed optional fields straight through, so a name-only edit set `team_id`/`role_id` to null (data loss). | Update routes now pass the service's `...` sentinel unless the field was explicitly present in the request (`model_fields_set`); regression test added. |
| M5 | **Missing indexes** for the new transaction filters (`value_date`, `is_billed`, `merchant_name`). | Composite indexes on `ledger_entry`. |

## Medium — open (not fixed in this pass)

| # | Finding | Why it is still open |
|---|---|---|
| O1 | **No per-actor data scoping (IDOR).** An authenticated agent can read any account by id. | Needs an entitlement model (team → portfolio). The RBAC layer gates *modules*, not *records*. |
| O2 | **`crm/web/app.js` is a 5.9k-line monolith** with repeated render/edit patterns and two handler registrations for the same event (this caused a real bug in the apportionment toggle). | Needs a build step and component split; too large for this pass. |
| O3 | **Sync SQLite in the API process.** Fine for a demo, but one writer and no pooling will not carry production load. | Requires a migration to Postgres plus async or a worker split. |
| O4 | **Double commit** (`run_operation` commits, then `get_session` commits again). Harmless today; it hides the real transaction boundary. | Should collapse to a single commit point. |
| O5 | **No rate limiting or request size caps.** | Needs a gateway or middleware policy. |
| O6 | **Money and policy JSON live in the same database**; a bad policy write is only bounded by validation. | Consider draft/approval workflow with diffs, which the policy versioning already half-supports. |

## What the six lenses said

**Reliability** — idempotency (`Idempotency-Key` + operation read-back) and the
balanced-voucher invariant are genuinely strong: every test run ends with
`cms.verify` proving vouchers balance and the due sum equals outstanding. The weak
spot was silence: swallowed job exceptions and a seed-time `NameError`. Both fixed.

**Maintainability** — the Python side is disciplined (services own rules, routers
stay thin, domain tables are declarative). The console is the exception: one file,
duplicated handlers, no build step. The two-handler bug that broke the apportionment
toggle is the cost of that.

**Abstraction** — authorisation (holds) vs settlement (ledger) is the right seam and
is enforced everywhere. Policy evaluation is one engine with a closed operator set.
The leak is `r_search` duplicating the alias table, now removed.

**Reusability** — the block-code primitive is reused by simulator actions, Account
360 actions and delinquency staging; the same block with different entry points.
The apportionment view was duplicated and has been consolidated.

**Scalability** — set-based fixes landed for the worst N+1s. Structurally the limits
are SQLite (single writer) and synchronous request handling; both are deployment
decisions, not code defects.

**Security** — the big three were real: unauthenticated API, admin escalation, and
unknown-actor-is-admin. All three are now closed behind one middleware and one
guard. Remaining risk is record-level authorization (O1), which no amount of
middleware fixes without an entitlement model.
