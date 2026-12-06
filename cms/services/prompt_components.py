"""Versioned prompt components and the pins that tie them to an agent version.

A prompt has ten parts (``COMPONENT_TYPES``). Each is a ``prompt_component`` row, owned
either by one agent or by the shared library (the ``_shared`` pseudo-agent, kind
``library``), per language mode, per version.

**Pinning is what makes releases safe.** When an agent version is *created*, every type
is resolved once - the agent's own component if it has one, otherwise the shared one -
and the exact component ids are written into ``agent_version.config.prompt_components``::

    {"guardrails": {"*": "prc_..."}, "persona": {"*": "prc_...", "hinglish": "prc_..."}}

At runtime only the pinned ids are read. Nothing resolves "latest shared". Publishing
Shared Guardrails v2 therefore changes no live agent: each agent adopts it by creating a
new version (which re-resolves), passing evaluation and being approved by a second
person. ``adoption_report`` shows who is still behind.

Resolution rule - the agent's own text always wins:

* the ``*`` entry is the agent's own ``*`` if it has one, otherwise the shared ``*``;
* a language variant is the agent's own variant if it has one;
* a *shared* variant is used only when the agent has no ``*`` of its own for that type,
  because a shared variant must never override text the agent wrote itself.

So an agent can add just a Hinglish variant on top of a shared base, and an agent that
wrote its own ``*`` is never overridden by a shared variant.

Status: DRAFT (editable) -> ACTIVE (published and frozen; usable for pinning) -> RETIRED
(superseded by a newer published version; still usable by versions that already pin it).
"""
from __future__ import annotations

import difflib
import hashlib
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agents.harness import locale
from cms.core.config import BASE_DIR
from cms.core.errors import Conflict, IllegalState, NotFound, ValidationFailed
from cms.core.ids import new
from cms.domain import request_specs
from cms.models import VoiceAgent
from cms.models_agent import (COMPONENT_TYPES, AgentVersion,
                              PromptComponent)

SHARED_AGENT_CODE = "_shared"
PROMPTS_DIR = BASE_DIR / "agents" / "prompts"

#: Token budgets for one turn's model input, and how much of it the fixed prompt (the
#: ten components) may take. Estimates only: characters / 4, until real usage counts
#: arrive from the model (W5, W8).
#: The coordinator carries every request code, a hint on each confusable one and the output rules;
#: raise this on purpose (never let hints drift past it).
PROMPT_BUDGET_TOKENS = {"coordinator": 3800, "specialist": 6000}
FIXED_PROMPT_MARGIN = 0.70
SECTION_OVERHEAD_CHARS = 24



def component_languages() -> tuple[str, ...]:
    """Every language a component can be written for: the locale registry plus ``*``."""
    return tuple(locale.ids()) + ("*",)


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / 4)


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def budget_for(kind: str) -> int:
    return PROMPT_BUDGET_TOKENS["coordinator" if kind == "coordinator" else "specialist"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# agents and lookups
# ---------------------------------------------------------------------------
def ensure_shared_library(session: Session) -> VoiceAgent:
    """The pseudo-agent that owns shared components. Not a real agent: it has no
    versions, and the dashboards leave it out."""
    lib = session.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == SHARED_AGENT_CODE))
    if lib is None:
        lib = VoiceAgent(
            voice_agent_id=new("voice_agent"), agent_code=SHARED_AGENT_CODE,
            agent_name="Shared prompt library", persona="Prompt components shared by agents",
            model="-", languages=[], handled_intents=[], agent_status="ACTIVE",
            kind="library", direction="inbound")
        session.add(lib)
        session.flush()
    return lib


def _agent(session: Session, agent_code: str) -> VoiceAgent:
    agent = session.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == agent_code))
    if agent is None:
        raise NotFound("agent not found", details={"agent_code": agent_code})
    return agent


def get(session: Session, component_id: str) -> PromptComponent:
    row = session.get(PromptComponent, component_id)
    if row is None:
        raise NotFound("prompt component not found", details={"prompt_component_id": component_id})
    return row


def _check_key(component_type: str, language: str) -> None:
    if component_type not in COMPONENT_TYPES:
        raise ValidationFailed("unknown component type", code="UNKNOWN_COMPONENT_TYPE",
                               details={"type": component_type, "allowed": list(COMPONENT_TYPES)})
    if language not in component_languages():
        raise ValidationFailed("unknown language mode", code="UNKNOWN_LANGUAGE",
                               details={"language": language, "allowed": list(component_languages())})


def latest_published(session: Session, voice_agent_id: str, component_type: str,
                     language: str) -> PromptComponent | None:
    return session.scalar(
        select(PromptComponent).where(
            PromptComponent.voice_agent_id == voice_agent_id,
            PromptComponent.component_type == component_type,
            PromptComponent.language == language, PromptComponent.status == "ACTIVE")
        .order_by(PromptComponent.version.desc()).limit(1))


# ---------------------------------------------------------------------------
# drafting and publishing
# ---------------------------------------------------------------------------
def create_draft(session: Session, agent_code: str, component_type: str, language: str,
                 content: str, *, actor: str, change_note: str | None = None,
                 status: str = "DRAFT") -> PromptComponent:
    _check_key(component_type, language)
    if not content or not content.strip():
        raise ValidationFailed("a prompt component cannot be empty", code="EMPTY_COMPONENT")
    agent = _agent(session, agent_code)
    latest = session.scalar(
        select(PromptComponent).where(
            PromptComponent.voice_agent_id == agent.voice_agent_id,
            PromptComponent.component_type == component_type,
            PromptComponent.language == language)
        .order_by(PromptComponent.version.desc()).limit(1))
    open_draft = latest is not None and latest.status == "DRAFT"
    if open_draft:
        raise Conflict("this component already has an open draft; edit or publish it first",
                       code="DRAFT_EXISTS", details={"prompt_component_id":
                                                     latest.prompt_component_id})
    row = PromptComponent(
        prompt_component_id=new("prompt_component"), voice_agent_id=agent.voice_agent_id,
        component_type=component_type, language=language,
        version=(latest.version + 1) if latest else 1, content=content.strip(),
        content_hash=content_hash(content.strip()), status=status, created_by=actor,
        change_note=change_note, supersedes_id=latest.prompt_component_id if latest else None)
    session.add(row)
    session.flush()
    return row


def update_draft(session: Session, component_id: str, content: str) -> PromptComponent:
    row = get(session, component_id)
    if row.status != "DRAFT":
        raise IllegalState("only a DRAFT component can be edited; create a new version",
                           code="VERSION_IMMUTABLE", details={"status": row.status})
    if not content or not content.strip():
        raise ValidationFailed("a prompt component cannot be empty", code="EMPTY_COMPONENT")
    row.content, row.content_hash = content.strip(), content_hash(content.strip())
    session.flush()
    return row


def publish(session: Session, component_id: str) -> PromptComponent:
    """Freeze a draft. It is not live until an agent version pins it and is activated."""
    row = get(session, component_id)
    if row.status != "DRAFT":
        raise IllegalState("only a DRAFT component can be published",
                           details={"status": row.status})
    previous = latest_published(session, row.voice_agent_id, row.component_type, row.language)
    row.status = "ACTIVE"
    if previous is not None:
        previous.status = "RETIRED"
    session.flush()
    return row


def diff(session: Session, a_id: str, b_id: str) -> dict[str, Any]:
    a, b = get(session, a_id), get(session, b_id)
    lines = list(difflib.unified_diff(
        a.content.splitlines(), b.content.splitlines(),
        fromfile=f"v{a.version}", tofile=f"v{b.version}", lineterm=""))
    return {"a": {"id": a.prompt_component_id, "version": a.version, "hash": a.content_hash},
            "b": {"id": b.prompt_component_id, "version": b.version, "hash": b.content_hash},
            "same": a.content_hash == b.content_hash, "unified": "\n".join(lines)}


# ---------------------------------------------------------------------------
# pinning
# ---------------------------------------------------------------------------
def resolve_pins(session: Session, agent_code: str) -> dict[str, dict[str, str]]:
    """Resolve each of the ten types to exact component ids, for a new agent version."""
    agent, lib = _agent(session, agent_code), ensure_shared_library(session)
    pins: dict[str, dict[str, str]] = {}
    missing: list[str] = []
    for ctype in COMPONENT_TYPES:
        own = {lang: latest_published(session, agent.voice_agent_id, ctype, lang)
               for lang in component_languages()}
        own = {lang: c for lang, c in own.items() if c is not None}
        shared = {lang: latest_published(session, lib.voice_agent_id, ctype, lang)
                  for lang in component_languages()}
        shared = {lang: c for lang, c in shared.items() if c is not None}
        base = own.get("*") or shared.get("*")
        if base is None:
            missing.append(ctype)
            continue
        chosen = {"*": base}
        for lang in component_languages():
            if lang == "*":
                continue
            if lang in own:
                chosen[lang] = own[lang]
            elif "*" not in own and lang in shared:
                chosen[lang] = shared[lang]
        pins[ctype] = {lang: c.prompt_component_id for lang, c in chosen.items()}
    if missing:
        raise ValidationFailed("some prompt component types cannot be resolved",
                               code="COMPONENTS_UNRESOLVED",
                               details={"agent_code": agent_code, "missing": missing})
    return pins


def pinned_ids(pins: dict[str, Any]) -> list[str]:
    return [cid for langs in (pins or {}).values() if isinstance(langs, dict)
            for cid in langs.values()]


def fixed_prompt_tokens(session: Session, pins: dict[str, dict[str, str]]) -> int:
    """Estimated tokens of the ten components, taking each type's longest variant."""
    total = 0
    for langs in pins.values():
        sizes = []
        for cid in langs.values():
            comp = session.get(PromptComponent, cid)
            sizes.append(len(comp.content) if comp is not None else 0)
        total += (max(sizes) if sizes else 0) + SECTION_OVERHEAD_CHARS
    return math.ceil(total / 4)


def pin_problems(session: Session, version: AgentVersion, agent: VoiceAgent | None) -> list[str]:
    """Everything wrong with a version's pinned components (empty when fine)."""
    pins = (version.config or {}).get("prompt_components")
    if not isinstance(pins, dict):
        return ["prompt_components must map each component type to its pinned ids"]
    found: list[str] = []
    for ctype in COMPONENT_TYPES:
        langs = pins.get(ctype)
        if not isinstance(langs, dict) or "*" not in langs:
            found.append(f"component type '{ctype}' is not pinned (needs a '*' entry)")
    for ctype in pins:
        if ctype not in COMPONENT_TYPES:
            found.append(f"unknown prompt component type {ctype}")
    lib = session.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == SHARED_AGENT_CODE))
    for ctype, langs in pins.items():
        if not isinstance(langs, dict):
            continue
        for lang, cid in langs.items():
            comp = session.get(PromptComponent, cid) if isinstance(cid, str) else None
            if lang not in component_languages():
                found.append(f"{ctype}: unknown language mode {lang}")
            elif comp is None:
                found.append(f"{ctype}/{lang}: component {cid} does not exist")
            elif comp.component_type != ctype or comp.language != lang:
                found.append(f"{ctype}/{lang}: component {cid} is a {comp.component_type}/"
                             f"{comp.language} component")
            elif comp.voice_agent_id != version.voice_agent_id and (
                    lib is None or comp.voice_agent_id != lib.voice_agent_id):
                found.append(f"{ctype}/{lang}: component {cid} belongs to another agent")
            elif comp.status == "DRAFT":
                found.append(f"{ctype}/{lang}: component {cid} is still a DRAFT")
    if not found and agent is not None:
        budget = budget_for(agent.kind)
        fixed = fixed_prompt_tokens(session, pins)
        if fixed > budget * FIXED_PROMPT_MARGIN:
            found.append(f"the fixed prompt is about {fixed} tokens (estimate), over "
                         f"{int(FIXED_PROMPT_MARGIN * 100)}% of the {budget}-token budget")
    return found


def draft_version_with_latest_components(session: Session, agent_code: str, *, actor: str,
                                         change_note: str | None = None,
                                         overrides: dict[str, Any] | None = None) -> AgentVersion:
    """A new draft of the agent's ACTIVE config with its components re-resolved. This is
    how an agent adopts a newer shared component (or its own newer text)."""
    from cms.services.agent_versions import AgentVersionService

    svc = AgentVersionService(session)
    active = svc.active(agent_code)
    config = dict(active.config) if active is not None else {}
    config.update(overrides or {})
    config["prompt_components"] = resolve_pins(session, agent_code)
    # adopting the latest also re-pins the language packs and request specs as published now
    config["locales"] = {lang: locale.pack_hash(lang) for lang in config.get("languages", [])}
    config["specs"] = request_specs.hashes(config.get("owns_codes", []))
    return svc.create_draft(agent_code, config, actor=actor, change_note=change_note)


# ---------------------------------------------------------------------------
# which agents still run older components
# ---------------------------------------------------------------------------
def adoption_report(session: Session) -> list[dict[str, Any]]:
    """For each agent with an ACTIVE version: pinned components that a newer published
    version has superseded. Nothing here changes behaviour; it lists what could be adopted."""
    report = []
    for version, agent in session.execute(
            select(AgentVersion, VoiceAgent)
            .join(VoiceAgent, VoiceAgent.voice_agent_id == AgentVersion.voice_agent_id)
            .where(AgentVersion.status == "ACTIVE")):
        behind = []
        for ctype, langs in ((version.config or {}).get("prompt_components") or {}).items():
            for lang, cid in langs.items():
                pinned = session.get(PromptComponent, cid)
                if pinned is None:
                    continue
                newest = latest_published(session, pinned.voice_agent_id, ctype, lang)
                if newest is not None and newest.version > pinned.version:
                    behind.append({
                        "type": ctype, "language": lang,
                        "pinned": {"id": pinned.prompt_component_id, "version": pinned.version},
                        "latest": {"id": newest.prompt_component_id, "version": newest.version},
                        "shared": newest.voice_agent_id != version.voice_agent_id})
        report.append({"agent_code": agent.agent_code, "agent_version": version.version,
                       "agent_version_id": version.agent_version_id,
                       "behind": behind, "up_to_date": not behind})
    return sorted(report, key=lambda r: r["agent_code"])


# ---------------------------------------------------------------------------
# bootstrap files
# ---------------------------------------------------------------------------
def _file_key(path: Path) -> tuple[str, str]:
    """``persona.md`` -> (persona, *); ``persona.hinglish.md`` -> (persona, hinglish)."""
    parts = path.stem.split(".", 1)
    return parts[0], (parts[1] if len(parts) == 2 else "*")


def bootstrap_files(directory: Path | None = None) -> dict[tuple[str, str, str], str]:
    """(agent_code, type, language) -> text for every file under agents/prompts."""
    found: dict[tuple[str, str, str], str] = {}
    root = directory or PROMPTS_DIR
    for agent_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        for path in sorted(agent_dir.glob("*.md")):
            ctype, lang = _file_key(path)
            found[(agent_dir.name, ctype, lang)] = path.read_text(encoding="utf-8").strip()
    return found


def load_bootstrap(session: Session, directory: Path | None = None) -> dict[str, int]:
    """Create version 1 (published) for every file that has no component yet. Idempotent.
    After that, the database is the source of truth and edits go through drafts."""
    ensure_shared_library(session)
    created = skipped = 0
    for (agent_code, ctype, lang), text in bootstrap_files(directory).items():
        agent = _agent(session, agent_code)
        exists = session.scalar(select(func.count(PromptComponent.prompt_component_id)).where(
            PromptComponent.voice_agent_id == agent.voice_agent_id,
            PromptComponent.component_type == ctype, PromptComponent.language == lang))
        if exists:
            skipped += 1
            continue
        create_draft(session, agent_code, ctype, lang, text, actor="system",
                     change_note="Seeded from agents/prompts", status="ACTIVE")
        created += 1
    return {"created": created, "skipped": skipped}


def drift_vs_files(session: Session, directory: Path | None = None) -> list[str]:
    """Warnings (not failures) where the latest published component differs from its
    bootstrap file. The database is authoritative after seeding, so this only tells a
    developer that a file edit has not been applied."""
    warnings = []
    for (agent_code, ctype, lang), text in bootstrap_files(directory).items():
        agent = session.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == agent_code))
        live = latest_published(session, agent.voice_agent_id, ctype, lang) if agent else None
        if live is None:
            warnings.append(f"{agent_code}/{ctype}/{lang}: file has no published component")
        elif live.content_hash != content_hash(text):
            warnings.append(f"{agent_code}/{ctype}/{lang}: file differs from published "
                            f"v{live.version} (edit through a draft, or run make reset)")
    return warnings
