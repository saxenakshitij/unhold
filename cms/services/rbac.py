"""Admin User Access Management (RBAC): Roles, Teams, and Users.

Rules enforced here:
- Every Role defines module-level On/Off toggles and per-feature permissions.
- Every Team is assigned a single Role shared by all its members.
- Every User either belongs to a Team (inheriting that Team's Role) OR has a
  Direct Role assigned — NEVER both (USER_IN_TEAM_NO_DIRECT_ROLE).
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.core.errors import Conflict, NotFound
from cms.core.ids import new
from cms.models import AccessRole, AccessTeam, AccessUser

DASHBOARDS: list[dict[str, str]] = [
    {"key": "work", "label": "Work", "description": "Account 360, Service Requests, Approvals, Collections, Disputes, Offers, and Account Blocks"},
    {"key": "configure", "label": "Configure", "description": "Programs, Deterministic Policies, Access Control, Block Codes, Batch & Statement E-mails"},
    {"key": "inbound_agents", "label": "Inbound Agents",
     "description": "Inbound Voice Agents, Voice Footprint, Voice Sessions, and Agent Policies"},
    {"key": "outbound_agents", "label": "Outbound Agents",
     "description": "Unified Outbound Voice Agents, Voice Footprint, Voice Sessions, and Campaigns & Policies (Collections & Offers)"},
    {"key": "sandbox", "label": "Simulate", "description": "Book Simulator driven by the real EOD/SOD batch"},
]

MODULES: list[dict[str, Any]] = [
    {
        "key": "support",
        "dashboard": "work",
        "label": "Account 360",
        "description": "Single-account support context, queries, and customer actions",
        "features": [
            {"key": "view_details", "label": "View Details"},
            {"key": "post_payment", "label": "Post Payment"},
            {"key": "log_waiver", "label": "Log Waiver"},
            {"key": "emi_interest_waiver", "label": "Waive EMI Interest"},
            {"key": "emi_conversion", "label": "Convert to EMI"},
            {"key": "limit_increase", "label": "Credit Limit Increase"},
            {"key": "limit_decrease", "label": "Credit Limit Decrease"},
            {"key": "account_closure", "label": "Account Closure"},
            {"key": "card_block", "label": "Card Block (Temp / Perm)"},
            {"key": "card_lock", "label": "Card Lock / Unlock"},
            {"key": "card_pin", "label": "Send PIN-set Link"},
            {"key": "card_replacement", "label": "Card Replacement"},
            {"key": "supplementary_card", "label": "Supplementary Card"},
            {"key": "addon_card", "label": "Add-On Card"},
            {"key": "channel_controls", "label": "Channel Controls"},
            {"key": "raise_chargeback", "label": "Raise Chargeback"},
            {"key": "surplus_withdrawal", "label": "Surplus Withdrawal to Bank"},
            {"key": "statement_email", "label": "E-mail / Download Statement"},
            {"key": "contact_update", "label": "Update Contact & Address"},
            {"key": "rewards", "label": "Redeem Rewards"},
        ],
    },
    {
        "key": "requests",
        "dashboard": "work",
        "label": "Service Requests",
        "description": "Service request register, assignment, SLA and escalation",
        "features": [
            {"key": "view_requests", "label": "View Details"},
            {"key": "raise_request", "label": "Raise Request"},
            {"key": "update_request", "label": "Update Status & Remarks"},
            {"key": "assign_request", "label": "Assign Team / Owner"},
            {"key": "escalate_request", "label": "Escalate"},
        ],
    },
    {
        "key": "operations",
        "dashboard": "work",
        "label": "Approvals & Back Office",
        "description": "Client-wide NSTP approval queue and direct back-office postings",
        "features": [
            {"key": "view_queue", "label": "View Queue"},
            {"key": "approve_nstp", "label": "Approve or Reject NSTP"},
            {"key": "bulk_approve", "label": "Bulk Approve / Reject"},
            {"key": "manage_chargebacks", "label": "Advance & Resolve Chargebacks"},
            {"key": "create_settlement", "label": "Create Direct Settlement"},
            {"key": "post_fee", "label": "Post Fee or Charge"},
            {"key": "record_repayment", "label": "Record Repayment"},
            {"key": "bank_closure", "label": "Bank Closure & Write-Off"},
        ],
    },
    {
        "key": "collections",
        "dashboard": "work",
        "label": "Collections",
        "description": "Delinquent accounts: ownership, contact log, promises to pay, OTS and write-off",
        "features": [
            {"key": "view_collections", "label": "View Delinquent Accounts"},
            {"key": "log_contact", "label": "Log Contact & Notes"},
            {"key": "record_ptp", "label": "Record Promise to Pay"},
            {"key": "assign_collector", "label": "Assign Collector"},
            {"key": "offer_ots", "label": "Offer One-Time Settlement"},
            {"key": "write_off", "label": "Write Off Account"},
        ],
    },
    {
        "key": "disputes",
        "dashboard": "work",
        "label": "Disputes",
        "description": "Client-wide chargeback register, stages, provisional credit and resolution",
        "features": [
            {"key": "view_disputes", "label": "View Disputes"},
            {"key": "manage_disputes", "label": "Advance, Credit & Resolve"},
        ],
    },
    {
        "key": "blocks",
        "dashboard": "work",
        "label": "Account Blocks",
        "description": "Accounts with active block codes, and their effective restrictions",
        "features": [
            {"key": "view_blocks", "label": "View Details"},
            {"key": "apply_temp_block", "label": "Apply Temporary Block"},
            {"key": "apply_perm_block", "label": "Apply Permanent Block"},
            {"key": "remove_block", "label": "Remove Temporary Block"},
        ],
    },
    {
        "key": "programs",
        "dashboard": "configure",
        "label": "Programs",
        "description": "Credit programs, configuration, and maker-checker activation",
        "features": [
            {"key": "view_programs", "label": "View Programs"},
            {"key": "create_program", "label": "Maker: Draft New Program"},
            {"key": "activate_program", "label": "Checker: Approve & Activate Program"},
        ],
    },
    {
        "key": "policies",
        "dashboard": "configure",
        "label": "Policies",
        "description": "Policies attached to a program, versions, diffs and maker-checker activation",
        "features": [
            {"key": "view_policies", "label": "View Policies"},
            {"key": "create_policy", "label": "Maker: Draft New Policy Version"},
            {"key": "activate_policy", "label": "Checker: Approve & Activate Policy Version"},
        ],
    },
    {
        "key": "block-defs",
        "dashboard": "configure",
        "label": "Block Code Definitions",
        "description": "Program-wise block code definitions and function matrices",
        "features": [
            {"key": "view_block_defs", "label": "View Block Code Definitions"},
        ],
    },
    {
        "key": "admin",
        "dashboard": "configure",
        "label": "Access Control",
        "description": "Users, roles, teams, permission matrix and change log",
        "features": [
            {"key": "manage_access", "label": "Manage Access Control"},
        ],
    },
    {
        "key": "batch",
        "dashboard": "configure",
        "label": "Batch & Events",
        "description": "Day types, EOD / SOD job runs and the event outbox",
        "features": [
            {"key": "view_batch", "label": "View Details"},
            {"key": "run_batch", "label": "Run EOD / SOD"},
        ],
    },
    {
        "key": "comms", "dashboard": "configure", "label": "Statement E-mails",
        "description": "Statement e-mail delivery log",
        "features": [
            {"key": "view_comms", "label": "View Delivery Log"},
            {"key": "resend_statement", "label": "Re-send Statement"},
        ],
    },
    {
        "key": "offers", "dashboard": "work", "label": "Offers",
        "description": "Pre-approved limit increase, EMI and personal loan offers and their calls",
        "features": [
            {"key": "view_offers", "label": "View Offers"},
            {"key": "generate_offers", "label": "Generate Offers"},
            {"key": "run_offer_campaign", "label": "Start Offer Calls"},
            {"key": "decide_offers", "label": "Accept or Decline for a Customer"},
        ],
    },
    {
        "key": "cv-studio", "dashboard": "outbound_agents", "label": "Voice Agents (Collections)",
        "description": "Create, configure, test and publish collections voice agents & bank settings",
        "features": [
            {"key": "view_agents", "label": "View Agents"},
            {"key": "edit_agents", "label": "Create, Edit, Test and Submit Agents"},
            {"key": "approve_agents", "label": "Approve or Reject Agent Versions"},
            {"key": "publish_agents", "label": "Publish Approved Versions"},
        ],
    },
    {
        "key": "cv-footprint", "dashboard": "outbound_agents", "label": "Voice Footprint (Collections)",
        "description": "Place live internet calls or ring consumer app for collections campaigns",
        "features": [{"key": "view_footprint", "label": "View Voice Footprint"},
                     {"key": "place_calls", "label": "Start Calls"}],
    },
    {
        "key": "cv-sessions", "dashboard": "outbound_agents", "label": "Voice Sessions (Collections)",
        "description": "Collections campaign recordings, transcripts, outcomes, mood and human QA",
        "features": [{"key": "view_sessions", "label": "View Sessions"},
                     {"key": "evaluate_sessions", "label": "Rate Sessions (Human QA)"}],
    },
    {
        "key": "cv-campaigns", "dashboard": "outbound_agents", "label": "Campaigns & Policies (Collections)",
        "description": "Create, approve, launch, monitor, pause and stop collections campaigns",
        "features": [
            {"key": "view_campaigns", "label": "View Campaigns"},
            {"key": "edit_campaigns", "label": "Create, Edit and Submit Campaigns"},
            {"key": "approve_campaigns", "label": "Approve, Reject or Send Back"},
            {"key": "launch_campaigns", "label": "Launch, Pause, Resume, Stop and Run Calling Slots"},
        ],
    },
    {
        "key": "of-studio", "dashboard": "outbound_agents", "label": "Voice Agents (Offers)",
        "description": "Create, configure, test and publish product-offer voice agents & offer setup",
        "features": [
            {"key": "view_agents", "label": "View Agents"},
            {"key": "edit_agents", "label": "Create, Edit, Test and Submit Agents"},
            {"key": "approve_agents", "label": "Approve or Reject Agent Versions"},
            {"key": "publish_agents", "label": "Publish Approved Versions"},
        ],
    },
    {
        "key": "of-footprint", "dashboard": "outbound_agents", "label": "Voice Footprint (Offers)",
        "description": "Place live internet calls or ring consumer app for offer campaigns",
        "features": [{"key": "view_footprint", "label": "View Voice Footprint"},
                     {"key": "place_calls", "label": "Start Calls"}],
    },
    {
        "key": "of-sessions", "dashboard": "outbound_agents", "label": "Voice Sessions (Offers)",
        "description": "Offer campaign recordings, transcripts, intents, mood and human QA",
        "features": [{"key": "view_sessions", "label": "View Sessions"},
                     {"key": "evaluate_sessions", "label": "Rate Sessions (Human QA)"}],
    },
    {
        "key": "of-campaigns", "dashboard": "outbound_agents", "label": "Campaigns & Policies (Offers)",
        "description": "Create, approve, launch, monitor, pause and stop product-offer campaigns",
        "features": [
            {"key": "view_campaigns", "label": "View Campaigns"},
            {"key": "edit_campaigns", "label": "Create, Edit and Submit Campaigns"},
            {"key": "approve_campaigns", "label": "Approve, Reject or Send Back"},
            {"key": "launch_campaigns", "label": "Launch, Pause, Resume, Stop and Run Calling Slots"},
        ],
    },
    {
        "key": "prompts", "dashboard": "inbound_agents", "label": "Agent Prompts (Inbound)",
        "description": "Prompt components, agent versions, eval runs and their release (the harness agents)",
        "features": [{"key": "view_prompts", "label": "View Prompts and Versions"}],
    },
    {
        "key": "evals", "dashboard": "inbound_agents", "label": "Agent Evals (Inbound)",
        "description": "Evaluation runs of the voice agents: results, failures and comparisons; start scripted or live runs",
        "features": [
            {"key": "view_evals", "label": "View Evaluation Runs"},
            {"key": "run_evals", "label": "Start a Scripted Run (free)"},
            {"key": "run_evals_live", "label": "Start a Live Run (uses the real model, costs money)"},
        ],
    },
    {
        "key": "agents", "dashboard": "inbound_agents", "label": "Voice Agents (Inbound)",
        "description": "Inbound coordinator & specialist voice agent roster, outbound campaigns and the ADK console",
        "features": [
            {"key": "view_agents", "label": "View Agents"},
            {"key": "edit_prompts", "label": "Draft Prompts & Agent Versions"},
            {"key": "activate_version", "label": "Activate Agent Versions"},
        ],
    },
    {
        "key": "footprint", "dashboard": "inbound_agents", "label": "Voice Footprint (Inbound)",
        "description": "Inbound live caller studio, estate totals and daily trends",
        "features": [{"key": "view_footprint", "label": "View Footprint"}],
    },
    {
        "key": "calls", "dashboard": "inbound_agents", "label": "Voice Sessions (Inbound)",
        "description": "Inbound call recordings, transcripts, tool actions and human QA",
        "features": [{"key": "view_sessions", "label": "View Sessions"}],
    },
    {
        "key": "agent-policies", "dashboard": "inbound_agents", "label": "Agent Policies (Inbound)",
        "description": "Support, waiver, dispute and agentic rules attached to programs",
        "features": [
            {"key": "view_agent_policies", "label": "View Agent Policies"},
            {"key": "create_agent_policy", "label": "Maker: Draft Agent Policy"},
            {"key": "activate_agent_policy", "label": "Checker: Approve & Activate Agent Policy"},
        ],
    },
    {
        "key": "simulator",
        "dashboard": "sandbox",
        "label": "Simulator",
        "description": "Isolated book time-travel sandbox",
        "features": [
            {"key": "view_simulator", "label": "View Details"},
            {"key": "run_simulator", "label": "Create & Advance Books"},
        ],
    },
]


def normalize_permissions(permissions: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    permissions = permissions or {}
    out: dict[str, dict[str, Any]] = {}
    for m in MODULES:
        mk = m["key"]
        incoming = permissions.get(mk) or {}
        mod_enabled = bool(incoming.get("enabled", False))
        in_feats = incoming.get("features") or {}
        out[mk] = {
            "enabled": mod_enabled,
            "features": {
                f["key"]: bool(mod_enabled and in_feats.get(f["key"], False))
                for f in m["features"]
            },
        }
    return out


def _all_perms(enabled: bool = True) -> dict[str, dict[str, Any]]:
    return {
        m["key"]: {
            "enabled": enabled,
            "features": {f["key"]: enabled for f in m["features"]},
        }
        for m in MODULES
    }


def _preset(enabled_modules: set[str], disabled_features: dict[str, set[str]] | None = None):
    disabled_features = disabled_features or {}
    out: dict[str, dict[str, Any]] = {}
    for m in MODULES:
        on = m["key"] in enabled_modules
        off_f = disabled_features.get(m["key"], set())
        out[m["key"]] = {
            "enabled": on,
            "features": {f["key"]: (on and f["key"] not in off_f) for f in m["features"]},
        }
    return out


DEFAULT_ROLES: list[tuple[str, str, str, dict[str, Any]]] = [
    ("ADMIN", "Platform Admin", "Full access across every module and feature", _all_perms(True)),
    ("AGENT", "Support Agent", "Account 360 support, temporary blocks, and service requests",
     _preset({"home", "support", "blocks", "requests", "disputes", "comms", "offers",
              "of-studio", "of-campaigns", "of-footprint", "of-sessions"},
             {"blocks": {"apply_perm_block"}, "disputes": {"manage_disputes"},
              "requests": {"escalate_request"}, "support": {"limit_decrease"},
              "offers": {"generate_offers", "run_offer_campaign"},
              "of-studio": {"approve_agents", "publish_agents"}, "of-campaigns": {"approve_campaigns"}})),
    ("APPROVER", "Operations Approver", "Client-wide NSTP approvals, chargebacks, and direct postings",
     _preset({"home", "support", "operations", "blocks", "batch", "simulator", "requests",
              "disputes", "comms", "policies", "agent-policies", "programs", "offers", "cv-studio",
              "cv-campaigns", "cv-footprint", "cv-sessions", "of-studio", "of-campaigns",
              "of-footprint", "of-sessions"},
             {"blocks": {"apply_perm_block"}, "policies": {"create_policy"},
              "agent-policies": {"create_agent_policy"},
              "cv-studio": {"edit_agents"}, "cv-campaigns": {"edit_campaigns"},
              "of-studio": {"edit_agents"}, "of-campaigns": {"edit_campaigns"}})),
    ("RISK_LEAD", "Risk & Fraud Lead", "Permanent blocks, fraud controls, and chargeback governance",
     _preset({"support", "operations", "blocks", "requests", "disputes",
              "collections", "policies", "agent-policies", "programs"},
             {"operations": {"create_settlement", "post_fee", "record_repayment"},
              "collections": {"write_off", "offer_ots"},
              "agent-policies": {"create_agent_policy", "activate_agent_policy"}})),
    ("COLLECTIONS", "Collections Manager", "Delinquency, ageing, OTS, and collections operations",
     _preset({"home", "support", "operations", "batch", "requests", "collections",
              "disputes", "comms", "agents", "prompts", "calls", "cv-studio", "cv-campaigns",
              "cv-footprint", "cv-sessions"},
             {"operations": {"create_settlement"}, "disputes": {"manage_disputes"},
              "agents": {"edit_prompts", "activate_version"},
              "cv-studio": {"approve_agents"}, "cv-campaigns": {"approve_campaigns"}})),
    ("AGENT_MAKER", "Agent Prompt Maker", "Drafts prompt components and agent versions",
     _preset({"home", "agents", "prompts", "evals", "calls"},
             {"agents": {"activate_version"}, "evals": {"run_evals_live"}})),
    ("AGENT_CHECKER", "Agent Release Checker",
     "Reviews and activates agent versions drafted by someone else",
     _preset({"home", "agents", "prompts", "evals", "calls"},
             {"agents": {"edit_prompts"}, "evals": {"run_evals_live"}})),
    ("COLLECTIONS_AGENT", "Collections Calling Agent", "Works assigned delinquent queues, logs PTPs/notes, and places outbound collections calls",
     _preset({"home", "support", "requests", "collections", "cv-footprint", "cv-sessions"},
             {"support": {"limit_increase", "limit_decrease", "card_block", "account_closure"},
              "requests": {"approve_request", "escalate_request"},
              "collections": {"write_off", "offer_ots", "assign_account"},
              "cv-sessions": {"evaluate_sessions"}})),
    ("OFFERS_MGR", "Offers & Growth Manager", "Generates pre-approved loan/EMI/CLI offers and runs outbound Offer Calls campaigns",
     _preset({"home", "support", "offers", "programs", "of-studio", "of-campaigns",
              "of-footprint", "of-sessions"},
             {"support": {"card_block", "card_lock", "account_closure", "limit_decrease"},
              "programs": {"create_program", "activate_program"},
              "of-studio": {"approve_agents"}, "of-campaigns": {"approve_campaigns"}})),
    ("VOICE_OPS", "AI & Voice Operations Lead", "Manages inbound voice roster, agent policies, outbound studios, and conversational QA",
     _preset({"home", "agents", "evals", "calls", "footprint", "agent-policies", "policies",
              "cv-studio", "cv-campaigns", "cv-footprint", "cv-sessions",
              "of-studio", "of-campaigns", "of-footprint", "of-sessions", "simulator"},
             {"policies": {"create_policy", "activate_policy"},
              "agent-policies": {"activate_agent_policy"}})),
    ("PRODUCT_MAKER", "Program & Policy Maker", "Drafts new programs and new deterministic/support policy versions",
     _preset({"home", "programs", "policies", "agent-policies", "block-defs"},
             {"programs": {"activate_program"}, "policies": {"activate_policy"},
              "agent-policies": {"activate_agent_policy"}})),
    ("PRODUCT_CHECKER", "Program & Policy Checker", "Reviews and activates drafted programs and policy versions",
     _preset({"home", "programs", "policies", "agent-policies", "block-defs"},
             {"programs": {"create_program"}, "policies": {"create_policy"},
              "agent-policies": {"create_agent_policy"}})),
    ("COMPLIANCE_AUDITOR", "Compliance & Audit Viewer", "Read-only governance across policies, programs, accounts, and voice QA sessions",
     _preset({"support", "programs", "policies", "agent-policies",
              "agents", "calls", "footprint", "cv-sessions", "of-sessions"},
             {"support": {"limit_increase", "limit_decrease", "card_lock", "card_block",
                          "card_replacement", "channel_controls", "supplementary_card",
                          "addon_card", "emi_conversion", "log_waiver", "emi_interest_waiver",
                          "raise_chargeback", "surplus_withdrawal", "statement_email",
                          "contact_update", "account_closure"},
              "programs": {"create_program", "activate_program"},
              "policies": {"create_policy", "activate_policy"},
              "agent-policies": {"create_agent_policy", "activate_agent_policy"},
              "cv-sessions": {"evaluate_sessions"},
              "of-sessions": {"evaluate_sessions"}})),
]

DEFAULT_TEAMS: list[tuple[str, str, str, str]] = [
    ("PLATFORM_ADMINS", "Platform Engineering & Admin", "System administrators with full workspace governance", "ADMIN"),
    ("SUPPORT_DESK", "Support Desk", "Frontline customer support agents handling Account 360 and service requests", "AGENT"),
    ("OPS_DESK", "Operations Desk", "Back-office approvers, NSTP checkers, and settlement operations", "APPROVER"),
    ("RISK_FRAUD", "Risk & Fraud Governance", "Fraud analysts, permanent blocks, and chargeback governance", "RISK_LEAD"),
    ("COLLECTIONS_OPS", "Collections Strategy & Ops", "Collections managers owning delinquency buckets, OTS, and voice campaigns", "COLLECTIONS"),
    ("COLLECTIONS_FIELD", "Collections Calling Desk", "Outbound collections specialists working assigned delinquent queues", "COLLECTIONS_AGENT"),
    ("GROWTH_OFFERS", "Offers & Cross-Sell Growth", "Growth managers generating loan/EMI/CLI offers and running offer campaigns", "OFFERS_MGR"),
    ("VOICE_AI_OPS", "Voice AI & QA Studio", "Conversational AI leads managing inbound/outbound voice agents and QA", "VOICE_OPS"),
    ("PRODUCT_MAKERS", "Product Makers Team", "Team with Maker permission for new programs and policies", "PRODUCT_MAKER"),
    ("PRODUCT_CHECKERS", "Product Checkers Team", "Team with Checker permission to approve & activate programs and policies", "PRODUCT_CHECKER"),
    ("AGENT_MAKERS", "Agent Makers Team", "Drafts prompt components and agent versions", "AGENT_MAKER"),
    ("AGENT_CHECKERS", "Agent Checkers Team", "Reviews and activates agent versions", "AGENT_CHECKER"),
    ("COMPLIANCE_AUDIT", "Compliance & Internal Audit", "Read-only auditors reviewing ledger operations, policies, and call QA", "COMPLIANCE_AUDITOR"),
]

# (user_code, full_name, email, team_code_or_none, direct_role_code_or_none)
DEFAULT_USERS: list[tuple[str, str, str, str | None, str | None]] = [
    # Platform Admin
    ("admin", "Platform Admin", "admin@unhold.bank", "PLATFORM_ADMINS", None),
    ("neha.kapoor", "Neha Kapoor", "neha.kapoor@unhold.bank", "PLATFORM_ADMINS", None),
    # Support Desk
    ("crm.agent", "Support Agent", "agent@unhold.bank", "SUPPORT_DESK", None),
    ("priya.sharma", "Priya Sharma", "priya.sharma@unhold.bank", "SUPPORT_DESK", None),
    ("rohan.verma", "Rohan Verma", "rohan.verma@unhold.bank", "SUPPORT_DESK", None),
    # Operations Approvers
    ("ops.approver", "Operations Approver", "approver@unhold.bank", "OPS_DESK", None),
    ("vikram.nair", "Vikram Nair", "vikram.nair@unhold.bank", "OPS_DESK", None),
    ("ananya.iyer", "Ananya Iyer", "ananya.iyer@unhold.bank", "OPS_DESK", None),
    # Risk & Fraud
    ("risk.lead", "Risk & Fraud Lead", "risk@unhold.bank", "RISK_FRAUD", None),
    ("siddharth.rao", "Siddharth Rao", "siddharth.rao@unhold.bank", "RISK_FRAUD", None),
    # Collections Strategy & Calling
    ("collections.mgr", "Collections Manager", "collections@unhold.bank", "COLLECTIONS_OPS", None),
    ("manish.tiwari", "Manish Tiwari", "manish.tiwari@unhold.bank", "COLLECTIONS_OPS", None),
    ("kavita.joshi", "Kavita Joshi", "kavita.joshi@unhold.bank", "COLLECTIONS_FIELD", None),
    ("deepak.patel", "Deepak Patel", "deepak.patel@unhold.bank", "COLLECTIONS_FIELD", None),
    # Offers & Growth
    ("meera.menon", "Meera Menon", "meera.menon@unhold.bank", "GROWTH_OFFERS", None),
    ("arjun.malhotra", "Arjun Malhotra", "arjun.malhotra@unhold.bank", "GROWTH_OFFERS", None),
    # Voice AI & QA
    ("aditya.kulkarni", "Aditya Kulkarni", "aditya.kulkarni@unhold.bank", "VOICE_AI_OPS", None),
    ("sana.khan", "Sana Khan", "sana.khan@unhold.bank", "VOICE_AI_OPS", None),
    # Product Maker / Checker
    ("product.maker", "Product Maker", "maker@unhold.bank", "PRODUCT_MAKERS", None),
    ("kiran.desai", "Kiran Desai", "kiran.desai@unhold.bank", "PRODUCT_MAKERS", None),
    ("product.checker", "Product Checker", "checker@unhold.bank", "PRODUCT_CHECKERS", None),
    ("agent.maker", "Agent Prompt Maker", "agent.maker@unhold.bank", "AGENT_MAKERS", None),
    ("agent.checker", "Agent Release Checker", "agent.checker@unhold.bank", "AGENT_CHECKERS", None),
    ("rajeshwari.bose", "Rajeshwari Bose", "rajeshwari.bose@unhold.bank", "PRODUCT_CHECKERS", None),
    # Compliance & Audit
    ("sunil.chatterjee", "Sunil Chatterjee", "sunil.chatterjee@unhold.bank", "COMPLIANCE_AUDIT", None),
    ("divya.krishnan", "Divya Krishnan", "divya.krishnan@unhold.bank", "COMPLIANCE_AUDIT", None),
]


class RbacService:
    def __init__(self, session: Session):
        self.session = session

    def ensure_defaults(self) -> None:
        roles_by_code = {
            r.role_code: r for r in self.session.scalars(select(AccessRole))
        }
        changed = False
        for code, name, desc, perms in DEFAULT_ROLES:
            role = roles_by_code.get(code)
            if role is not None:
                # A module added after the role was stored starts with its preset.
                stored = dict(role.permissions or {})
                missing = {k: v for k, v in perms.items() if k not in stored}
                if missing:
                    role.permissions = {**stored, **deepcopy(missing)}
                    changed = True
                continue
            if code not in roles_by_code:
                r = AccessRole(role_id=new("access_role"), role_code=code,
                               role_name=name, description=desc,
                               permissions=deepcopy(perms))
                self.session.add(r)
                roles_by_code[code] = r
                changed = True
        if changed:
            self.session.flush()

        teams_by_code = {
            t.team_code: t for t in self.session.scalars(select(AccessTeam))
        }
        t_changed = False
        for tcode, tname, desc, rcode in DEFAULT_TEAMS:
            if tcode not in teams_by_code:
                t = AccessTeam(access_team_id=new("access_team"), team_code=tcode,
                               team_name=tname, description=desc,
                               role_id=roles_by_code[rcode].role_id)
                self.session.add(t)
                teams_by_code[tcode] = t
                t_changed = True
        if t_changed:
            self.session.flush()

        users_by_code = {
            u.user_code: u for u in self.session.scalars(select(AccessUser))
        }
        u_changed = False
        for ucode, uname, email, tcode, rcode in DEFAULT_USERS:
            existing = users_by_code.get(ucode)
            if existing is None:
                u = AccessUser(
                    access_user_id=new("access_user"),
                    user_code=ucode, full_name=uname, email=email, status="ACTIVE",
                    team_id=teams_by_code[tcode].access_team_id if tcode else None,
                    direct_role_id=roles_by_code[rcode].role_id if rcode else None,
                )
                self.session.add(u)
                u_changed = True
            elif tcode and existing.team_id is None and tcode in teams_by_code:
                existing.team_id = teams_by_code[tcode].access_team_id
                u_changed = True
        if u_changed:
            self.session.flush()

    # -- Roles -------------------------------------------------------------
    def list_roles(self) -> list[AccessRole]:
        self.ensure_defaults()
        return list(self.session.scalars(select(AccessRole).order_by(AccessRole.role_name)))

    def create_role(self, *, role_code: str, role_name: str,
                    description: str | None = None,
                    permissions: dict[str, Any] | None = None) -> AccessRole:
        self.ensure_defaults()
        code = role_code.strip().upper().replace(" ", "_")
        if self.session.scalar(select(AccessRole).where(AccessRole.role_code == code)):
            raise Conflict("role code already exists", code="DUPLICATE_ROLE")
        role = AccessRole(
            role_id=new("access_role"), role_code=code, role_name=role_name.strip(),
            description=description, permissions=normalize_permissions(permissions))
        self.session.add(role)
        self.session.flush()
        return role

    def update_role(self, role_id: str, *, role_name: str | None = None,
                    description: str | None = None,
                    permissions: dict[str, Any] | None = None) -> AccessRole:
        self.ensure_defaults()
        role = self.session.get(AccessRole, role_id)
        if not role:
            raise NotFound("role not found", details={"role_id": role_id})
        if role_name is not None:
            role.role_name = role_name.strip()
        if description is not None:
            role.description = description
        if permissions is not None:
            role.permissions = normalize_permissions(permissions)
        self.session.flush()
        return role

    # -- Teams -------------------------------------------------------------
    def list_teams(self) -> list[dict[str, Any]]:
        self.ensure_defaults()
        teams = list(self.session.scalars(select(AccessTeam).order_by(AccessTeam.team_name)))
        roles = {r.role_id: r for r in self.session.scalars(select(AccessRole))}
        users = list(self.session.scalars(select(AccessUser).order_by(AccessUser.full_name)))
        by_team: dict[str, list[AccessUser]] = {}
        for u in users:
            if u.team_id:
                by_team.setdefault(u.team_id, []).append(u)
        out = []
        for t in teams:
            role = roles.get(t.role_id)
            members = by_team.get(t.access_team_id, [])
            out.append({
                "access_team_id": t.access_team_id,
                "team_code": t.team_code,
                "team_name": t.team_name,
                "description": t.description,
                "role_id": t.role_id,
                "role_code": role.role_code if role else None,
                "role_name": role.role_name if role else None,
                "member_ids": [m.access_user_id for m in members],
                "members": [{"access_user_id": m.access_user_id, "user_code": m.user_code,
                             "full_name": m.full_name} for m in members],
            })
        return out

    def create_team(self, *, team_code: str, team_name: str, role_id: str | None = None,
                    description: str | None = None,
                    member_user_ids: list[str] | None = None) -> AccessTeam:
        self.ensure_defaults()
        code = team_code.strip().upper().replace(" ", "_")
        if self.session.scalar(select(AccessTeam).where(AccessTeam.team_code == code)):
            raise Conflict("team code already exists", code="DUPLICATE_TEAM")
        clean_role_id = (role_id or "").strip() or None
        if clean_role_id and not self.session.get(AccessRole, clean_role_id):
            raise NotFound("role not found", details={"role_id": clean_role_id})
        team = AccessTeam(access_team_id=new("access_team"), team_code=code,
                          team_name=team_name.strip(), description=description,
                          role_id=clean_role_id)
        self.session.add(team)
        self.session.flush()
        if member_user_ids:
            self._set_team_members(team.access_team_id, member_user_ids)
        return team

    def update_team(self, access_team_id: str, *, team_name: str | None = None,
                    description: str | None = None, role_id: str | None = ...,
                    member_user_ids: list[str] | None = None) -> AccessTeam:
        self.ensure_defaults()
        team = self.session.get(AccessTeam, access_team_id)
        if not team:
            raise NotFound("team not found", details={"access_team_id": access_team_id})
        if team_name is not None:
            team.team_name = team_name.strip()
        if description is not None:
            team.description = description
        if role_id is not ...:
            clean_role_id = (role_id or "").strip() or None
            if clean_role_id and not self.session.get(AccessRole, clean_role_id):
                raise NotFound("role not found", details={"role_id": clean_role_id})
            team.role_id = clean_role_id
        if member_user_ids is not None:
            self._set_team_members(access_team_id, member_user_ids)
        self.session.flush()
        return team

    def _set_team_members(self, access_team_id: str, member_user_ids: list[str]) -> None:
        desired = set(member_user_ids)
        # Clear users removed from this team
        for u in self.session.scalars(select(AccessUser).where(AccessUser.team_id == access_team_id)):
            if u.access_user_id not in desired:
                u.team_id = None
        # Assign desired users to this team and clear any direct role (invariant!)
        for uid in desired:
            u = self.session.get(AccessUser, uid)
            if not u:
                raise NotFound("user not found", details={"access_user_id": uid})
            u.team_id = access_team_id
            u.direct_role_id = None
        self.session.flush()

    # -- Users -------------------------------------------------------------
    def _effective_role(self, user: AccessUser) -> AccessRole | None:
        if user.team_id:
            team = self.session.get(AccessTeam, user.team_id)
            if team and team.role_id:
                return self.session.get(AccessRole, team.role_id)
            return None
        if user.direct_role_id:
            return self.session.get(AccessRole, user.direct_role_id)
        return None

    def user_by_code(self, user_code: str) -> AccessUser | None:
        self.ensure_defaults()
        return self.session.scalar(
            select(AccessUser).where(AccessUser.user_code == user_code))

    def serialize_user(self, u: AccessUser) -> dict[str, Any]:
        team = self.session.get(AccessTeam, u.team_id) if u.team_id else None
        role = self._effective_role(u)
        return {
            "access_user_id": u.access_user_id,
            "user_code": u.user_code,
            "full_name": u.full_name,
            "email": u.email,
            "status": u.status,
            "team_id": u.team_id,
            "team_name": team.team_name if team else None,
            "direct_role_id": u.direct_role_id,
            "effective_role_id": role.role_id if role else None,
            "effective_role_code": role.role_code if role else None,
            "effective_role_name": role.role_name if role else None,
            "role": role.role_code if role else "NONE",
            "permissions": normalize_permissions(role.permissions) if role else _all_perms(False),
        }

    def list_users(self) -> list[dict[str, Any]]:
        self.ensure_defaults()
        users = list(self.session.scalars(select(AccessUser).order_by(AccessUser.user_code)))
        return [self.serialize_user(u) for u in users]

    def create_user(self, *, user_code: str, full_name: str, email: str | None = None,
                    team_id: str | None = None,
                    direct_role_id: str | None = None) -> AccessUser:
        self.ensure_defaults()
        code = user_code.strip().lower()
        if self.session.scalar(select(AccessUser).where(AccessUser.user_code == code)):
            raise Conflict("user code already exists", code="DUPLICATE_USER")
        if team_id and direct_role_id:
            raise Conflict(
                "a user belonging to a team cannot have a direct role assigned",
                code="USER_IN_TEAM_NO_DIRECT_ROLE")
        if team_id and not self.session.get(AccessTeam, team_id):
            raise NotFound("team not found", details={"team_id": team_id})
        if direct_role_id and not self.session.get(AccessRole, direct_role_id):
            raise NotFound("role not found", details={"role_id": direct_role_id})
        user = AccessUser(
            access_user_id=new("access_user"), user_code=code,
            full_name=full_name.strip(), email=email, status="ACTIVE",
            team_id=team_id or None, direct_role_id=direct_role_id or None)
        self.session.add(user)
        self.session.flush()
        return user

    def update_user(self, access_user_id: str, *, full_name: str | None = None,
                    email: str | None = None, status: str | None = None,
                    team_id: str | None = ..., direct_role_id: str | None = ...) -> AccessUser:
        self.ensure_defaults()
        user = self.session.get(AccessUser, access_user_id)
        if not user:
            raise NotFound("user not found", details={"access_user_id": access_user_id})
        new_team = user.team_id if team_id is ... else (team_id or None)
        new_role = user.direct_role_id if direct_role_id is ... else (direct_role_id or None)
        if new_team and new_role:
            raise Conflict(
                "a user belonging to a team cannot have a direct role assigned",
                code="USER_IN_TEAM_NO_DIRECT_ROLE")
        if new_team and not self.session.get(AccessTeam, new_team):
            raise NotFound("team not found", details={"team_id": new_team})
        if new_role and not self.session.get(AccessRole, new_role):
            raise NotFound("role not found", details={"role_id": new_role})
        if full_name is not None:
            user.full_name = full_name.strip()
        if email is not None:
            user.email = email
        if status is not None:
            user.status = status
        user.team_id = new_team
        user.direct_role_id = new_role
        self.session.flush()
        return user

    def get_by_code(self, user_code: str) -> dict[str, Any]:
        self.ensure_defaults()
        u = self.session.scalar(select(AccessUser).where(AccessUser.user_code == user_code))
        if not u:
            # An unknown actor has no role and therefore no permissions. Returning
            # admin rights here would make every spelling mistake a superuser.
            return {"user_code": user_code, "full_name": user_code,
                    "role": None, "permissions": _all_perms(False)}
        return self.serialize_user(u)

    def update_permissions_by_code(self, user_code: str, permissions: dict[str, Any]) -> dict[str, Any]:
        """Backward-compatible helper: updates the effective role's permissions."""
        self.ensure_defaults()
        u = self.session.scalar(select(AccessUser).where(AccessUser.user_code == user_code))
        if not u:
            raise NotFound("user not found", details={"user_code": user_code})
        role = self._effective_role(u)
        if role:
            role.permissions = normalize_permissions(permissions)
            self.session.flush()
        return self.serialize_user(u)
