"""What an agent is told about a policy.

One function turns a policy's rules into the instruction text an agent reads. The
console previews the same text while a policy is edited, and the agents compile it
into their prompt at the start of every session, so activating a policy version is
what changes agent behaviour: no prompt is edited by hand.
"""
from __future__ import annotations

from typing import Any

from cms.domain import catalogue
from cms.services.sr_policy import ELIGIBILITY_CHECKS

#: Which agent acts on a request type, beyond the inbound specialist for its category.
EXTRA_AGENTS = {
    "ONE_TIME_SETTLEMENT": [("outbound.collections", "Outbound collections & OTS agent")],
    "SURPLUS_WITHDRAWAL": [("outbound.surplus", "Outbound surplus refund agent")],
    "CHARGEBACK": [("outbound.dispute", "Outbound dispute form agent")],
    "UNRECOGNISED_AUTHORISATION": [("outbound.dispute", "Outbound dispute form agent")],
    "FRAUD": [("outbound.dispute", "Outbound dispute form agent")],
}
_NO_OWNERS: dict[str, Any] = {"names": {}, "by_code": {}}
CAMPAIGN_AGENTS = {
    "PRE_DUE_REMINDER": "Outbound pre-due reminder agent",
    "COLLECTIONS_OTS": "Outbound collections & OTS agent",
    "SURPLUS_REFUND": "Outbound surplus refund agent",
    "DISPUTE_FORM": "Outbound dispute form agent",
    "FRAUD_ALERT": "Outbound unusual spend agent",
    "CARD_ACTIVATION": "Outbound card activation agent",
    "OFFER_INTIMATION": "Outbound offers agent",
}


def _inr(paise: Any) -> str:
    try:
        return f"INR {int(paise) / 100:,.0f}"
    except (TypeError, ValueError):
        return "INR 0"


def _owned(owners: dict[str, Any], code: str) -> list[dict[str, str]]:
    return [{"code": a, "name": owners["names"].get(a, a)}
            for a in owners["by_code"].get(code, [])]


def agents_for(category: str, rules: dict[str, Any],
               owners: dict[str, Any] | None = None) -> list[dict[str, str]]:
    """The agents a policy instructs. ``owners`` (``agent_registry.agent_ownership``)
    names the eight voice-harness agents that own each code; without it the legacy
    inbound mapping is used. Outbound agents are always mapped by the constants here."""
    category = (category or "").upper()
    if category == "SERVICE_REQUEST":
        code = str(rules.get("service_request_code") or "").upper()
        out = _owned(owners or _NO_OWNERS, code)
        out += [{"code": c, "name": n} for c, n in EXTRA_AGENTS.get(code, [])]
        return out
    if category == "CAMPAIGN":
        ctype = str(rules.get("campaign_type") or "").upper()
        return [{"code": rules.get("agent_code") or ctype.lower(),
                 "name": CAMPAIGN_AGENTS.get(ctype, "Outbound agent")}]
    if category == "OFFER":
        return [{"code": "outbound.offers", "name": CAMPAIGN_AGENTS["OFFER_INTIMATION"]}]
    if category == "SUPPORT":
        scope = str(rules.get("applies_to_category") or "").upper()
        owners = owners or _NO_OWNERS
        code = str(rules.get("catalogue_code") or "*").upper()
        if code != "*":
            return _owned(owners, code)
        codes = [c for c, e in catalogue.BY_CODE.items() if e.category == scope]
        seen: dict[str, dict[str, str]] = {}
        for c in codes:
            for a in _owned(owners, c):
                seen.setdefault(a["code"], a)
        return list(seen.values())
    return []


def eligibility_lines(gating: dict[str, Any]) -> list[str]:
    """Each configured check as a sentence the agent can repeat to a customer."""
    window = gating.get("request_window_days") or 30
    allowed = gating.get("allowed_block_codes") or []
    lines = []
    for check in ELIGIBILITY_CHECKS:
        if check.get("hidden_in_brief"):
            continue
        value = gating.get(check["key"])
        if value is None or value == "" or value is False:
            continue
        if check["type"] in ("list",) and not value:
            continue
        if check["type"] not in ("bool",) and value == 0 and check["key"] != "max_historic_dpd":
            continue
        lines.append(check["agent"].format(
            v=value, inr=_inr(value), window=window,
            allowed=f" (except {', '.join(allowed)})" if allowed else ""))
    return lines


def _routing_lines(rules: dict[str, Any]) -> list[str]:
    if rules.get("is_numeric") and rules.get("slabs"):
        out = []
        for slab in rules["slabs"]:
            lo = _inr(slab.get("min_amount_paise") or 0)
            hi = _inr(slab["max_amount_paise"]) if slab.get("max_amount_paise") else "no upper limit"
            action = str(slab.get("action") or "").upper()
            what = {"AUTO_RESOLVE": "done immediately (no approval)",
                    "REQUIRE_APPROVAL": f"sent to {slab.get('approval_team')} for approval",
                    "DENY": "not allowed"}.get(action, action)
            out.append(f"{lo} to {hi}: {what}")
        return out
    action = str(rules.get("default_action") or "REQUIRE_APPROVAL").upper()
    if action == "AUTO_RESOLVE":
        return ["Done immediately once eligible (no approval)."]
    if action == "DENY":
        return ["Not offered on this program."]
    return [f"Sent to {rules.get('default_approval_team') or 'the owning team'} for approval."]


def brief_for(category: str, rules: dict[str, Any], *, policy_name: str = "",
              policy_code: str = "", owners: dict[str, Any] | None = None) -> dict[str, Any]:
    """The agents a policy instructs and the exact text they receive."""
    category = (category or "").upper()
    rules = rules or {}
    lines: list[str] = []
    if category == "SERVICE_REQUEST":
        code = str(rules.get("service_request_code") or "").upper()
        entry = catalogue.BY_CODE.get(code)
        title = entry.name if entry else code
        fee = rules.get("attached_fee_policy_code")
        lines.append(f"{title} [{code}{' / ' + fee if fee else ''}] — {policy_name or policy_code}"
                     + (f" ({policy_code})" if policy_code and policy_name else ""))
        checks = eligibility_lines(rules.get("gating_criteria") or {})
        if checks:
            lines.append("Call check_permissible_policy first. The request is allowed only if:")
            lines += [f"  - {c}" for c in checks]
            lines.append("If any check fails, tell the customer which one in plain words, "
                         "do not log the request, and offer a human agent if they insist.")
        else:
            lines.append("No eligibility checks: log the request when the customer asks.")
        lines.append("Routing:")
        lines += [f"  - {r}" for r in _routing_lines(rules)]
        if code == "CARD_UPGRADE" and rules.get("upgrade_path"):
            path = " -> ".join(f"{v.get('name') or v.get('variant')}"
                               f" ({_inr(v.get('annual_fee_paise') or 0)}/yr)"
                               for v in rules["upgrade_path"])
            lines.append(f"Upgrade path: {path}. Offer only the next variant unless the "
                         "customer names a higher one; quote its annual fee.")
    elif category == "CAMPAIGN":
        ctype = str(rules.get("campaign_type") or "").upper()
        lines.append(f"{CAMPAIGN_AGENTS.get(ctype, 'Outbound campaign')} — {policy_name or policy_code}"
                     + (f" ({policy_code})" if policy_code and policy_name else ""))
        trig = []
        if ctype == "SURPLUS_REFUND":
            trig.append(f"surplus of at least {_inr(rules.get('min_surplus_paise') or 0)} "
                        f"has been unused for {rules.get('min_surplus_age_days', 7)} days or more")
            lines.append("Goal: collect the bank account the surplus should be refunded to "
                         "(account holder name, bank name, account number, IFSC, account type), "
                         "read the last four digits and IFSC back to the customer, then call "
                         "capture_beneficiary_bank_details.")
        elif ctype == "DISPUTE_FORM":
            trig.append("a dispute is opened and no dispute form has been submitted")
            fields = rules.get("form_fields") or []
            lines.append("Goal: complete the dispute form with the customer"
                         + (f" ({', '.join(fields)})" if fields else "")
                         + " and call submit_dispute_form. Allowed reasons: "
                         + ", ".join(rules.get("reason_codes") or []) + ".")
        elif ctype == "FRAUD_ALERT":
            parts = [f"a single spend of at least {_inr(rules.get('min_amount_paise') or 0)}"]
            alt = []
            if rules.get("multiple_of_average"):
                alt.append(f"{rules['multiple_of_average']}x the customer's usual spend")
            if rules.get("pct_of_limit"):
                alt.append(f"{rules['pct_of_limit']}% of the credit limit")
            if rules.get("high_risk_mccs"):
                alt.append("a high-risk merchant category")
            trig.append(parts[0] + (" that is also " + " or ".join(alt) if alt else ""))
            lines.append("Goal: confirm the transaction. Genuine: confirm_transaction_genuine. "
                         "Not theirs: report_transaction_fraud, which blocks the card for good.")
        elif ctype == "CARD_ACTIVATION":
            trig.append(f"a card was issued {rules.get('min_days_since_issue', 3)} to "
                        f"{rules.get('max_days_since_issue', 60)} days ago and is not activated")
            lines.append("Goal: activate the card with activate_card_on_call once the customer "
                         "confirms they have it.")
        elif ctype == "OFFER_INTIMATION":
            trig.append("staff start offer calls for generated offers")
            lines.append("Goal: explain the offer; accept_offer on a clear yes, decline_offer "
                         "otherwise.")
        elif ctype == "PRE_DUE_REMINDER":
            trig.append(f"payment is due in {rules.get('days_before_due')} days and at least "
                        f"{_inr(rules.get('min_unpaid_amount_paise') or 0)} is unpaid")
        elif ctype == "COLLECTIONS_OTS":
            trig.append(f"the account is overdue in {', '.join(rules.get('target_buckets') or [])}")
        if trig:
            lines.append("Called when: " + "; ".join(trig) + ".")
        win = rules.get("calling_window_ist") or {}
        if win:
            lines.append(f"Call only between {win.get('start')} and {win.get('end')} IST.")
        if rules.get("max_attempts"):
            lines.append(f"At most {rules['max_attempts']} attempts per case.")
    elif category == "OFFER":
        otype = str(rules.get("offer_type") or "").upper()
        lines.append(f"{otype.replace('_', ' ').title()} offer — {policy_name or policy_code}"
                     + (f" ({policy_code})" if policy_code and policy_name else ""))
        checks = eligibility_lines(rules.get("gating_criteria") or {})
        if checks:
            lines.append("Generated only for accounts where:")
            lines += [f"  - {c}" for c in checks]
        lines.append(f"Open for {rules.get('validity_days', 30)} days after it is generated. "
                     "Customers with an open care signal are skipped.")
    elif category == "SUPPORT":
        lines.append(f"[{rules.get('applies_to_category')} / {rules.get('catalogue_code')}] "
                     f"{policy_name or policy_code}")
    instructions = str(rules.get("agent_instructions") or "").strip()
    if instructions:
        lines.append("Instructions: " + instructions)
    return {"agents": agents_for(category, rules, owners), "text": "\n".join(lines)}
