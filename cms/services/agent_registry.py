"""Seeding and drift checks for the voice agent roster.

* ``seed_agents_from_sheets`` creates one ``voice_agent`` per sheet in ``docs/agents``
  with a bootstrap ACTIVE ``agent_version`` v1 built from the sheet.
* ``sync_tool_contracts`` publishes the code registry (``agents.tool_contracts``)
  into the ``tool_contract`` table.
* ``drift_problems`` reports every disagreement between the sheets, the ACTIVE
  versions, the catalogue and the published tool contracts.

Both seeders are idempotent.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from agents.harness import locale
from agents.tool_contracts import BY_NAME, TOOL_CONTRACTS
from cms.core.ids import new
from cms.domain.agent_sheets import AgentSheet, load_sheets
from cms.domain.catalogue import BY_CODE
from cms.models import VoiceAgent
from cms.domain import request_specs
from cms.models_agent import AgentVersion, RequestSpec, ToolContract

CONFIG_SCHEMA = 1
DEFAULT_TEMPERATURE = 0.2


def config_hash(config: dict[str, Any]) -> str:
    blob = json.dumps(config, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def config_from_sheet(sheet: AgentSheet, *, model: str,
                      prompt_components: dict[str, dict[str, str]] | None = None) -> dict[str, Any]:
    return {
        "schema": CONFIG_SCHEMA,
        "sheet": sheet.agent_id,
        "model": model,
        "temperature": DEFAULT_TEMPERATURE,
        "owns_codes": sorted(sheet.owns_codes),
        "tools": sorted(sheet.tools),
        "requires_verification": sheet.requires_verification,
        "max_turns_per_task": sheet.max_turns_per_task,
        "languages": list(sheet.languages),
        #: language -> hash of its locale pack (wording, names, numbers), pinned like the
        #: prompt components: a pack edit reaches callers only through a new version.
        "locales": {lang: locale.pack_hash(lang) for lang in sheet.languages},
        #: request code -> hash of its specification (specs/requests), pinned the same way.
        "specs": request_specs.hashes(sheet.owns_codes),
        #: type -> {language mode -> exact prompt_component id}, resolved once when the
        #: version is created and never re-resolved at runtime (shared ones included).
        "prompt_components": prompt_components or {},
    }


def sync_tool_contracts(session: Session) -> dict[str, int]:
    """Publish the code registry. Returns counts of created / updated / unchanged."""
    counts = {"created": 0, "updated": 0, "unchanged": 0}
    now = datetime.now(timezone.utc)
    existing = {row.tool_name: row for row in session.scalars(select(ToolContract))}
    for c in TOOL_CONTRACTS:
        digest = c.content_hash()
        row = existing.get(c.name)
        if row is None:
            session.add(ToolContract(
                tool_name=c.name, version=c.version, status=c.status,
                category=c.category, description=c.description,
                input_schema=c.input_schema, output_schema=c.output_schema,
                side_effects=c.side_effects, idempotent=c.idempotent,
                timeout_ms=c.timeout_ms, retry_count=c.retry_count,
                requires_confirmation=c.requires_confirmation,
                requires_verification=c.requires_verification,
                content_hash=digest, synced_at=now))
            counts["created"] += 1
        elif row.content_hash != digest:
            row.version, row.status, row.category = c.version, c.status, c.category
            row.description = c.description
            row.input_schema, row.output_schema = c.input_schema, c.output_schema
            row.side_effects, row.idempotent = c.side_effects, c.idempotent
            row.timeout_ms, row.retry_count = c.timeout_ms, c.retry_count
            row.requires_confirmation = c.requires_confirmation
            row.requires_verification = c.requires_verification
            row.content_hash, row.synced_at = digest, now
            counts["updated"] += 1
        else:
            counts["unchanged"] += 1
    session.flush()
    return counts


def sync_request_specs(session: Session) -> dict[str, int]:
    """Publish ``specs/requests`` (one row per content hash; a changed file retires the
    previous row for its code)."""
    counts = {"created": 0, "unchanged": 0, "retired": 0}
    now = datetime.now(timezone.utc)
    rows = list(session.scalars(select(RequestSpec)))
    published = {(r.code, r.content_hash): r for r in rows}
    current = request_specs.load_all()
    for code, spec in current.items():
        if (code, spec.hash) in published:
            row = published[(code, spec.hash)]
            if row.status != "ACTIVE":
                row.status = "ACTIVE"
            counts["unchanged"] += 1
            continue
        session.add(RequestSpec(
            request_spec_id=new("request_spec"), code=code, version=int(spec["version"]),
            kind=spec.kind, status="ACTIVE", content=spec.data, content_hash=spec.hash,
            synced_at=now))
        counts["created"] += 1
    for row in rows:
        spec = current.get(row.code)
        if row.status == "ACTIVE" and (spec is None or spec.hash != row.content_hash):
            row.status = "RETIRED"
            counts["retired"] += 1
    session.flush()
    return counts


def seed_agents_from_sheets(session: Session, *, model: str,
                            sheets: Iterable[AgentSheet] | None = None) -> list[VoiceAgent]:
    """One agent per sheet, each with a bootstrap ACTIVE v1 that pins its prompt
    components. Safe to run twice.

    Order matters: agent rows first, then the prompt components they own (and the shared
    library), then the versions that pin them."""
    from cms.services import prompt_components

    now = datetime.now(timezone.utc)
    agents: list[VoiceAgent] = []
    sheet_list = list(sheets) if sheets is not None else load_sheets()
    for sheet in sheet_list:
        agent = session.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == sheet.agent_id))
        if agent is None:
            agent = VoiceAgent(
                voice_agent_id=new("voice_agent"), agent_code=sheet.agent_id,
                agent_name=sheet.name, persona=(sheet.description or sheet.name)[:200],
                model=model, languages=list(sheet.languages),
                handled_intents=list(sheet.owns_codes), agent_status="ACTIVE",
                kind=sheet.kind, direction=sheet.direction)
            session.add(agent)
            session.flush()
        agents.append(agent)

    prompt_components.load_bootstrap(session)
    sync_request_specs(session)
    for sheet, agent in zip(sheet_list, agents):
        has_version = session.scalar(
            select(AgentVersion.agent_version_id)
            .where(AgentVersion.voice_agent_id == agent.voice_agent_id).limit(1))
        if has_version is None:
            config = config_from_sheet(
                sheet, model=model,
                prompt_components=prompt_components.resolve_pins(session, sheet.agent_id))
            session.add(AgentVersion(
                agent_version_id=new("agent_version"), voice_agent_id=agent.voice_agent_id,
                version=1, status="ACTIVE", config=config, config_hash=config_hash(config),
                bootstrap=True, created_by="system", validated_at=now,
                activated_by="system", activated_at=now,
                change_note="Seeded from docs/agents and agents/prompts"))
    session.flush()
    return agents


def active_versions(session: Session, *, direction: str | None = "inbound") -> list[AgentVersion]:
    stmt = (select(AgentVersion).join(VoiceAgent,
                                      VoiceAgent.voice_agent_id == AgentVersion.voice_agent_id)
            .where(AgentVersion.status == "ACTIVE"))
    if direction:
        stmt = stmt.where(VoiceAgent.direction == direction)
    return list(session.scalars(stmt))


def code_owners(session: Session, *, direction: str | None = "inbound") -> dict[str, list[str]]:
    """catalogue code -> agent codes whose ACTIVE version owns it."""
    owners: dict[str, list[str]] = {}
    agents = {a.voice_agent_id: a.agent_code for a in session.scalars(select(VoiceAgent))}
    for version in active_versions(session, direction=direction):
        for code in version.config.get("owns_codes", []):
            owners.setdefault(code, []).append(agents[version.voice_agent_id])
    return owners


def agent_ownership(session: Session, *, direction: str | None = "inbound") -> dict[str, Any] | None:
    """Who owns each catalogue code, with display names, for ``agent_brief``. ``None``
    when no voice-harness agent has an ACTIVE version (platform not seeded), so callers
    fall back to the legacy mapping."""
    by_code = code_owners(session, direction=direction)
    if not by_code:
        return None
    names = {a.agent_code: a.agent_name for a in session.scalars(select(VoiceAgent))}
    return {"by_code": by_code, "names": names}


def drift_problems(session: Session, *, sheets: Iterable[AgentSheet] | None = None) -> list[str]:
    """Every disagreement between sheets, ACTIVE versions, catalogue and contracts."""
    problems: list[str] = []
    sheet_list = list(sheets) if sheets is not None else load_sheets()
    agents = {a.agent_code: a for a in session.scalars(select(VoiceAgent))}
    contracts = {c.tool_name: c for c in session.scalars(select(ToolContract))}

    for sheet in sheet_list:
        agent = agents.get(sheet.agent_id)
        if agent is None:
            problems.append(f"{sheet.agent_id}: no voice_agent row")
            continue
        active = session.scalar(select(AgentVersion).where(
            AgentVersion.voice_agent_id == agent.voice_agent_id,
            AgentVersion.status == "ACTIVE"))
        if active is None:
            problems.append(f"{sheet.agent_id}: no ACTIVE version")
            continue
        if sorted(active.config.get("owns_codes", [])) != sorted(sheet.owns_codes):
            problems.append(f"{sheet.agent_id}: owns_codes differ from the sheet")
        if sorted(active.config.get("tools", [])) != sorted(sheet.tools):
            problems.append(f"{sheet.agent_id}: tools differ from the sheet")
        pinned_specs = active.config.get("specs") or {}
        if pinned_specs != request_specs.hashes(sheet.owns_codes):
            problems.append(f"{sheet.agent_id}: request specs differ from the ones the ACTIVE "
                            f"version pinned")
        for lang in active.config.get("languages", []):
            if (active.config.get("locales") or {}).get(lang) != locale.pack_hash(lang):
                problems.append(f"{sheet.agent_id}: locale pack {lang} differs from the one "
                                f"the ACTIVE version pinned")

    for tool in {t for v in active_versions(session) for t in v.config.get("tools", [])}:
        row, code = contracts.get(tool), BY_NAME.get(tool)
        if row is None or code is None:
            problems.append(f"tool {tool}: no published contract")
        elif row.content_hash != code.content_hash():
            problems.append(f"tool {tool}: published contract is stale; run the sync")

    owners = code_owners(session)
    for code in BY_CODE:
        found = owners.get(code, [])
        if not found:
            problems.append(f"{code}: no ACTIVE agent owns it")
        elif len(found) > 1:
            problems.append(f"{code}: owned by several ACTIVE agents {sorted(found)}")
    return problems
