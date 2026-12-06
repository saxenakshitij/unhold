"""Permissible Service Request Policy evaluation framework.

Evaluates program-scoped permissible policies for service requests such as:
- FEE_WAIVER (attached to each individual fee/charge policy)
- INTEREST_WAIVER (EMI interest waiver)
- LIMIT_INCREASE (Credit limit increase)
- SUPPLEMENTARY_CARD (Supplementary card)
- ADDON_CARD (Add-on card)
- ONE_TIME_SETTLEMENT (One-time settlement)

Each policy defines:
1. Gating criteria (current delinquency, min transactions per billing cycle,
   min spend value per billing cycle, max historic DPD, restrictive block codes).
2. Resolution routing: for numeric policies, configurable slabs that either
   AUTO_RESOLVE (STP) or REQUIRE_APPROVAL with a specific team (NSTP), or DENY.
   For non-numeric policies, a default_action + default_approval_team.

Voice agents look up this evaluation before attempting to log a request.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cms.core import clock
from cms.core.config import settings
from cms.core.errors import NotFound, PolicyDenied
from cms.domain.enums import PolicyCategory
from cms.models import (Account, BlockCode, BucketBalance, BucketBalanceAudit,
                        Delinquency, FeeCharge, LedgerEntry, Policy)
from cms.services.blockcodes import BlockCodeService
from cms.services.policy import PolicyEngine


def _inr(paise: int, currency: str | None = None) -> str:
    ccy = currency or settings.default_currency
    return f"{ccy} {paise / 100:,.2f}"


#: Every eligibility check a SERVICE_REQUEST policy can carry. The console renders
#: one section from this list and the agent brief describes each one in words, so
#: a new check is added here once.
#: Request types that may only run when the program has an active policy for them,
#: on every channel (console, API and agents). Without one they are refused.
POLICY_REQUIRED_CODES = frozenset({"LOAN_CONVERSION", "LOAN_FORECLOSURE"})
#: Real-time card protection: never held up by a policy lookup.
POLICY_FREE_CODES = frozenset({"CARD_BLOCK", "CARD_UNBLOCK", "TEMP_CARD_BLOCK_UNBLOCK",
                               "PERM_CARD_BLOCK_UNBLOCK"})

ELIGIBILITY_CHECKS: list[dict[str, Any]] = [
    {"key": "disallow_current_delinquency", "type": "bool",
     "label": "Not currently overdue",
     "agent": "the account is not overdue today (0 days past due)"},
    {"key": "max_historic_dpd", "type": "int", "unit": "days",
     "label": "Worst days past due ever, at most",
     "agent": "the account has never been more than {v} days past due"},
    {"key": "require_all_previous_bills_total_paid", "type": "bool",
     "label": "All previous bills paid in full (TOTAL_PAID)",
     "agent": "every previous statement on the account has been paid in full (TOTAL_PAID)"},
    {"key": "min_cycle_txn_count", "type": "int", "unit": "transactions",
     "label": "Transactions this billing cycle, at least",
     "agent": "the customer has made at least {v} purchases this billing cycle"},
    {"key": "min_cycle_txn_value_paise", "type": "paise",
     "label": "Spend this billing cycle, at least",
     "agent": "the customer has spent at least {inr} this billing cycle"},
    {"key": "min_account_age_days", "type": "int", "unit": "days",
     "label": "Account age, at least",
     "agent": "the account has been open for at least {v} days"},
    {"key": "max_utilisation_pct", "type": "int", "unit": "%",
     "label": "Limit utilisation, at most",
     "agent": "no more than {v}% of the credit limit is in use"},
    {"key": "disallow_restrictive_block_code", "type": "bool",
     "label": "No restrictive block code",
     "agent": "no block code restricting the account is active{allowed}"},
    {"key": "allowed_block_codes", "type": "list",
     "label": "Block codes that do not count as restrictive", "hidden_in_brief": True},
    {"key": "disallow_open_duplicate", "type": "bool",
     "label": "No open request of the same type",
     "agent": "there is no open request of this type already"},
    {"key": "cooldown_days", "type": "int", "unit": "days",
     "label": "Days since the last completed request of this type, at least",
     "agent": "at least {v} days have passed since the last completed request of this type"},
    {"key": "max_requests_count", "type": "int", "unit": "requests",
     "label": "Requests of this type in the window, at most",
     "agent": "the customer has raised fewer than {v} requests of this type in the last {window} days"},
    {"key": "max_amount_in_window_paise", "type": "paise",
     "label": "Total amount requested in the window, at most",
     "agent": "the total amount requested in the last {window} days stays within {inr}"},
    {"key": "request_window_days", "type": "int", "unit": "days",
     "label": "Window for request and amount caps", "hidden_in_brief": True},
]
_CHECK_KEYS = {c["key"] for c in ELIGIBILITY_CHECKS}

_AMOUNT_PARAM_KEYS = ("amount_paise", "requested_paise", "waiver_amount_paise",
                      "requested_limit_paise", "settlement_amount_paise")


def upgrade_path(session: Session, program_id: str) -> list[dict]:
    """The program's card variant ladder, read from its CARD_UPGRADE policy."""
    policy = PolicyEngine(session).service_request_policy(program_id, "CARD_UPGRADE")
    path = ((policy.rules or {}).get("upgrade_path") if policy else None) or []
    return [v for v in path if isinstance(v, dict) and v.get("variant")]


class ServiceRequestPolicyService:
    def __init__(self, session: Session):
        self.session = session
        self.policies = PolicyEngine(session)
        self.block_codes = BlockCodeService(session)

    # -- live account facts ------------------------------------------------
    def _cycle_window_start(self, program_id: str, as_of: date) -> date:
        cal = self.policies.optional(
            program_id, "BILLING_CYCLE", category=PolicyCategory.BILLING_CYCLE.value
        )
        if cal and isinstance(cal.rules, dict):
            raw_dates = cal.rules.get("cycle_dates") or []
            past = []
            for d in raw_dates:
                try:
                    dt = date.fromisoformat(str(d))
                    if dt <= as_of:
                        past.append(dt)
                except ValueError:
                    continue
            if past:
                # Use the most recent cycle boundary, ensuring at least a 30-day
                # lookback if today happens to be right on the cycle boundary.
                latest = max(past)
                if (as_of - latest).days < 1 and len(past) >= 2:
                    return sorted(past)[-2]
                return latest
        return as_of - timedelta(days=30)

    def account_facts(self, account: Account, *, as_of: date | None = None) -> dict[str, Any]:
        today = as_of or clock.today()
        delinq = self.session.scalar(
            select(Delinquency).where(Delinquency.account_id == account.account_id)
        )
        current_dpd = int(delinq.dpd) if delinq else 0
        delinq_status = delinq.delinquency_status if delinq else "CURRENT"
        is_currently_delinquent = (
            current_dpd > 0
            or account.account_lifecycle in ("DELINQUENT", "NPA", "CHARGE_OFF", "WRITE_OFF")
            or delinq_status not in ("CURRENT", None, "")
        )

        # Historic max delinquent DPD across current delinquency, bucket balances, and audit log.
        # Days within the program's grace period (dpd <= grace_days) are NOT delinquency.
        from cms.models import Program
        prog = self.session.get(Program, account.program_id)
        grace_days = int(prog.grace_days or 0) if prog else 0

        max_audit_dpd = self.session.scalar(
            select(func.coalesce(func.max(BucketBalanceAudit.dpd), 0)).where(
                BucketBalanceAudit.account_id == account.account_id
            )
        ) or 0
        max_bucket_dpd = self.session.scalar(
            select(func.coalesce(func.max(BucketBalance.max_dpd), 0)).where(
                BucketBalance.account_id == account.account_id
            )
        ) or 0
        raw_max_dpd = max(current_dpd, int(max_audit_dpd), int(max_bucket_dpd))
        max_historic_dpd = raw_max_dpd if raw_max_dpd > grace_days else 0

        # Billing-cycle spend transactions (count & value)
        cycle_start = self._cycle_window_start(account.program_id, today)
        spend_rows = list(
            self.session.scalars(
                select(LedgerEntry).where(
                    LedgerEntry.account_id == account.account_id,
                    LedgerEntry.ledger_code.in_(["PRINCIPAL", "CASH_PRINCIPAL"]),
                    LedgerEntry.entry_direction == "D",
                    LedgerEntry.reversal_of.is_(None),
                    LedgerEntry.transaction_date >= cycle_start,
                    LedgerEntry.transaction_date <= today,
                )
            )
        )
        cycle_txn_count = len(spend_rows)
        cycle_txn_value_paise = sum(int(r.transaction_amount_paise or 0) for r in spend_rows)

        # Active block codes & restrictiveness
        eff = self.block_codes.effective(account.account_id)
        applied_rows = eff.get("applied") or []
        active_aliases = [a["alias"] for a in applied_rows if a.get("alias")]
        restrictive_aliases: list[str] = []
        if active_aliases:
            defs = {
                bc.block_code_alias_name: bc
                for bc in self.session.scalars(
                    select(BlockCode).where(
                        BlockCode.program_id == account.program_id,
                        BlockCode.block_code_alias_name.in_(active_aliases),
                    )
                )
            }
            for alias in active_aliases:
                bc = defs.get(alias)
                matrix = (bc.block_code_function_matrix or {}) if bc else {}
                if any(not bool(v) for v in matrix.values()):
                    restrictive_aliases.append(alias)

        from cms.models import AccountLimits, Bill, Product

        prod = self.session.get(Product, prog.product_id) if prog else None
        product_type = prod.product_type if prod else None

        all_bills = list(self.session.scalars(
            select(Bill).where(Bill.account_id == account.account_id)
        ))
        # Only count previous (past-due) bills; a newly generated current bill whose
        # payment_due_date has not passed yet is not an unpaid previous bill.
        unpaid_bills = [
            b for b in all_bills
            if b.payment_due_date < today
            and b.bill_status not in ("TOTAL_PAID", "OVERDUE_TOTAL_PAID")
            and int(b.amount_paid_paise or 0) < int(b.total_amount_due_paise or 0)
        ]

        limits = self.session.scalar(
            select(AccountLimits).where(AccountLimits.account_id == account.account_id))
        allocated = int(limits.account_allocated_limit or 0) if limits else 0
        used = int(limits.account_used_limit or 0) if limits else 0
        utilisation_pct = round(used * 100 / allocated, 1) if allocated else 0.0
        age_days = (today - account.account_open_date).days if account.account_open_date else 0

        return {
            "account_age_days": age_days,
            "utilisation_pct": utilisation_pct,
            "account_id": account.account_id,
            "program_id": account.program_id,
            "product_type": product_type,
            "account_status": account.account_status,
            "account_lifecycle": account.account_lifecycle,
            "current_dpd": current_dpd,
            "delinquency_status": delinq_status,
            "is_currently_delinquent": is_currently_delinquent,
            "max_historic_dpd": max_historic_dpd,
            "all_previous_bills_total_paid": len(unpaid_bills) == 0,
            "unpaid_bill_count": len(unpaid_bills),
            "total_bill_count": len(all_bills),
            "cycle_window_start": cycle_start.isoformat(),
            "cycle_txn_count": cycle_txn_count,
            "cycle_txn_value_paise": cycle_txn_value_paise,
            "active_block_codes": active_aliases,
            "active_restrictive_block_codes": restrictive_aliases,
            "has_restrictive_block_code": len(restrictive_aliases) > 0,
            "restricted_actions": eff.get("restricted_actions") or [],
        }

    def _history_checks(self, account: Account, sr_code: str, gating: dict,
                        facts: dict, requested_amount_paise: int | None
                        ) -> tuple[list[dict], list[str]]:
        """Account age, utilisation and the customer's own request history."""
        from cms.models import ServiceRequest

        checks: list[dict] = []
        failures: list[str] = []

        def add(key: str, label: str, required: str, actual: str, passed: bool, reason: str):
            checks.append({"criterion": key, "label": label, "required": required,
                           "actual": actual, "passed": passed, "reason": reason})
            if not passed:
                failures.append(reason)

        if gating.get("min_account_age_days"):
            need = int(gating["min_account_age_days"])
            have = int(facts["account_age_days"])
            add("min_account_age_days", "Account age", f">= {need} days", f"{have} days",
                have >= need,
                f"Account is {have} days old" + ("" if have >= need else f"; needs {need}"))
        if gating.get("max_utilisation_pct") is not None and gating.get("max_utilisation_pct") != "":
            cap = float(gating["max_utilisation_pct"])
            have = float(facts["utilisation_pct"])
            add("max_utilisation_pct", "Limit utilisation", f"<= {cap:g}%", f"{have:g}%",
                have <= cap,
                f"Utilisation {have:g}%" + ("" if have <= cap else f" is above {cap:g}%"))

        wants_history = any(gating.get(k) for k in (
            "disallow_open_duplicate", "cooldown_days", "max_requests_count",
            "max_amount_in_window_paise"))
        if not wants_history:
            return checks, failures
        rows = list(self.session.scalars(select(ServiceRequest).where(
            ServiceRequest.account_id == account.account_id,
            ServiceRequest.catalogue_code == sr_code)))
        now = clock.today()

        def created(r):
            return r.created_at.date() if r.created_at else now

        if gating.get("disallow_open_duplicate"):
            open_rows = [r for r in rows if r.service_request_status in
                         ("OPEN", "PENDING_APPROVAL", "IN_PROGRESS", "PENDING_CUSTOMER")]
            add("disallow_open_duplicate", "No open request of this type", "none open",
                f"{len(open_rows)} open", not open_rows,
                "No open request of this type" if not open_rows else
                f"Request {open_rows[0].request_number or open_rows[0].service_request_id} "
                "of this type is still open")
        if gating.get("cooldown_days"):
            days = int(gating["cooldown_days"])
            done = sorted((r.resolved_at.date() for r in rows
                           if r.service_request_status == "RESOLVED" and r.resolved_at),
                          reverse=True)
            since = (now - done[0]).days if done else None
            ok = since is None or since >= days
            add("cooldown_days", "Cooling-off period", f">= {days} days since last",
                "never" if since is None else f"{since} days ago", ok,
                "No earlier completed request" if since is None else
                (f"Last completed {since} days ago" + ("" if ok else f"; wait {days - since} more days")))
        window = int(gating.get("request_window_days") or 30)
        recent = [r for r in rows if (now - created(r)).days < window
                  and r.service_request_status not in ("REJECTED", "CANCELLED")]
        if gating.get("max_requests_count"):
            cap = int(gating["max_requests_count"])
            add("max_requests_count", "Request frequency", f"< {cap} in {window} days",
                f"{len(recent)} in {window} days", len(recent) < cap,
                f"{len(recent)} requests of this type in the last {window} days"
                + ("" if len(recent) < cap else f"; the limit is {cap}"))
        if gating.get("max_amount_in_window_paise"):
            cap = int(gating["max_amount_in_window_paise"])
            used = 0
            for r in recent:
                p = r.parameters or {}
                used += next((int(p[k]) for k in _AMOUNT_PARAM_KEYS if p.get(k)), 0)
            total = used + int(requested_amount_paise or 0)
            add("max_amount_in_window_paise", "Amount cap in window",
                f"<= {_inr(cap)} in {window} days", f"{_inr(total)} incl. this request",
                total <= cap,
                f"{_inr(total)} requested in {window} days"
                + ("" if total <= cap else f" exceeds {_inr(cap)}"))
        return checks, failures

    # -- policy resolution & evaluation ------------------------------------
    def list_for_program(self, program_id: str) -> list[Policy]:
        return self.policies.with_category(program_id, PolicyCategory.SERVICE_REQUEST.value)

    def resolve_policy(
        self,
        account: Account,
        service_request_code: str,
        *,
        fee_policy_code: str | None = None,
        fee_charge_id: str | None = None,
    ) -> tuple[Policy | None, str | None]:
        sr_code = service_request_code.upper()
        resolved_fee_code = fee_policy_code.upper() if fee_policy_code else None
        if sr_code == "FEE_WAIVER" and not resolved_fee_code and fee_charge_id:
            fc = self.session.get(FeeCharge, fee_charge_id)
            if fc and fc.account_id == account.account_id:
                resolved_fee_code = fc.policy_code
        policy = self.policies.service_request_policy(
            account.program_id, sr_code, fee_policy_code=resolved_fee_code
        )
        return policy, resolved_fee_code

    def gating_checks(self, account: Account, sr_code: str, gating: dict, facts: dict,
                      requested_amount_paise: int | None = None
                      ) -> tuple[list[dict[str, Any]], list[str]]:
        """Run every configured eligibility check. Shared by requests and offers."""
        checks: list[dict[str, Any]] = []
        failures: list[str] = []

        # 1. Current delinquency gate
        if gating.get("disallow_current_delinquency"):
            passed = not facts["is_currently_delinquent"]
            reason = (
                "Account is current (0 DPD)"
                if passed
                else f"Account is currently delinquent (DPD {facts['current_dpd']}, lifecycle {facts['account_lifecycle']})"
            )
            checks.append({
                "criterion": "disallow_current_delinquency",
                "label": "No Current Delinquency",
                "required": "Account must not be currently delinquent",
                "actual": f"DPD {facts['current_dpd']} ({facts['delinquency_status']})",
                "passed": passed,
                "reason": reason,
            })
            if not passed:
                failures.append(reason)

        is_term_loan = facts.get("product_type") == "PERSONAL_LOAN"

        # 2. Minimum transactions per billing cycle (card/line products only)
        min_cnt = gating.get("min_cycle_txn_count")
        if not is_term_loan and min_cnt is not None and int(min_cnt) > 0:
            req_cnt = int(min_cnt)
            act_cnt = int(facts["cycle_txn_count"])
            passed = act_cnt >= req_cnt
            reason = (
                f"{act_cnt} cycle transactions meets minimum {req_cnt}"
                if passed
                else f"Only {act_cnt} transactions in current billing cycle; requires at least {req_cnt}"
            )
            checks.append({
                "criterion": "min_cycle_txn_count",
                "label": "Minimum Cycle Transaction Count",
                "required": f">= {req_cnt} transactions / cycle",
                "actual": f"{act_cnt} transactions",
                "passed": passed,
                "reason": reason,
            })
            if not passed:
                failures.append(reason)

        # 3. Minimum spend value per billing cycle (card/line products only)
        min_val = gating.get("min_cycle_txn_value_paise")
        if not is_term_loan and min_val is not None and int(min_val) > 0:
            req_val = int(min_val)
            act_val = int(facts["cycle_txn_value_paise"])
            passed = act_val >= req_val
            reason = (
                f"Cycle spend {_inr(act_val)} meets minimum {_inr(req_val)}"
                if passed
                else f"Cycle spend {_inr(act_val)} is below required minimum {_inr(req_val)}"
            )
            checks.append({
                "criterion": "min_cycle_txn_value_paise",
                "label": "Minimum Cycle Spend Value",
                "required": f">= {_inr(req_val)} / cycle",
                "actual": _inr(act_val),
                "passed": passed,
                "reason": reason,
            })
            if not passed:
                failures.append(reason)

        # 4. Maximum historic DPD
        max_dpd = gating.get("max_historic_dpd")
        if max_dpd is not None:
            req_dpd = int(max_dpd)
            act_dpd = int(facts["max_historic_dpd"])
            passed = act_dpd <= req_dpd
            reason = (
                f"Historic max DPD {act_dpd} is within allowed <= {req_dpd} days"
                if passed
                else f"Historic max DPD {act_dpd} exceeds allowed threshold of {req_dpd} days"
            )
            checks.append({
                "criterion": "max_historic_dpd",
                "label": "Maximum Historic DPD",
                "required": f"<= {req_dpd} DPD",
                "actual": f"{act_dpd} DPD",
                "passed": passed,
                "reason": reason,
            })
            if not passed:
                failures.append(reason)

        # 4b. All previous bills paid in full (TOTAL_PAID)
        if gating.get("require_all_previous_bills_total_paid"):
            unpaid_cnt = int(facts.get("unpaid_bill_count", 0))
            passed = bool(facts.get("all_previous_bills_total_paid", True))
            reason = (
                "All previous bills are paid in full (TOTAL_PAID)"
                if passed
                else f"{unpaid_cnt} previous bill(s) are not paid in full (TOTAL_PAID required)"
            )
            checks.append({
                "criterion": "require_all_previous_bills_total_paid",
                "label": "All Previous Bills Total Paid",
                "required": "All previous bills TOTAL_PAID",
                "actual": "All TOTAL_PAID" if passed else f"{unpaid_cnt} unpaid/partial bill(s)",
                "passed": passed,
                "reason": reason,
            })
            if not passed:
                failures.append(reason)

        # 5. Restrictive block code gate
        if gating.get("disallow_restrictive_block_code"):
            allowed = {str(x).upper() for x in (gating.get("allowed_block_codes") or [])}
            blocking = [
                c for c in facts["active_restrictive_block_codes"]
                if c.upper() not in allowed
            ]
            passed = len(blocking) == 0
            reason = (
                "No restrictive block codes active"
                if passed
                else f"Restrictive block code(s) active: {', '.join(blocking)}"
            )
            checks.append({
                "criterion": "disallow_restrictive_block_code",
                "label": "No Restrictive Block Code",
                "required": "No active restrictive block code",
                "actual": ", ".join(blocking) if blocking else "None",
                "passed": passed,
                "reason": reason,
            })
            if not passed:
                failures.append(reason)

        checks_extra, failures_extra = self._history_checks(account, sr_code, gating, facts,
                                                            requested_amount_paise)
        checks.extend(checks_extra)
        failures.extend(failures_extra)
        return checks, failures

    def evaluate(
        self,
        account_id: str,
        service_request_code: str,
        *,
        fee_policy_code: str | None = None,
        fee_charge_id: str | None = None,
        requested_amount_paise: int | None = None,
    ) -> dict[str, Any]:
        account = self.session.get(Account, account_id)
        if not account:
            raise NotFound("account not found", details={"account_id": account_id})

        sr_code = service_request_code.upper()
        facts = self.account_facts(account)
        policy, resolved_fee_code = self.resolve_policy(
            account,
            sr_code,
            fee_policy_code=fee_policy_code,
            fee_charge_id=fee_charge_id,
        )

        if not policy:
            detail = (
                f"No permissible policy configured for {sr_code}"
                + (f" attached to fee policy {resolved_fee_code}" if resolved_fee_code else "")
                + " on this program."
            )
            return {
                "permitted": False,
                "decision": "DENIED",
                "reason_code": "POLICY_NOT_CONFIGURED",
                "workflow_type": None,
                "approval_team": None,
                "matched_slab": None,
                "service_request_code": sr_code,
                "attached_fee_policy_code": resolved_fee_code,
                "policy": None,
                "facts": facts,
                "gating_checks": [],
                "failures": [detail],
                "summary": detail,
            }

        rules = policy.rules or {}
        gating = rules.get("gating_criteria") or {}
        checks, failures = self.gating_checks(account, sr_code, gating, facts,
                                              requested_amount_paise)

        policy_meta = {
            "policy_id": policy.policy_id,
            "policy_code": policy.policy_code,
            "policy_name": policy.policy_name,
            "version": policy.policy_version,
            "service_request_code": rules.get("service_request_code"),
            "attached_fee_policy_code": rules.get("attached_fee_policy_code"),
            "is_numeric": bool(rules.get("is_numeric", False)),
            "numeric_metric": rules.get("numeric_metric"),
        }

        if failures:
            return {
                "permitted": False,
                "decision": "DENIED",
                "reason_code": "GATING_CRITERIA_FAILED",
                "workflow_type": None,
                "approval_team": None,
                "matched_slab": None,
                "service_request_code": sr_code,
                "attached_fee_policy_code": resolved_fee_code,
                "policy": policy_meta,
                "facts": facts,
                "gating_checks": checks,
                "failures": failures,
                "summary": f"Not permissible under {policy.policy_name}: " + "; ".join(failures),
            }

        # Gating passed -> evaluate numeric slabs or default non-numeric action
        if bool(rules.get("is_numeric", False)):
            if requested_amount_paise is None or int(requested_amount_paise) <= 0:
                msg = "A positive numeric amount is required to evaluate slabs for this policy."
                return {
                    "permitted": False,
                    "decision": "DENIED",
                    "reason_code": "AMOUNT_REQUIRED",
                    "workflow_type": None,
                    "approval_team": None,
                    "matched_slab": None,
                    "service_request_code": sr_code,
                    "attached_fee_policy_code": resolved_fee_code,
                    "policy": policy_meta,
                    "facts": facts,
                    "gating_checks": checks,
                    "failures": [msg],
                    "summary": msg,
                }

            amt = int(requested_amount_paise)
            matched: dict[str, Any] | None = None
            for slab in rules.get("slabs") or []:
                lo = int(slab.get("min_amount_paise") or 0)
                hi = slab.get("max_amount_paise")
                if amt >= lo and (hi is None or amt <= int(hi)):
                    matched = slab
                    break

            if not matched:
                msg = f"Requested amount {_inr(amt)} falls outside all configured slabs."
                return {
                    "permitted": False,
                    "decision": "DENIED",
                    "reason_code": "OUTSIDE_SLABS",
                    "workflow_type": None,
                    "approval_team": None,
                    "matched_slab": None,
                    "service_request_code": sr_code,
                    "attached_fee_policy_code": resolved_fee_code,
                    "policy": policy_meta,
                    "facts": facts,
                    "gating_checks": checks,
                    "failures": [msg],
                    "summary": msg,
                }

            action = str(matched.get("action") or "DENY").upper()
            if action == "DENY":
                msg = f"Requested amount {_inr(amt)} is denied by policy slab ({matched.get('label') or 'denied slab'})."
                return {
                    "permitted": False,
                    "decision": "DENIED",
                    "reason_code": "SLAB_DENIED",
                    "workflow_type": None,
                    "approval_team": None,
                    "matched_slab": matched,
                    "service_request_code": sr_code,
                    "attached_fee_policy_code": resolved_fee_code,
                    "policy": policy_meta,
                    "facts": facts,
                    "gating_checks": checks,
                    "failures": [msg],
                    "summary": msg,
                }
            if action == "AUTO_RESOLVE":
                return {
                    "permitted": True,
                    "decision": "AUTO_RESOLVE",
                    "reason_code": "SLAB_AUTO_RESOLVE",
                    "workflow_type": "STP",
                    "approval_team": None,
                    "matched_slab": matched,
                    "service_request_code": sr_code,
                    "attached_fee_policy_code": resolved_fee_code,
                    "policy": policy_meta,
                    "facts": facts,
                    "gating_checks": checks,
                    "failures": [],
                    "summary": f"Permissible for automatic resolution (STP) under slab: {matched.get('label') or _inr(amt)}.",
                }
            team = matched.get("approval_team")
            return {
                "permitted": True,
                "decision": "REQUIRE_APPROVAL",
                "reason_code": "SLAB_REQUIRES_APPROVAL",
                "workflow_type": "NSTP",
                "approval_team": team,
                "matched_slab": matched,
                "service_request_code": sr_code,
                "attached_fee_policy_code": resolved_fee_code,
                "policy": policy_meta,
                "facts": facts,
                "gating_checks": checks,
                "failures": [],
                "summary": f"Permissible with approval from team {team} under slab: {matched.get('label') or _inr(amt)}.",
            }

        # Non-numeric policy
        default_action = str(rules.get("default_action") or "REQUIRE_APPROVAL").upper()
        if default_action == "AUTO_RESOLVE":
            return {
                "permitted": True,
                "decision": "AUTO_RESOLVE",
                "reason_code": "POLICY_AUTO_RESOLVE",
                "workflow_type": "STP",
                "approval_team": None,
                "matched_slab": None,
                "service_request_code": sr_code,
                "attached_fee_policy_code": resolved_fee_code,
                "policy": policy_meta,
                "facts": facts,
                "gating_checks": checks,
                "failures": [],
                "summary": f"Permissible for automatic resolution (STP) under {policy.policy_name}.",
            }
        if default_action == "DENY":
            msg = f"Denied by {policy.policy_name}."
            return {
                "permitted": False,
                "decision": "DENIED",
                "reason_code": "POLICY_DENIED",
                "workflow_type": None,
                "approval_team": None,
                "matched_slab": None,
                "service_request_code": sr_code,
                "attached_fee_policy_code": resolved_fee_code,
                "policy": policy_meta,
                "facts": facts,
                "gating_checks": checks,
                "failures": [msg],
                "summary": msg,
            }
        team = rules.get("default_approval_team")
        return {
            "permitted": True,
            "decision": "REQUIRE_APPROVAL",
            "reason_code": "POLICY_REQUIRES_APPROVAL",
            "workflow_type": "NSTP",
            "approval_team": team,
            "matched_slab": None,
            "service_request_code": sr_code,
            "attached_fee_policy_code": resolved_fee_code,
            "policy": policy_meta,
            "facts": facts,
            "gating_checks": checks,
            "failures": [],
            "summary": f"Permissible with approval from team {team} under {policy.policy_name}.",
        }


def require_permitted(session: Session, account_id: str, code: str,
                      requested_amount_paise: int | None = None) -> dict:
    """Raise PolicyDenied unless the program's policy for ``code`` allows it."""
    ev = ServiceRequestPolicyService(session).evaluate(
        account_id, code, requested_amount_paise=requested_amount_paise)
    if not ev["permitted"]:
        raise PolicyDenied(ev["summary"], code=ev.get("reason_code") or "POLICY_DENIED",
                           details={"service_request_code": code,
                                    "gating_checks": ev.get("gating_checks") or []})
    return ev
