"""Policy engine.

Policies are atomic and **program-scoped**. There is no institution-wide fallback:
if a program has no fee policy for a fee code, that fee cannot be charged; if it
has no waiver policy for a waiver type, that waiver cannot be logged; if it has no
loan policy, it cannot lend.

Two kinds of policy live here:

* **Condition policies** — a rule tree evaluated against facts (`all` / `any` /
  `not` over comparisons). Used for waiver eligibility, loan eligibility and
  foreclosure conditions.
* **Definition policies** — the payload *is* the rule: a fee's computation, a
  loan's terms, a cancellation window. Validated structurally at creation time so
  an invalid program configuration can never be stored.

The operator set is closed. There is no `eval`, no expression parsing, and no way
for a caller to introduce code.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.core import clock
from cms.core.errors import NotFound, PolicyDenied, ValidationFailed
from cms.domain import fees as fee_registry
from cms.domain.enums import FeeMethod, FeeType, PolicyCategory, WaiverType
from cms.models import Policy

_log = logging.getLogger(__name__)

OPERATORS = {"eq", "ne", "gt", "gte", "lt", "lte", "in", "not_in", "between", "exists"}

WAIVER_POLICY_CODES = {
    WaiverType.FEE: "WAIVER_FEE",
    WaiverType.CHARGE: "WAIVER_CHARGE",
    WaiverType.EMI_INTEREST: "WAIVER_EMI_INTEREST",
}


@dataclass
class Evaluation:
    passed: bool
    failures: list[str] = field(default_factory=list)
    facts_used: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"passed": self.passed, "failures": self.failures,
                "facts_used": _jsonable(self.facts_used)}


def _jsonable(facts: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in facts.items():
        if isinstance(v, (date,)):
            out[k] = v.isoformat()
        elif isinstance(v, Decimal):
            out[k] = str(v)
        else:
            out[k] = v
    return out


def _cmp(op: str, left: Any, right: Any) -> bool:
    if op == "eq":
        return left == right
    if op == "ne":
        return left != right
    if op == "exists":
        return (left is not None) == bool(right)
    if left is None:
        return False
    if op == "in":
        return left in (right or [])
    if op == "not_in":
        return left not in (right or [])
    try:
        if op == "gt":
            return left > right
        if op == "gte":
            return left >= right
        if op == "lt":
            return left < right
        if op == "lte":
            return left <= right
        if op == "between":
            if not isinstance(right, (list, tuple)) or len(right) != 2:
                raise ValidationFailed("between requires a two-element range",
                                       details={"operator": op, "value": right})
            return right[0] <= left <= right[1]
    except TypeError:
        return False
    raise ValidationFailed(f"unsupported operator {op!r}", code="BAD_POLICY_OPERATOR")


class PolicyEngine:
    def __init__(self, session: Session):
        self.session = session

    # -- loading -----------------------------------------------------------
    def get(self, program_id: str, policy_code: str, *,
            category: str | None = None,
            as_of: date | None = None) -> Policy:
        as_of = as_of or clock.today()
        stmt = select(Policy).where(Policy.program_id == program_id,
                                    Policy.policy_code == policy_code)
        if category:
            stmt = stmt.where(Policy.policy_category == category)
        policies = list(self.session.scalars(stmt))
        if not policies:
            raise NotFound(f"policy {policy_code!r} is not configured for this program",
                           details={"policy_code": policy_code,
                                    "program_id": program_id})

        eligible = [p for p in policies
                    if p.policy_status == "ACTIVE"
                    and p.effective_from <= as_of
                    and (p.effective_to is None or p.effective_to >= as_of)]
        if not eligible:
            raise NotFound(
                f"no active version of {policy_code!r} effective on {as_of}",
                details={"policy_code": policy_code,
                         "program_id": program_id,
                         "as_of": as_of.isoformat()})
        return max(eligible, key=lambda p: p.policy_version)

    def optional(self, program_id: str, policy_code: str, *,
                 category: str | None = None) -> Policy | None:
        try:
            return self.get(program_id, policy_code, category=category)
        except NotFound:
            return None

    def fee_policy(self, program_id: str, fee_code: str) -> Policy:
        return self.get(program_id, fee_code, category=PolicyCategory.FEE)

    def waiver_policy(self, program_id: str, waiver_type: str) -> Policy:
        code = WAIVER_POLICY_CODES[WaiverType(waiver_type)]
        return self.get(program_id, code, category=PolicyCategory.WAIVER)

    def loan_policy(self, program_id: str) -> Policy | None:
        return self.optional(program_id, "LOAN_STANDARD",
                             category=PolicyCategory.LOAN)

    def foreclosure_policy(self, program_id: str) -> Policy | None:
        return self.optional(program_id, "LOAN_FORECLOSURE",
                             category=PolicyCategory.FORECLOSURE)

    def cancellation_policy(self, program_id: str) -> Policy | None:
        return self.optional(program_id, "LOAN_CANCELLATION",
                             category=PolicyCategory.CANCELLATION)

    def service_request_policy(self, program_id: str, service_request_code: str, *,
                               fee_policy_code: str | None = None) -> Policy | None:
        """Resolve the active permissible policy for a service request on this program.

        For ``FEE_WAIVER`` (or when ``fee_policy_code`` is supplied), looks up the
        permissible policy attached to that specific fee/charge policy first.
        """
        candidates = self.with_category(program_id, PolicyCategory.SERVICE_REQUEST.value)
        sr_code = service_request_code.upper()
        fee_code = fee_policy_code.upper() if fee_policy_code else None
        if fee_code:
            for p in candidates:
                r = p.rules or {}
                if (str(r.get("service_request_code") or "").upper() == sr_code
                        and str(r.get("attached_fee_policy_code") or "").upper() == fee_code):
                    return p
            return None
        for p in candidates:
            r = p.rules or {}
            if (str(r.get("service_request_code") or "").upper() == sr_code
                    and not r.get("attached_fee_policy_code")):
                return p
        return None

    def with_category(self, program_id: str, category: str, *,
                      as_of: date | None = None) -> list[Policy]:
        as_of = as_of or clock.today()
        rows = list(self.session.scalars(
            select(Policy).where(Policy.program_id == program_id,
                                 Policy.policy_category == category,
                                 Policy.policy_status == "ACTIVE")
            .order_by(Policy.policy_code)))
        latest: dict[str, Policy] = {}
        for row in rows:
            if row.effective_from > as_of or (row.effective_to is not None and row.effective_to < as_of):
                continue
            current = latest.get(row.policy_code)
            if not current or row.policy_version > current.policy_version:
                latest[row.policy_code] = row
        return sorted(latest.values(), key=lambda p: p.policy_code)

    # -- evaluation --------------------------------------------------------
    def evaluate(self, rules: dict[str, Any], facts: dict[str, Any]) -> Evaluation:
        failures: list[str] = []
        self._walk(rules, facts, failures, "$")
        return Evaluation(passed=not failures, failures=failures, facts_used=facts)

    def _walk(self, node: dict[str, Any], facts: dict[str, Any],
              failures: list[str], path: str) -> None:
        if not isinstance(node, dict):
            raise ValidationFailed("policy node must be an object",
                                   code="BAD_POLICY_RULE")
        if "all" in node:
            for i, child in enumerate(node["all"]):
                self._walk(child, facts, failures, f"{path}.all[{i}]")
            return
        if "any" in node:
            local: list[str] = []
            passed = False
            for i, child in enumerate(node["any"]):
                sub: list[str] = []
                self._walk(child, facts, sub, f"{path}.any[{i}]")
                if not sub:
                    passed = True
                    break
                local.extend(sub)
            if not passed:
                failures.append(f"{path}: no branch matched ({'; '.join(local)})")
            return
        if "not" in node:
            sub: list[str] = []
            self._walk(node["not"], facts, sub, f"{path}.not")
            if not sub:
                failures.append(f"{path}: not(...) unexpectedly satisfied")
            return

        fact, op = node.get("fact"), node.get("op")
        if not fact or op not in OPERATORS:
            raise ValidationFailed("policy clause needs a fact and a supported op",
                                   code="BAD_POLICY_RULE",
                                   details={"clause": node,
                                            "supported": sorted(OPERATORS)})
        if fact not in facts:
            failures.append(f"{path}: fact {fact!r} unavailable")
            return
        if not _cmp(op, facts[fact], node.get("value")):
            failures.append(f"{path}: {fact} {op} {node.get('value')!r} failed "
                            f"(actual {facts[fact]!r})")

    @staticmethod
    def _conditions(policy: Policy) -> dict[str, Any]:
        """Definition policies carry their terms beside an optional `conditions`
        block; only that block is evaluated."""
        rules = policy.rules if isinstance(policy.rules, dict) else {}
        return rules.get("conditions", rules)

    def check(self, policy: Policy, facts: dict[str, Any]) -> Evaluation:
        return self.evaluate(self._conditions(policy), facts)

    def require(self, policy: Policy, facts: dict[str, Any], *, action: str) -> Evaluation:
        result = self.evaluate(self._conditions(policy), facts)
        if not result.passed:
            raise PolicyDenied(
                f"{action} is not permitted by {policy.policy_code} "
                f"v{policy.policy_version}",
                details={"policy_code": policy.policy_code,
                         "policy_version": policy.policy_version,
                         "failures": result.failures})
        return result


# ---------------------------------------------------------------------------
# Structural validation at policy creation
# ---------------------------------------------------------------------------
def validate_rules(category: str, rules: dict[str, Any]) -> None:
    if not isinstance(rules, dict) or not rules:
        raise ValidationFailed("policy rules cannot be empty", code="BAD_POLICY_RULE")
    try:
        _validate_by_category(category, rules)
    except (TypeError, ValueError, AttributeError) as exc:
        # A number or list field holding the wrong type: refuse it as the
        # operator's mistake rather than a server fault, and log it so the
        # validator that missed the check can be found.
        _log.warning("policy %s rules failed type check: %r", category, exc)
        raise ValidationFailed("A policy value has the wrong type. Check the numbers and "
                               "lists in the rules.", code="BAD_POLICY_RULE",
                               details={"reason": str(exc)[:200]}) from exc


def _validate_by_category(category: str, rules: dict[str, Any]) -> None:
    if category == PolicyCategory.FEE:
        _validate_fee(rules)
    elif category == PolicyCategory.WAIVER:
        _validate_conditions(rules.get("conditions", {}), "waiver")
        if "max_amount_paise" in rules and int(rules["max_amount_paise"]) <= 0:
            raise ValidationFailed("max_amount_paise must be positive",
                                   code="BAD_POLICY_RULE")
    elif category == PolicyCategory.LOAN:
        _validate_loan(rules)
    elif category == PolicyCategory.FORECLOSURE:
        _validate_foreclosure(rules)
    elif category == PolicyCategory.CANCELLATION:
        _validate_cancellation(rules)
    elif category == PolicyCategory.BILL:
        if "minimum_due" not in rules:
            raise ValidationFailed("bill policy needs a minimum_due block",
                                   code="BAD_POLICY_RULE")
    elif category == PolicyCategory.LIMIT:
        for key in ("fees", "charges", "emi_interest", "gst"):
            if key in rules and not isinstance(rules[key], bool):
                raise ValidationFailed(f"{key} must be true or false",
                                       code="BAD_LIMIT_INCLUSION_POLICY")
    elif category == PolicyCategory.REPAYMENT:
        _validate_apportionment(rules)
    elif category == PolicyCategory.BILLING_CYCLE:
        _validate_cycle_dates(rules)
    elif category == PolicyCategory.DELINQUENCY:
        if "apply_map" not in rules:
            raise ValidationFailed("delinquency policy needs an apply_map",
                                   code="BAD_POLICY_RULE")
    elif category == PolicyCategory.SERVICE_REQUEST:
        _validate_service_request_policy(rules)
    elif category == PolicyCategory.CAMPAIGN:
        _validate_campaign_policy(rules)
    elif category == PolicyCategory.SUPPORT:
        _validate_support_policy(rules)
    elif category == PolicyCategory.REWARDS:
        from cms.services.rewards import validate_rewards_rules
        validate_rewards_rules(rules)
    elif category == PolicyCategory.OFFER:
        from cms.services.offers import validate_offer_rules
        validate_offer_rules(rules)


def _validate_apportionment(rules: dict[str, Any]) -> None:
    from cms.services import breakdown

    strategy = rules.get("strategy", "PRIORITY_FIFO")
    if strategy not in ("PRIORITY_FIFO", "BILLING_CYCLE_FIFO"):
        raise ValidationFailed(
            "apportionment strategy must be PRIORITY_FIFO or BILLING_CYCLE_FIFO",
            code="BAD_APPORTIONMENT_POLICY", details={"strategy": strategy})
    order = rules.get("order")
    if order is None:
        return
    if not isinstance(order, list) or not order:
        raise ValidationFailed("order must be a non-empty list of tiers",
                               code="BAD_APPORTIONMENT_POLICY")
    known = set(breakdown.COMPONENTS)
    flat = []
    for tier in order:
        if isinstance(tier, str):
            tier = [tier]
        if not isinstance(tier, list) or not tier:
            raise ValidationFailed("each tier must name at least one component",
                                   code="BAD_APPORTIONMENT_POLICY")
        for component in tier:
            if component not in known:
                raise ValidationFailed(
                    f"unknown component {component!r} in apportionment order",
                    code="BAD_APPORTIONMENT_POLICY",
                    details={"component": component,
                             "supported": sorted(known)})
            flat.append(component)
    if len(flat) != len(set(flat)):
        raise ValidationFailed("a component appears twice in the order",
                               code="BAD_APPORTIONMENT_POLICY")


def _validate_cycle_dates(rules: dict[str, Any]) -> None:
    from datetime import date as _date

    dates = rules.get("cycle_dates")
    if not isinstance(dates, list) or not dates:
        raise ValidationFailed(
            "a billing cycle policy needs a non-empty list of cycle_dates",
            code="BAD_CYCLE_CALENDAR")
    parsed = []
    for value in dates:
        try:
            parsed.append(_date.fromisoformat(value))
        except (TypeError, ValueError):
            raise ValidationFailed(
                f"cycle date {value!r} is not an ISO date (YYYY-MM-DD)",
                code="BAD_CYCLE_CALENDAR")
    if len(set(parsed)) != len(parsed):
        raise ValidationFailed("cycle_dates contains duplicates",
                               code="BAD_CYCLE_CALENDAR")
    if parsed != sorted(parsed):
        raise ValidationFailed("cycle_dates must be in ascending order",
                               code="BAD_CYCLE_CALENDAR")


def _validate_fee(rules: dict[str, Any]) -> None:
    try:
        fee_type = FeeType(rules["fee_type"])
    except (KeyError, ValueError):
        raise ValidationFailed(
            "fee policy needs a valid fee_type",
            details={"supported": [t.value for t in FeeType]},
            code="BAD_FEE_TYPE")
    try:
        method = FeeMethod(rules["fee_method"])
    except (KeyError, ValueError):
        raise ValidationFailed("fee policy needs a valid fee_method", code="BAD_FEE_METHOD")

    allowed = fee_registry.allowed_methods(fee_type)
    if method not in allowed:
        raise ValidationFailed(
            f"{fee_type.value} does not support {method.value}",
            code="FEE_METHOD_NOT_ALLOWED",
            details={"fee_type": fee_type.value,
                     "allowed_methods": [m.value for m in allowed],
                     "fixed_computation": fee_registry.definition(fee_type).fixed_computation})

    if method == FeeMethod.FLAT and int(rules.get("flat_amount_paise", 0)) <= 0:
        raise ValidationFailed("flat fee needs flat_amount_paise > 0",
                               code="BAD_POLICY_RULE")
    if method == FeeMethod.PERCENTAGE and int(rules.get("percentage_bp", 0)) <= 0:
        raise ValidationFailed("percentage fee needs percentage_bp > 0",
                               code="BAD_POLICY_RULE")
    if method == FeeMethod.SLAB:
        slabs = rules.get("slabs") or []
        if not slabs:
            raise ValidationFailed("slab fee needs at least one slab",
                                   code="BAD_POLICY_RULE")
        for slab in slabs:
            if not isinstance(slab, dict) or "upto_paise" not in slab or (
                "amount_paise" not in slab and "percentage_bp" not in slab
            ):
                raise ValidationFailed("each slab needs an upper bound and a value",
                                       code="BAD_POLICY_RULE")


def _validate_conditions(conditions: dict[str, Any], label: str) -> None:
    if not conditions:
        return
    if not isinstance(conditions, dict) or not any(
        k in conditions for k in ("all", "any", "not", "fact")
    ):
        raise ValidationFailed(f"{label} conditions must be a rule tree",
                               code="BAD_POLICY_RULE")
    for branch in ("all", "any"):
        if branch in conditions:
            children = conditions[branch]
            if not isinstance(children, list):
                raise ValidationFailed(f"{label} {branch} must be a list",
                                       code="BAD_POLICY_RULE")
            for child in children:
                _validate_conditions(child, label)
    if "not" in conditions:
        _validate_conditions(conditions["not"], label)


def _validate_tenures(rules: dict[str, Any]) -> None:
    ladder = rules.get("tenures")
    if ladder is None:
        return
    if not isinstance(ladder, list) or not ladder:
        raise ValidationFailed("tenures must be a non-empty list",
                               code="BAD_LOAN_TENURES")
    seen: list[int] = []
    for row in ladder:
        if not isinstance(row, dict) or "months" not in row or "apr_bp" not in row:
            raise ValidationFailed("each tenure needs months and apr_bp",
                                   code="BAD_LOAN_TENURES")
        months = int(row["months"])
        apr = int(row["apr_bp"])
        if months < 1 or months > 120:
            raise ValidationFailed("tenure must be between 1 and 120 months",
                                   code="BAD_LOAN_TENURES",
                                   details={"months": months})
        if apr <= 0 or apr > 6000:
            raise ValidationFailed("apr_bp must be between 1 and 6000 basis points",
                                   code="BAD_LOAN_APR", details={"months": months})
        seen.append(months)
    if seen != sorted(seen) or len(seen) != len(set(seen)):
        raise ValidationFailed("tenures must be unique and ascending",
                               code="BAD_LOAN_TENURES")
    low, high = seen[0], seen[-1]
    rules.setdefault("min_tenure_months", low)
    rules.setdefault("max_tenure_months", high)
    if int(rules["min_tenure_months"]) != low or int(rules["max_tenure_months"]) != high:
        raise ValidationFailed(
            "min/max tenure must match the ends of the tenure ladder",
            code="BAD_LOAN_TENURES",
            details={"min": int(rules["min_tenure_months"]),
                     "max": int(rules["max_tenure_months"]),
                     "ladder": [low, high]})


def _validate_loan(rules: dict[str, Any]) -> None:
    for key in ("roi_bp", "min_tenure_months", "max_tenure_months",
                "min_amount_paise", "max_amount_paise"):
        if key not in rules:
            raise ValidationFailed(f"loan policy needs {key}", code="BAD_POLICY_RULE")
    if int(rules["min_tenure_months"]) < 1:
        raise ValidationFailed("min_tenure_months must be at least 1",
                               code="BAD_POLICY_RULE")
    if int(rules["max_tenure_months"]) < int(rules["min_tenure_months"]):
        raise ValidationFailed("max tenure cannot be below min tenure",
                               code="BAD_POLICY_RULE")
    if int(rules["max_amount_paise"]) < int(rules["min_amount_paise"]):
        raise ValidationFailed("max amount cannot be below min amount",
                               code="BAD_POLICY_RULE")
    _validate_tenures(rules)
    for flag in ("foreclosable", "cancellable"):
        if flag in rules and not isinstance(rules[flag], bool):
            raise ValidationFailed(f"{flag} must be true or false",
                                   code="BAD_POLICY_RULE")
    ladder = rules.get("tenures") or []
    if ladder:
        for row in ladder:
            if not (int(rules["min_amount_paise"]) <= int(rules["max_amount_paise"])):
                raise ValidationFailed("amount bounds are inverted", code="BAD_POLICY_RULE")


def _validate_foreclosure(rules: dict[str, Any]) -> None:
    if "fee_code" not in rules:
        raise ValidationFailed("foreclosure policy needs a fee_code",
                               code="BAD_POLICY_RULE")
    if int(rules.get("min_tenure_months", 0)) < 0:
        raise ValidationFailed("min_tenure_months cannot be negative",
                               code="BAD_POLICY_RULE")


def _validate_cancellation(rules: dict[str, Any]) -> None:
    if "fee_code" not in rules:
        raise ValidationFailed("cancellation policy needs a fee_code",
                               code="BAD_POLICY_RULE")
    if int(rules.get("window_days", 0)) < 0:
        raise ValidationFailed("window_days cannot be negative",
                               code="BAD_POLICY_RULE")


PERMISSIBLE_SR_CODES = {
    "FEE_WAIVER",
    "INTEREST_WAIVER",
    "LIMIT_INCREASE",
    "SUPPLEMENTARY_CARD",
    "ADDON_CARD",
    "ONE_TIME_SETTLEMENT",
}
SLAB_ACTIONS = {"AUTO_RESOLVE", "REQUIRE_APPROVAL", "DENY"}


def _validate_service_request_policy(rules: dict[str, Any]) -> None:
    sr_code = str(rules.get("service_request_code") or "").upper()
    if not sr_code:
        raise ValidationFailed("service_request policy needs service_request_code",
                               code="BAD_SR_POLICY")
    if sr_code == "FEE_WAIVER" and not rules.get("attached_fee_policy_code"):
        raise ValidationFailed(
            "FEE_WAIVER permissible policy must be attached to a specific fee policy "
            "via attached_fee_policy_code",
            code="BAD_SR_POLICY")

    gating = rules.get("gating_criteria")
    if gating is not None:
        if not isinstance(gating, dict):
            raise ValidationFailed("gating_criteria must be an object",
                                   code="BAD_SR_POLICY")
        for flag in ("disallow_current_delinquency", "disallow_restrictive_block_code"):
            if flag in gating and not isinstance(gating[flag], bool):
                raise ValidationFailed(f"gating_criteria.{flag} must be true or false",
                                       code="BAD_SR_POLICY")
        for flag in ("disallow_open_duplicate",):
            if flag in gating and not isinstance(gating[flag], bool):
                raise ValidationFailed(f"gating_criteria.{flag} must be true or false",
                                       code="BAD_SR_POLICY")
        if gating.get("max_utilisation_pct") not in (None, "") and not (
                0 <= float(gating["max_utilisation_pct"]) <= 100):
            raise ValidationFailed("gating_criteria.max_utilisation_pct must be 0-100",
                                   code="BAD_SR_POLICY")
        for num in ("min_cycle_txn_count", "min_cycle_txn_value_paise", "max_historic_dpd",
                    "min_account_age_days", "cooldown_days", "max_requests_count",
                    "request_window_days", "max_amount_in_window_paise"):
            if num in gating and gating[num] is not None:
                if int(gating[num]) < 0:
                    raise ValidationFailed(f"gating_criteria.{num} cannot be negative",
                                           code="BAD_SR_POLICY")

    is_numeric = bool(rules.get("is_numeric", False))
    slabs = rules.get("slabs")
    if is_numeric:
        if not isinstance(slabs, list) or not slabs:
            raise ValidationFailed("numeric service_request policy needs a non-empty slabs list",
                                   code="BAD_SR_POLICY")
        for slab in slabs:
            if not isinstance(slab, dict):
                raise ValidationFailed("each slab must be an object", code="BAD_SR_POLICY")
            action = str(slab.get("action") or "").upper()
            if action not in SLAB_ACTIONS:
                raise ValidationFailed(
                    f"slab action must be one of {sorted(SLAB_ACTIONS)}",
                    code="BAD_SR_POLICY", details={"action": action})
            if action == "REQUIRE_APPROVAL" and not slab.get("approval_team"):
                raise ValidationFailed(
                    "REQUIRE_APPROVAL slab must specify approval_team",
                    code="BAD_SR_POLICY")
            lo = int(slab.get("min_amount_paise") or 0)
            hi = slab.get("max_amount_paise")
            if lo < 0 or (hi is not None and int(hi) < lo):
                raise ValidationFailed("slab min/max bounds are invalid",
                                       code="BAD_SR_POLICY")
    else:
        default_action = str(rules.get("default_action") or "REQUIRE_APPROVAL").upper()
        if default_action not in SLAB_ACTIONS:
            raise ValidationFailed(
                f"default_action must be one of {sorted(SLAB_ACTIONS)}",
                code="BAD_SR_POLICY")
        if default_action == "REQUIRE_APPROVAL" and not rules.get("default_approval_team"):
            raise ValidationFailed(
                "non-numeric REQUIRE_APPROVAL policy must specify default_approval_team",
                code="BAD_SR_POLICY")


def _validate_campaign_policy(rules: dict[str, Any]) -> None:
    ctype = str(rules.get("campaign_type") or "").upper()
    allowed = ("PRE_DUE_REMINDER", "COLLECTIONS_OTS", "SURPLUS_REFUND", "DISPUTE_FORM",
               "FRAUD_ALERT", "CARD_ACTIVATION", "OFFER_INTIMATION")
    if ctype not in allowed:
        raise ValidationFailed("campaign policy requires campaign_type " + ", ".join(allowed),
                               code="BAD_CAMPAIGN_POLICY")
    if ctype == "FRAUD_ALERT":
        if int(rules.get("min_amount_paise") or 0) < 100:
            raise ValidationFailed("FRAUD_ALERT campaign needs min_amount_paise of at least 100",
                                   code="BAD_CAMPAIGN_POLICY")
        if not (float(rules.get("multiple_of_average") or 0) > 1
                or 0 < float(rules.get("pct_of_limit") or 0) <= 100
                or rules.get("high_risk_mccs")):
            raise ValidationFailed(
                "FRAUD_ALERT campaign needs multiple_of_average above 1, pct_of_limit between "
                "1 and 100, or high_risk_mccs", code="BAD_CAMPAIGN_POLICY")
    if ctype == "CARD_ACTIVATION":
        lo = int(rules.get("min_days_since_issue") or 0)
        hi = int(rules.get("max_days_since_issue") or 60)
        if lo < 1 or hi < lo:
            raise ValidationFailed(
                "CARD_ACTIVATION campaign needs min_days_since_issue >= 1 and "
                "max_days_since_issue >= min_days_since_issue", code="BAD_CAMPAIGN_POLICY")
    if ctype == "SURPLUS_REFUND":
        if int(rules.get("min_surplus_age_days") or 0) < 1:
            raise ValidationFailed("SURPLUS_REFUND campaign needs min_surplus_age_days >= 1",
                                   code="BAD_CAMPAIGN_POLICY")
    if ctype == "DISPUTE_FORM":
        if not isinstance(rules.get("reason_codes"), list) or not rules["reason_codes"]:
            raise ValidationFailed("DISPUTE_FORM campaign needs a non-empty reason_codes list",
                                   code="BAD_CAMPAIGN_POLICY")
    if ctype == "PRE_DUE_REMINDER":
        days = rules.get("days_before_due")
        if not isinstance(days, list) or not days or any(int(d) < 0 for d in days):
            raise ValidationFailed(
                "PRE_DUE_REMINDER campaign needs non-empty days_before_due list of >= 0 ints",
                code="BAD_CAMPAIGN_POLICY")
    if ctype == "COLLECTIONS_OTS":
        buckets = rules.get("target_buckets")
        if not isinstance(buckets, list) or not buckets:
            raise ValidationFailed(
                "COLLECTIONS_OTS campaign needs non-empty target_buckets list",
                code="BAD_CAMPAIGN_POLICY")


def _validate_support_policy(rules: dict[str, Any]) -> None:
    from cms.domain.catalogue import PARENT_POLICY_REQUIRED_CODES

    applies = str(rules.get("applies_to_category") or "").upper()
    if applies not in ("SUPPORT", "REQUEST", "COMPLAINTS", "COMPLAINT", "QUERIES", "QUERY"):
        raise ValidationFailed(
            "non-deterministic policy requires applies_to_category in SUPPORT, COMPLAINTS, or QUERIES",
            code="BAD_SUPPORT_POLICY")
    code = str(rules.get("catalogue_code") or "").strip().upper()
    if not code:
        raise ValidationFailed(
            "non-deterministic policy requires catalogue_code",
            code="BAD_SUPPORT_POLICY")
    if code in PARENT_POLICY_REQUIRED_CODES:
        det_code = str(rules.get("tagged_deterministic_policy_code") or "").strip()
        det_id = str(rules.get("tagged_deterministic_policy_id") or "").strip()
        if not det_code and not det_id:
            raise ValidationFailed(
                f"{code} must refer to a parent deterministic policy "
                "(tagged_deterministic_policy_id / tagged_deterministic_policy_code) "
                "to determine whether this issue is allowed to be logged",
                code="BAD_SUPPORT_POLICY")
    instr = str(rules.get("agent_instructions") or "").strip()
    if not instr:
        raise ValidationFailed(
            "non-deterministic policy requires non-empty agent_instructions",
            code="BAD_SUPPORT_POLICY")
