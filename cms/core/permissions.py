"""Which role permission each write endpoint needs.

One table, enforced once in the auth middleware when ``CMS_ENFORCE_RBAC`` is on.
A write route that is missing from the table is refused, so a new endpoint cannot
ship without an authorisation decision (``test_route_permissions`` checks the
table covers every route).

Each rule lists the ``(module, feature)`` pairs that allow it; any one is enough.
``READ`` marks POSTs that only compute or preview and change nothing.
"""
from __future__ import annotations

import re

READ: tuple = ()

# (method, path relative to the API prefix, allowed (module, feature) pairs)
_RULES: list[tuple[str, str, tuple]] = [
    # customers and accounts
    ("POST", "/cms/v1/relationships", (("admin", "manage_access"),)),
    ("POST", "/cms/v1/customers", (("admin", "manage_access"),)),
    ("POST", "/cms/v1/customers/{}/addresses", (("support", "contact_update"),)),
    ("POST", "/cms/v1/customers/{}/ovds", (("support", "contact_update"),)),
    ("POST", "/cms/v1/customers/{}/consents", (("support", "contact_update"),)),
    ("POST", "/cms/v1/accounts/{}/otp/email-change", (("support", "contact_update"),)),
    # offers
    ("POST", "/cms/v1/offers/generate", (("offers", "generate_offers"),)),
    ("POST", "/cms/v1/offers/campaign", (("offers", "run_offer_campaign"),)),
    ("POST", "/cms/v1/offers/{}/accept", (("offers", "decide_offers"),)),
    ("POST", "/cms/v1/offers/{}/decline", (("offers", "decide_offers"),)),
    ("POST", "/cms/v1/accounts/{}/otp/email-change/verify", (("support", "contact_update"),)),
    ("PUT", "/cms/v1/accounts/{}/language", (("support", "contact_update"),)),
    ("POST", "/cms/v1/accounts/{}/signals", (("support", "view_details"),)),
    ("POST", "/cms/v1/signals/{}/resolve", (("requests", "update_request"), ("operations", "approve_nstp"))),
    ("POST", "/cms/v1/customers/{}/beneficiaries", (("support", "surplus_withdrawal"),)),
    ("POST", "/cms/v1/accounts", (("admin", "manage_access"),)),
    ("POST", "/cms/v1/accounts/{}/upi-handles", (("support", "channel_controls"),)),
    ("PATCH", "/cms/v1/upi-handles/{}", (("support", "channel_controls"),)),
    ("POST", "/cms/v1/accounts/{}/limits", (("support", "limit_increase"), ("support", "limit_decrease"))),
    ("POST", "/cms/v1/accounts/{}/close", (("support", "account_closure"),)),
    ("PATCH", "/cms/v1/accounts/{}/status", (("operations", "bank_closure"),)),
    ("POST", "/cms/v1/accounts/{}/cards", (("support", "addon_card"), ("support", "supplementary_card"))),
    ("POST", "/cms/v1/cards/{}/activate", (("support", "card_lock"),)),
    ("PATCH", "/cms/v1/cards/{}/controls", (("support", "channel_controls"),)),
    ("POST", "/cms/v1/cards/{}/replace", (("support", "card_replacement"),)),
    ("POST", "/cms/v1/cards/{}/block", (("support", "card_block"), ("support", "card_lock"))),
    ("POST", "/cms/v1/cards/{}/unblock", (("support", "card_block"), ("support", "card_lock"))),
    ("POST", "/cms/v1/cards/{}/pin/reset", (("support", "card_lock"),)),
    ("POST", "/cms/v1/accounts/{}/block", (("blocks", "apply_temp_block"), ("blocks", "apply_perm_block"))),
    ("POST", "/cms/v1/accounts/{}/unblock", (("blocks", "remove_block"),)),
    ("POST", "/cms/v1/accounts/{}/block-codes", (("blocks", "apply_temp_block"), ("blocks", "apply_perm_block"))),
    ("DELETE", "/cms/v1/applied-block-codes/{}", (("blocks", "remove_block"),)),
    # access control
    ("PUT", "/cms/v1/admin/access/{}", (("admin", "manage_access"),)),
    ("POST", "/cms/v1/admin/roles", (("admin", "manage_access"),)),
    ("PUT", "/cms/v1/admin/roles/{}", (("admin", "manage_access"),)),
    ("POST", "/cms/v1/admin/teams", (("admin", "manage_access"),)),
    ("PUT", "/cms/v1/admin/teams/{}", (("admin", "manage_access"),)),
    ("POST", "/cms/v1/admin/users", (("admin", "manage_access"),)),
    ("PUT", "/cms/v1/admin/users/{}", (("admin", "manage_access"),)),
    ("POST", "/cms/v1/teams", (("admin", "manage_access"),)),
    ("POST", "/cms/v1/teams/{}/members", (("admin", "manage_access"),)),
    ("POST", "/cms/v1/users", (("admin", "manage_access"),)),
    # money movement
    ("POST", "/cms/v1/admin/operations/direct-settlement", (("operations", "create_settlement"),)),
    ("POST", "/cms/v1/accounts/{}/authorisations", (("operations", "create_settlement"),)),
    ("POST", "/cms/v1/authorisations/{}/settle", (("operations", "create_settlement"),)),
    ("POST", "/cms/v1/settlements/{}/refund", (("operations", "create_settlement"),)),
    ("POST", "/cms/v1/settlements/{}/reverse", (("operations", "create_settlement"),)),
    ("POST", "/cms/v1/accounts/{}/surplus/payout", (("operations", "approve_nstp"),)),
    ("POST", "/cms/v1/accounts/{}/bills/run", (("batch", "run_batch"),)),
    ("POST", "/cms/v1/bills/mark-overdue", (("batch", "run_batch"),)),
    ("POST", "/cms/v1/accounts/{}/repayments", (("support", "post_payment"), ("operations", "record_repayment"))),
    ("POST", "/cms/v1/accounts/{}/allocations", (("operations", "record_repayment"),)),
    ("POST", "/cms/v1/accounts/{}/fees", (("operations", "post_fee"),)),
    ("POST", "/cms/v1/fees/{}/waive", (("support", "log_waiver"), ("operations", "approve_nstp"))),
    ("POST", "/cms/v1/interest-entries/{}/waive", (("support", "emi_interest_waiver"), ("operations", "approve_nstp"))),
    ("POST", "/cms/v1/accounts/{}/loans", (("support", "emi_conversion"),)),
    ("POST", "/cms/v1/accounts/{}/loans/quotes", READ),
    ("POST", "/cms/v1/accounts/{}/loans/disburse", (("support", "emi_conversion"),)),
    ("POST", "/cms/v1/loans/{}/installments/{}/post", (("batch", "run_batch"),)),
    ("POST", "/cms/v1/loans/{}/foreclosure-quotes", READ),
    ("POST", "/cms/v1/foreclosures/{}/execute", (("support", "emi_conversion"), ("operations", "approve_nstp"))),
    ("POST", "/cms/v1/loans/{}/cancel", (("support", "emi_conversion"), ("operations", "approve_nstp"))),
    ("POST", "/cms/v1/accounts/{}/rewards/redeem", (("support", "rewards"),)),
    # delinquency and collections
    ("POST", "/cms/v1/accounts/{}/delinquency/run", (("batch", "run_batch"),)),
    ("POST", "/cms/v1/delinquency/run", (("batch", "run_batch"),)),
    ("POST", "/cms/v1/operations/ots-case", (("collections", "offer_ots"),)),
    ("POST", "/cms/v1/accounts/{}/write-off", (("collections", "write_off"), ("operations", "bank_closure"))),
    ("POST", "/cms/v1/collections/accounts/{}/contacts", (("collections", "log_contact"),)),
    ("POST", "/cms/v1/collections/accounts/{}/notes", (("collections", "log_contact"),)),
    ("POST", "/cms/v1/collections/accounts/{}/ptp", (("collections", "record_ptp"),)),
    ("POST", "/cms/v1/collections/accounts/{}/assign", (("collections", "assign_collector"),)),
    ("POST", "/cms/v1/collections/accounts/{}/ots", (("collections", "offer_ots"),)),
    ("POST", "/cms/v1/collections/accounts/{}/write-off", (("collections", "write_off"),)),
    # configuration
    ("POST", "/cms/v1/clients", (("programs", "create_program"),)),
    ("POST", "/cms/v1/products", (("programs", "create_program"),)),
    ("POST", "/cms/v1/programs", (("programs", "create_program"),)),
    ("POST", "/cms/v1/programs/{}/activate", (("programs", "activate_program"),)),
    ("POST", "/cms/v1/programs/{}/policies", (("policies", "create_policy"), ("agent-policies", "create_agent_policy"))),
    ("POST", "/cms/v1/policies/{}/activate", (("policies", "activate_policy"), ("agent-policies", "activate_agent_policy"))),
    ("POST", "/cms/v1/policies/{}/reject", (("policies", "activate_policy"), ("agent-policies", "activate_agent_policy"))),
    ("POST", "/cms/v1/policies/agent-brief/preview", READ),
    ("POST", "/cms/v1/validation/authorise-action", READ),
    # batch and sandbox
    ("POST", "/cms/v1/jobs/run-eod", (("batch", "run_batch"),)),
    ("POST", "/cms/v1/jobs/run-sod", (("batch", "run_batch"),)),
    ("POST", "/cms/v1/jobs/run-day", (("batch", "run_batch"),)),
    ("POST", "/cms/v1/simulations", (("simulator", "run_simulator"),)),
    ("POST", "/cms/v1/simulations/workflows/run", (("simulator", "run_simulator"),)),
    ("POST", "/cms/v1/simulations/{}/accounts", (("simulator", "run_simulator"),)),
    ("POST", "/cms/v1/simulations/{}/transactions", (("simulator", "run_simulator"),)),
    ("POST", "/cms/v1/simulations/{}/loans", (("simulator", "run_simulator"),)),
    ("POST", "/cms/v1/simulations/{}/advance", (("simulator", "run_simulator"),)),
    # disputes
    ("POST", "/cms/v1/accounts/{}/disputes", (("support", "raise_chargeback"),)),
    ("POST", "/cms/v1/disputes/{}/provisional-credit", (("disputes", "manage_disputes"), ("operations", "manage_chargebacks"))),
    ("POST", "/cms/v1/disputes/{}/advance", (("disputes", "manage_disputes"), ("operations", "manage_chargebacks"))),
    ("POST", "/cms/v1/disputes/{}/resolve", (("disputes", "manage_disputes"), ("operations", "manage_chargebacks"))),
    ("POST", "/cms/v1/disputes/{}/form", (("support", "raise_chargeback"), ("disputes", "manage_disputes"))),
    # requests and queries
    ("POST", "/cms/v1/accounts/{}/queries", (("support", "view_details"),)),
    ("POST", "/cms/v1/accounts/{}/service-requests", (("support", "view_details"), ("requests", "raise_request"))),
    ("POST", "/cms/v1/service-requests/{}/resolve", (("operations", "approve_nstp"),)),
    ("POST", "/cms/v1/bills/{}/email", (("support", "statement_email"), ("comms", "resend_statement"))),
    ("POST", "/crm/v1/service-requests", (("support", "view_details"), ("requests", "raise_request"))),
    ("PATCH", "/crm/v1/service-requests/{}", (("requests", "update_request"),)),
    ("POST", "/crm/v1/service-requests/{}/assign", (("requests", "assign_request"),)),
    ("POST", "/crm/v1/service-requests/{}/escalate", (("requests", "escalate_request"),)),
    ("POST", "/crm/v1/service-requests/{}/notes", (("requests", "update_request"),)),
    ("POST", "/crm/v1/service-requests/bulk-resolve", (("operations", "bulk_approve"),)),
    # voice agents and outbound calls
    ("POST", "/cms/v1/unhold/policy-check", READ),
    ("POST", "/cms/v1/unhold/chat", (("agents", "view_agents"), ("support", "view_details"))),
    ("POST", "/cms/v1/unhold/service-requests", (("agents", "view_agents"), ("support", "view_details"))),
    ("POST", "/cms/v1/unhold/sessions/{}/evaluate", (("agents", "view_agents"), ("support", "view_details"),
                                                     ("cv-sessions", "evaluate_sessions"),
                                                     ("of-sessions", "evaluate_sessions"))),
    ("POST", "/cms/v1/unhold/campaigns/run", (("agents", "view_agents"),)),
    ("POST", "/cms/v1/unhold/campaigns/tasks/{}/call", (("agents", "view_agents"),)),
    ("POST", "/cms/v1/unhold/campaigns/tasks/{}/outcome", (("agents", "view_agents"),)),
    ("POST", "/cms/v1/unhold/campaigns/tasks/{}/beneficiary",
     (("support", "surplus_withdrawal"), ("agents", "view_agents"))),
    # prompts and agent versions: author and approver are different permissions
    ("POST", "/cms/v1/unhold/prompts/components", (("agents", "edit_prompts"),)),
    ("PUT", "/cms/v1/unhold/prompts/components/{}", (("agents", "edit_prompts"),)),
    ("POST", "/cms/v1/unhold/prompts/components/{}/publish", (("agents", "edit_prompts"),)),
    ("POST", "/cms/v1/unhold/agents/{}/versions", (("agents", "edit_prompts"),)),
    ("POST", "/cms/v1/unhold/agent-versions/{}/validate", (("agents", "edit_prompts"),)),
    ("POST", "/cms/v1/unhold/agent-versions/{}/eval", (("agents", "edit_prompts"),)),
    ("POST", "/cms/v1/unhold/agent-versions/{}/activate", (("agents", "activate_version"),)),
    ("POST", "/cms/v1/unhold/agents/{}/rollback", (("agents", "activate_version"),)),
    ("POST", "/cms/v1/unhold/prompts/preview", (("agents", "view_agents"),)),
    # evaluations: a scripted run is free, a live run (real model, costs money) is its own feature,
    # which the route checks as well
    ("POST", "/cms/v1/unhold/evals/jobs", (("evals", "run_evals"), ("evals", "run_evals_live"))),
    ("POST", "/cms/v1/unhold/evals/jobs/{}/cancel", (("evals", "run_evals"), ("evals", "run_evals_live"))),
    # telephony connector (Twilio Programmable Voice + Media Streams)
    ("POST", "/cms/v1/telephony/twilio/inbound", READ),
    ("POST", "/cms/v1/telephony/twilio/status", READ),
    ("POST", "/cms/v1/telephony/twilio/outbound", (("agents", "view_agents"),)),
    # product-offer voice agents and campaigns
    ("POST", "/cms/v1/of/agents", (("of-studio", "edit_agents"),)),
    ("PATCH", "/cms/v1/of/agents/{}", (("of-studio", "edit_agents"),)),
    ("PUT", "/cms/v1/of/agents/{}/config/{}", (("of-studio", "edit_agents"),)),
    ("POST", "/cms/v1/of/agents/{}/clone", (("of-studio", "edit_agents"),)),
    ("POST", "/cms/v1/of/agents/{}/archive", (("of-studio", "edit_agents"),)),
    ("POST", "/cms/v1/of/versions/{}/test", (("of-studio", "edit_agents"),)),
    ("POST", "/cms/v1/of/versions/{}/submit", (("of-studio", "edit_agents"),)),
    ("POST", "/cms/v1/of/versions/{}/decision", (("of-studio", "approve_agents"),)),
    ("POST", "/cms/v1/of/versions/{}/publish", (("of-studio", "publish_agents"),)),
    ("POST", "/cms/v1/of/campaigns", (("of-campaigns", "edit_campaigns"),)),
    ("PATCH", "/cms/v1/of/campaigns/{}", (("of-campaigns", "edit_campaigns"),)),
    ("POST", "/cms/v1/of/campaigns/{}/preview", READ),
    ("POST", "/cms/v1/of/campaigns/{}/submit", (("of-campaigns", "edit_campaigns"),)),
    ("POST", "/cms/v1/of/campaigns/{}/decision", (("of-campaigns", "approve_campaigns"),)),
    ("POST", "/cms/v1/of/campaigns/{}/launch", (("of-campaigns", "launch_campaigns"),)),
    ("POST", "/cms/v1/of/campaigns/{}/state", (("of-campaigns", "launch_campaigns"),)),
    ("POST", "/cms/v1/of/campaigns/{}/run-slot", (("of-campaigns", "launch_campaigns"),)),
    ("POST", "/cms/v1/of/calls", (("of-footprint", "place_calls"),)),
    ("POST", "/cms/v1/of/calls/{}/turn", (("of-footprint", "place_calls"),)),
    ("POST", "/cms/v1/of/calls/{}/end", (("of-footprint", "place_calls"),)),
    # collections voice agents and campaigns
    ("POST", "/cms/v1/cv/agents", (("cv-studio", "edit_agents"),)),
    ("PATCH", "/cms/v1/cv/agents/{}", (("cv-studio", "edit_agents"),)),
    ("PUT", "/cms/v1/cv/agents/{}/config/{}", (("cv-studio", "edit_agents"),)),
    ("POST", "/cms/v1/cv/agents/{}/clone", (("cv-studio", "edit_agents"),)),
    ("POST", "/cms/v1/cv/agents/{}/archive", (("cv-studio", "edit_agents"),)),
    ("POST", "/cms/v1/cv/versions/{}/test", (("cv-studio", "edit_agents"),)),
    ("POST", "/cms/v1/cv/versions/{}/submit", (("cv-studio", "edit_agents"),)),
    ("POST", "/cms/v1/cv/versions/{}/decision", (("cv-studio", "approve_agents"),)),
    ("POST", "/cms/v1/cv/versions/{}/publish", (("cv-studio", "publish_agents"),)),
    ("POST", "/cms/v1/cv/campaigns", (("cv-campaigns", "edit_campaigns"),)),
    ("PATCH", "/cms/v1/cv/campaigns/{}", (("cv-campaigns", "edit_campaigns"),)),
    ("POST", "/cms/v1/cv/campaigns/{}/preview", READ),
    ("POST", "/cms/v1/cv/campaigns/{}/submit", (("cv-campaigns", "edit_campaigns"),)),
    ("POST", "/cms/v1/cv/campaigns/{}/decision", (("cv-campaigns", "approve_campaigns"),)),
    ("POST", "/cms/v1/cv/campaigns/{}/launch", (("cv-campaigns", "launch_campaigns"),)),
    ("POST", "/cms/v1/cv/campaigns/{}/state", (("cv-campaigns", "launch_campaigns"),)),
    ("POST", "/cms/v1/cv/campaigns/{}/run-slot", (("cv-campaigns", "launch_campaigns"),)),
    # Ringing a customer's consumer app is how a collections or offer test call is placed.
    ("POST", "/cms/v1/unhold/outbound/ring", (("cv-footprint", "place_calls"), ("of-footprint", "place_calls"))),
    ("POST", "/cms/v1/cv/calls", (("cv-footprint", "place_calls"),)),
    ("POST", "/cms/v1/cv/calls/{}/turn", (("cv-footprint", "place_calls"),)),
    ("POST", "/cms/v1/cv/calls/{}/end", (("cv-footprint", "place_calls"),)),
]

WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _compile(path: str) -> re.Pattern:
    parts = [re.escape(p) for p in path.split("{}")]
    return re.compile("^" + "[^/]+".join(parts) + "/?$")


# Literal segments win over placeholders (".../agent-brief/preview" before ".../{}/reject").
_COMPILED = sorted(((m, _compile(p), p, allowed) for m, p, allowed in _RULES),
                   key=lambda r: r[2].count("{}"))


class Unmapped(LookupError):
    """A write route with no rule: refused under RBAC."""


def rule_for(method: str, api_path: str) -> tuple | None:
    """The allowed pairs for a write call, or None for a read. Raises Unmapped."""
    method = method.upper()
    if method not in WRITE_METHODS:
        return None
    for m, pattern, _, allowed in _COMPILED:
        if m == method and pattern.match(api_path):
            return allowed
    raise Unmapped(f"{method} {api_path}")


def allowed(permissions: dict[str, dict], pairs: tuple) -> bool:
    if not pairs:
        return True
    for module, feature in pairs:
        mod = permissions.get(module) or {}
        if mod.get("enabled") and (mod.get("features") or {}).get(feature):
            return True
    return False


def has_any_permission(permissions: dict[str, dict] | None) -> bool:
    """True iff at least one module is enabled with at least one enabled feature."""
    if not permissions:
        return False
    for mod in permissions.values():
        if isinstance(mod, dict) and mod.get("enabled"):
            feats = mod.get("features") or {}
            if any(bool(v) for v in feats.values()):
                return True
    return False


# Read-endpoint module guards (checked under CMS_ENFORCE_RBAC=1).
_READ_RULES: list[tuple[re.Pattern, tuple]] = [
    (re.compile(r"^/cms/v1/admin/(?:roles|teams|users|matrix)(?:/|$)"), (("admin", "manage_access"),)),
    (re.compile(r"^/cms/v1/audit(?:/|$)"), (("audit", "view_audit"),)),
    (re.compile(r"^/cms/v1/collections(?:/|$)"), (("collections", "view_collections"),)),
    (re.compile(r"^/cms/v1/disputes(?:/|$)"), (("disputes", "view_disputes"), ("support", "view_details"))),
    (re.compile(r"^/cms/v1/offers(?:/|$)"), (("offers", "view_offers"), ("support", "view_details"))),
    (re.compile(r"^/cms/v1/communications(?:/|$)"), (("comms", "view_comms"), ("support", "view_details"))),
    (re.compile(r"^/cms/v1/simulations(?:/|$)"), (("simulator", "view_simulator"),)),
    (re.compile(r"^/cms/v1/jobs(?:/|$)"), (("batch", "view_batch"),)),
    (re.compile(r"^/cms/v1/unhold/sessions(?:/|$)"), (("calls", "view_sessions"), ("agents", "view_agents"))),
    (re.compile(r"^/cms/v1/unhold/evals(?:/|$)"), (("evals", "view_evals"),)),
    (re.compile(r"^/cms/v1/unhold/footprint(?:/|$)"), (("footprint", "view_footprint"), ("agents", "view_agents"))),
    (re.compile(r"^/cms/v1/unhold(?:/|$)"), (("agents", "view_agents"), ("calls", "view_sessions"), ("footprint", "view_footprint"))),
    (re.compile(r"^/cms/v1/home(?:/|$)"), (("home", "view_home"),)),
    (re.compile(r"^/crm/v1/service-requests(?:/|$)"), (("requests", "view_requests"), ("operations", "view_queue"), ("support", "view_details"))),
]

_PUBLIC_PATHS = (
    re.compile(r"^/cms/v1/health/?$"),
    re.compile(r"^/cms/v1/telephony/twilio/(?:inbound|status)/?$"),
    # Console sign-in and sign-out run before anyone holds a role; the route checks
    # the credentials itself. Without this, enforced RBAC refused every sign-in.
    re.compile(r"^/cms/v1/admin/auth/(?:login|logout)/?$"),
)


def is_public_or_self_access(method: str, api_path: str, actor: str) -> bool:
    for pat in _PUBLIC_PATHS:
        if pat.match(api_path):
            return True
    if method.upper() == "GET" and api_path.rstrip("/") == f"/cms/v1/admin/access/{actor}":
        return True
    return False


def read_rule_for(api_path: str) -> tuple | None:
    for pat, pairs in _READ_RULES:
        if pat.match(api_path):
            return pairs
    return None


def rules() -> list[tuple[str, str, tuple]]:
    return list(_RULES)
