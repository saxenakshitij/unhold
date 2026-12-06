"""Idempotent database bootstrap for fresh local or cloud (Cloud SQL / Postgres) deployments.

Ensures that on an empty database, all canonical Programs, Policies (including
waiver agent instructions), Voice Agents, RBAC/Teams, Request Catalogue, and
the 14 seeded Simulation Workflows across all 3 programs are automatically
populated before serving traffic.

Safe under concurrent Cloud Run cold starts via a PostgreSQL advisory lock.

CLI usage:
    python -m cms.bootstrap
    python -m cms.bootstrap --force-workflows
"""
from __future__ import annotations

import argparse
import logging
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from cms.core.db import engine, init_db, session_scope
from cms.core.ids import new
from cms.models import Account, Client, Program, VoiceAgent

logger = logging.getLogger(__name__)

_PG_BOOTSTRAP_LOCK_KEY = 73918245


def _ensure_voice_agents(session: Session) -> int:
    """Seed the canonical ADK VoiceAgent roster (inbound coordinator, specialists, outbound)
    and remove any legacy dummy agents (ARIA/KAI/NOVA)."""
    from cms.api.r_unhold import _LEGACY_DUMMY_CODES, _ensure_unhold_roster
    from cms.models import VoiceSession

    before = {a.agent_code for a in session.scalars(select(VoiceAgent))}
    _ensure_unhold_roster(session)
    inbound = session.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == "adk.inbound"))
    # Reassign any legacy dummy sessions and delete ARIA / KAI / NOVA rows
    for legacy in list(session.scalars(select(VoiceAgent).where(VoiceAgent.agent_code.in_(_LEGACY_DUMMY_CODES)))):
        if inbound:
            for vs in session.scalars(select(VoiceSession).where(VoiceSession.agent_id == legacy.voice_agent_id)):
                vs.agent_id = inbound.voice_agent_id
            session.flush()
        session.delete(legacy)
    session.flush()
    after = {a.agent_code for a in session.scalars(select(VoiceAgent))}
    return len(after - before)


def _ensure_block_codes(session: Session) -> int:
    """Give every program the standard block codes it is missing.

    Card freeze, lost/stolen and the console's block actions look the code up
    per program; a database seeded without them refuses all of those. Existing
    definitions are left as they are.
    """
    from cms.models import BlockCode
    from cms.seed import BLOCK_CODES

    added = 0
    for program_id in session.scalars(select(Program.program_id)):
        have = set(session.scalars(select(BlockCode.block_code_alias_name)
                                   .where(BlockCode.program_id == program_id)))
        for alias, description, category, level, btype, priority, matrix in BLOCK_CODES:
            if alias in have:
                continue
            session.add(BlockCode(
                block_code_id=new("block_code"), program_id=program_id,
                block_code_alias_name=alias, block_code_description=description,
                block_code_category=category, block_code_level=level,
                block_code_type=btype, block_code_priority=priority,
                block_code_function_matrix=matrix, block_code_status="ACTIVE"))
            added += 1
    session.flush()
    return added


def _ensure_market_agent_policies(session: Session) -> int:
    """Idempotently add or refresh market-standard agent support/query/complaint policies
    and Supplementary vs Add-On Card instructions across all active programs."""
    from cms.models import Policy
    from cms.seed import _sr_permissible_policies

    updated = 0
    refresh_codes = {
        "SR_PERMISSIBLE_SUPPLEMENTARY_CARD",
        "SR_PERMISSIBLE_ADDON_CARD",
        "SR_WAIVER_LATE_PAYMENT_CHARGE",
        "SR_COMPLAINT_DISPUTE_CHARGEBACK",
        "SR_SUPPORT_CARD_BLOCK_REPLACEMENT",
        "SR_SUPPORT_EMI_CONVERSION_FORECLOSURE",
        "SR_QUERY_BILLING_INTEREST_APPORTIONMENT",
    }
    for prog in session.scalars(select(Program)):
        existing = {
            p.policy_code: p
            for p in session.scalars(
                select(Policy).where(Policy.program_id == prog.program_id, Policy.policy_status == "ACTIVE")
            )
        }
        for code, name, desc, params in _sr_permissible_policies(prog.programme_code):
            if code not in refresh_codes:
                continue
            cur = existing.get(code)
            if cur is None:
                from datetime import date as _date
                session.add(Policy(
                    policy_id=new("policy"),
                    program_id=prog.program_id,
                    policy_category="SUPPORT",
                    policy_code=code,
                    policy_name=name,
                    policy_version=1,
                    policy_status="ACTIVE",
                    rules=params,
                    effective_from=_date(2024, 1, 1),
                    created_by="bootstrap",
                    approved_by="bootstrap",
                ))
                updated += 1
            elif (cur.rules or {}).get("agent_instructions") != params.get("agent_instructions"):
                merged = dict(cur.rules or {})
                merged.update({k: v for k, v in params.items() if k in ("agent_instructions", "card_holder_scope", "shares_existing_limit", "max_addon_cards")})
                cur.policy_name = name
                cur.rules = merged
                updated += 1
    if updated:
        session.flush()
    return updated


def _seed_if_empty(session: Session, *, force_workflows: bool = False) -> dict[str, Any]:
    from cms.seed import CLIENT_CODE, seed_catalog
    from cms.services.sim_workflows import run_all_seeded_workflows

    summary: dict[str, Any] = {
        "catalog_seeded": False,
        "voice_agents_seeded": 0,
        "block_codes_added": 0,
        "workflows_run": 0,
    }

    has_client = session.scalar(select(Client).where(Client.client_code == CLIENT_CODE)) is not None
    has_programs = (session.scalar(select(func.count(Program.program_id))) or 0) > 0
    if not has_client or not has_programs:
        logger.info("Empty database detected — seeding catalog (clients, products, programs, policies, RBAC)...")
        seed_catalog(session)
        session.flush()
        summary["catalog_seeded"] = True

    summary["voice_agents_seeded"] = _ensure_voice_agents(session)
    summary["block_codes_added"] = _ensure_block_codes(session)

    has_accounts = (session.scalar(select(func.count(Account.account_id))) or 0) > 0
    if force_workflows or not has_accounts:
        logger.info("Seeding canonical simulation workflows across all configured programs...")
        wf_res = run_all_seeded_workflows(session, clean_first=force_workflows, actor="bootstrap")
        summary["workflows_run"] = int(wf_res.get("workflows_run") or 0)
        summary["programs_covered"] = int(wf_res.get("programs_covered") or 0)
        # Ensure every seeded customer (including secondary PL accounts) has a DOB for KBA.
        from datetime import date
        from cms.models import Customer

        for c in session.scalars(select(Customer).where(Customer.customer_dob.is_(None))):
            seed_val = sum(ord(ch) for ch in (c.customer_full_name or c.customer_id or "cust"))
            c.customer_dob = date(
                1985 + (seed_val % 14),
                1 + ((seed_val // 3) % 12),
                1 + ((seed_val // 7) % 28),
            )
        session.flush()

    return summary


def ensure_seeded(*, bind=None, force_workflows: bool = False) -> dict[str, Any]:
    """Initialize schema and idempotently seed programs, policies, agents, and simulations.

    Phase 1 (catalog, policies, RBAC, voice agents, block codes) commits first (~1-2s)
    so the Operations Console is immediately accessible while Phase 2 seeds simulations.
    """
    from datetime import date
    from cms.models import Customer
    from cms.seed import CLIENT_CODE, seed_catalog
    from cms.services.sim_workflows import run_all_seeded_workflows

    target = bind or engine
    init_db(target)
    is_postgres = str(target.url).startswith("postgresql")

    summary: dict[str, Any] = {
        "catalog_seeded": False,
        "voice_agents_seeded": 0,
        "block_codes_added": 0,
        "workflows_run": 0,
    }

    # Phase 1: Catalog + Policies + RBAC + Voice Agents + Block Codes
    with session_scope() as session:
        if is_postgres:
            session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _PG_BOOTSTRAP_LOCK_KEY})
        has_client = session.scalar(select(Client).where(Client.client_code == CLIENT_CODE)) is not None
        has_programs = (session.scalar(select(func.count(Program.program_id))) or 0) > 0
        if not has_client or not has_programs:
            logger.info("Empty database detected — seeding catalog (clients, products, programs, policies, RBAC)...")
            seed_catalog(session)
            session.flush()
            summary["catalog_seeded"] = True
        summary["voice_agents_seeded"] = _ensure_voice_agents(session)
        summary["block_codes_added"] = _ensure_block_codes(session)
        summary["agent_policies_synced"] = _ensure_market_agent_policies(session)
        from cms.services.rbac import RbacService
        RbacService(session).ensure_defaults()

    # Phase 2: Canonical simulation workflows (10 cases each + sample Service Requests)
    import os
    cases_per_wf = int(os.getenv("CMS_CASES_PER_WORKFLOW", "10"))
    with session_scope() as session:
        if is_postgres:
            session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _PG_BOOTSTRAP_LOCK_KEY})
        has_accounts = (session.scalar(select(func.count(Account.account_id))) or 0) > 0
        if force_workflows or not has_accounts:
            logger.info("Seeding %d cases per canonical simulation workflow across all configured programs...", cases_per_wf)
            wf_res = run_all_seeded_workflows(
                session,
                clean_first=force_workflows,
                cases_per_workflow=cases_per_wf,
                actor="bootstrap",
            )
            summary["workflows_run"] = int(wf_res.get("workflows_run") or 0)
            summary["programs_covered"] = int(wf_res.get("programs_covered") or 0)
            summary["service_requests_seeded"] = int(wf_res.get("service_requests_seeded") or 0)
            for c in session.scalars(select(Customer).where(Customer.customer_dob.is_(None))):
                seed_val = sum(ord(ch) for ch in (c.customer_full_name or c.customer_id or "cust"))
                c.customer_dob = date(
                    1985 + (seed_val % 14),
                    1 + ((seed_val // 3) % 12),
                    1 + ((seed_val // 7) % 28),
                )
            session.flush()

    # Phase 2b: Ensure outbound loan-offer and collections-calling simulation cases exist
    # even on pre-existing databases so outbound Offer Calls & Collections Voice campaigns are testable.
    with session_scope() as session:
        if is_postgres:
            session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _PG_BOOTSTRAP_LOCK_KEY})
        from cms.services.sim_workflows import run_seeded_workflow

        outbound_specs = (
            ("WF_OUTBOUND_LOAN_OFFERS_READY", [
                ("Raghavendra Kulkarni", "9816677889"),
                ("Tanvi Deshpande", "9816677890"),
                ("Harshvardhan Nair", "9816677891"),
            ]),
            ("WF_OUTBOUND_COLLECTIONS_CALLING_READY", [
                ("Nandini Choudhary", "9817788990"),
                ("Suresh Menon", "9817788991"),
                ("Komal Agarwal", "9817788992"),
            ]),
        )
        outbound_added = 0
        for wf_code, personas in outbound_specs:
            for cname, cmobile in personas:
                exists = session.scalar(
                    select(Customer).where(Customer.customer_mobile_number == cmobile)
                )
                if exists is None:
                    run_seeded_workflow(
                        session,
                        wf_code,
                        customer_name_override=cname,
                        mobile_override=cmobile,
                        actor="bootstrap",
                    )
                    outbound_added += 1
        if outbound_added:
            summary["outbound_simulations_seeded"] = outbound_added
            session.flush()

    # Phase 3: Collections Voice and Offer Calls (test customers, engine offers, agents, campaigns).
    # Each part runs only where its data is missing, so an existing database is never changed.
    if os.getenv("CMS_SEED_VOICE_PLATFORM", "1") == "1":
        from cms.seed_voice_platform import ensure_voice_platform

        with session_scope() as session:
            if is_postgres:
                session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _PG_BOOTSTRAP_LOCK_KEY})
            summary["voice_platform"] = ensure_voice_platform(session)

    if (summary["catalog_seeded"] or summary["voice_agents_seeded"] or summary["block_codes_added"]
            or summary["workflows_run"] or any((summary.get("voice_platform") or {}).values())):
        logger.info("Bootstrap complete: %s", summary)
    return summary


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Idempotently bootstrap Unhold CMS database")
    parser.add_argument(
        "--force-workflows",
        action="store_true",
        help="Clean transactional rows and re-run all canonical simulation workflows",
    )
    args = parser.parse_args()
    result = ensure_seeded(force_workflows=args.force_workflows)
    print("Bootstrap result:", result)


if __name__ == "__main__":
    main()
