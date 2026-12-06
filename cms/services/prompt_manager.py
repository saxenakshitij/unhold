"""Assemble an agent's prompt for one turn.

``assemble`` is the single path used by the voice harness every turn *and* by the
console preview, so what an operator previews is what the model receives. It is
read-only: it writes nothing and takes no locks, which is also what makes it safe to
call from a preview endpoint.

What goes in, in this order:

1.  the ten prompt components, **only the ids pinned by the agent version** (shared
    ones included; nothing resolves "latest" at runtime), choosing the caller's
    language-mode variant if one is pinned and the pinned ``*`` text otherwise;
2.  the program policies that apply to *this* agent, fetched fresh every turn;
3.  a live context block in which every item says where it came from, when, and
    whether it is authoritative.

Policies are business configuration, not agent configuration: activating or deactivating
one changes the next turn's prompt with no new session and no new agent version. Each
turn's manifest records the exact policy version and rules hash used, and why it was
included.

Policy selection is deterministic. Agents get every policy for the codes they own (a
request policy whose ``service_request_code`` is owned; a support policy whose code is
owned, or that applies to a whole category the agent owns codes in). Knowing the active
task never narrows the list unless the prompt is over budget, and with no active task
yet nothing is dropped. A support policy is shown only while the policy it tags is also
ACTIVE. The coordinator owns no codes and gets the program header only.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agents.harness import locale
from cms.core import clock
from cms.core.config import settings
from cms.core.errors import IllegalState, NotFound
from cms.core.pii import mask_json
from cms.domain import request_specs
from cms.domain.catalogue import BY_CODE
from cms.models import (Account, Customer, Policy, Program, VoiceAgent, VoiceSession)
from cms.models_agent import (AgentVersion, CustomerMemory, PromptComponent, RequestSpec,
                              ToolConfirmation)
from cms.services.agent_brief import brief_for
from cms.services.agent_registry import code_owners
from cms.services.policy import PolicyEngine
from cms.services.prompt_components import budget_for, estimate_tokens

#: Component sections, in the order they appear in the prompt.
SECTION_ORDER = ("system", "persona", "objective", "guidelines", "guardrails", "tools",
                 "recovery", "escalation", "closing", "context")
SOURCES = ("CMS", "POLICY_ENGINE", "SESSION", "CONVERSATION", "MEMORY")
AUTHORITATIVE_SOURCES = frozenset({"CMS", "POLICY_ENGINE", "SESSION"})
MAX_ENTITIES_KEPT = 5


#: A prompt line that starts with one of these marks is rendered only when caller verification is
#: required (``[[VERIFY]]``) or not required (``[[NO_VERIFY]]``); the mark itself is never shown.
VERIFY_MARK, NO_VERIFY_MARK = "[[VERIFY]] ", "[[NO_VERIFY]] "
#: Appended to the coordinator's prompt when verification is off and its pinned text carries no
#: ``[[NO_VERIFY]]`` line (a prompt published before the setting existed).
NO_VERIFY_NOTICE = (
    "The caller is already identified for this call by the system, so there is nothing to verify: "
    "never ask for a date of birth, a father's name, card digits, mobile digits, a security question "
    "or any other identification, and ignore such details if the caller volunteers them. This "
    "overrides anything above about verifying the caller.")


def render_verification(text: str, required: bool) -> str:
    """The prompt text for this setting: lines marked for the other setting are left out."""
    if VERIFY_MARK.strip() not in text and NO_VERIFY_MARK.strip() not in text:
        return text
    out: list[str] = []
    for line in text.split("\n"):
        if line.startswith(VERIFY_MARK):
            if required:
                out.append(line[len(VERIFY_MARK):])
        elif line.startswith(NO_VERIFY_MARK):
            if not required:
                out.append(line[len(NO_VERIFY_MARK):])
        else:
            out.append(line)
    return "\n".join(out)


def language_mode(value: str | None) -> str:
    """Normalise to a language the locale registry knows (English when it does not)."""
    return locale.normalise(value)


def _sha(value: Any) -> str:
    blob = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str,
                                                          separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _utc(value: datetime | None) -> datetime | None:
    return value.replace(tzinfo=timezone.utc) if value is not None and value.tzinfo is None \
        else value


@dataclass
class ContextItem:
    label: str
    value: Any
    source: str
    observed_at: datetime | None
    authoritative: bool
    expires_at: datetime | None = None
    #: Opaque ids the model must see verbatim (the account id, a confirmation id).
    raw: bool = False

    def line(self) -> str:
        when = self.observed_at.strftime("%H:%MZ") if self.observed_at else "earlier"
        trust = "authoritative" if self.authoritative else "not authoritative"
        value = self.value if isinstance(self.value, str) else json.dumps(self.value,
                                                                        default=str)
        return f"[{self.source} · {when} · {trust}] {self.label}: {value}"


@dataclass
class AssembledPrompt:
    text: str
    sections: list[tuple[str, str]]
    manifest: dict[str, Any]
    prompt_hash: str
    policy_ids: list[str]
    component_ids: list[str]
    agent_version_id: str
    language_mode: str
    token_estimate: int
    budget_tokens: int
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# policies
# ---------------------------------------------------------------------------
def _policy_selection(session: Session, owned: set[str], program_id: str, as_of: date,
                      ) -> list[dict[str, Any]]:
    """Every active, in-date policy of this program that applies to the owned codes,
    each with the reason it was included. Same inputs, same list, same order."""
    categories = {BY_CODE[c].category for c in owned if c in BY_CODE}
    engine = PolicyEngine(session)
    chosen: list[dict[str, Any]] = []

    for p in engine.with_category(program_id, "SERVICE_REQUEST", as_of=as_of):
        code = str((p.rules or {}).get("service_request_code") or "").upper()
        if code in owned:
            chosen.append({"policy": p, "kind": "REQUEST", "code": code,
                           "reason": f"owns {code} (request policy)"})

    support = engine.with_category(program_id, "SUPPORT", as_of=as_of)
    if support:
        active_det = {p.policy_code for p in session.scalars(select(Policy).where(
            Policy.program_id == program_id, Policy.policy_category != "SUPPORT",
            Policy.policy_status == "ACTIVE"))}
        for sp in support:
            rules = sp.rules or {}
            det = rules.get("tagged_deterministic_policy_code")
            if det and det not in active_det:
                continue                 # its tagged policy is not ACTIVE: not visible
            code_scope = str(rules.get("catalogue_code") or "*").upper()
            cat_scope = str(rules.get("applies_to_category") or "REQUEST").upper()
            if code_scope in owned:
                reason = f"owns {code_scope} (support policy)"
            elif code_scope == "*" and cat_scope in categories:
                reason = f"support policy for every {cat_scope} code the agent owns"
            else:
                continue
            chosen.append({"policy": sp, "kind": "SUPPORT", "code": code_scope,
                           "category": cat_scope, "reason": reason})
    return chosen


def supported_codes(session: Session, agent_code: str) -> set[str]:
    """The codes this agent's ACTIVE version has a published, pinned spec for."""
    version = session.scalar(
        select(AgentVersion).join(VoiceAgent, VoiceAgent.voice_agent_id == AgentVersion.voice_agent_id)
        .where(VoiceAgent.agent_code == agent_code, AgentVersion.status == "ACTIVE"))
    pins = ((version.config if version else {}) or {}).get("specs") or {}
    out: set[str] = set()
    for code, digest in pins.items():
        row = session.scalar(select(RequestSpec).where(
            RequestSpec.code == code, RequestSpec.content_hash == digest))
        if row is not None and not (row.content or {}).get("retired_for_voice"):
            out.add(code)                      # a code retired for voice is simply not supported
    return out


def routing_table(session: Session, direction: str, exclude: str) -> dict[str, list[str]]:
    """agent -> the catalogue codes it owns, from the ACTIVE versions. The coordinator is
    told these as its vocabulary, so a code added to an agent reaches it with no prompt edit.
    Fail closed: for an agent whose specs are required, a code without a pinned spec is not offered."""
    table: dict[str, list[str]] = {}
    for code, agents in code_owners(session, direction=direction).items():
        for agent in agents:
            if agent != exclude:
                table.setdefault(agent, []).append(code)
    for agent in list(table):
        if request_specs.spec_required(agent):
            ok = supported_codes(session, agent)
            table[agent] = [c for c in table[agent] if c in ok]
        # a route group is one line for the coordinator: its lead; the specialist picks the member
        table[agent] = [c for c in table[agent] if c not in request_specs.group_followers()]
    return {agent: sorted(codes) for agent, codes in sorted(table.items()) if codes}


def route_hints(session: Session, direction: str, exclude: str) -> dict[str, str]:
    """code -> the one-line hint from the spec its owner's ACTIVE version pinned, so what the
    coordinator reads is released the same way as everything else."""
    hints: dict[str, str] = {}
    for code, agents in code_owners(session, direction=direction).items():
        owner = next((a for a in agents if a != exclude), None)
        if owner is None:
            continue
        version = session.scalar(
            select(AgentVersion).join(VoiceAgent, VoiceAgent.voice_agent_id == AgentVersion.voice_agent_id)
            .where(VoiceAgent.agent_code == owner, AgentVersion.status == "ACTIVE"))
        digest = ((version.config if version else {}) or {}).get("specs", {}).get(code)
        row = digest and session.scalar(select(RequestSpec).where(
            RequestSpec.code == code, RequestSpec.content_hash == digest))
        hint = row and (row.content or {}).get("route_hint")
        if hint:
            hints[code] = hint
    return hints


def _policy_text(item: dict[str, Any]) -> str:
    p: Policy = item["policy"]
    if item["kind"] == "REQUEST":
        return brief_for(p.policy_category, p.rules or {}, policy_name=p.policy_name,
                         policy_code=p.policy_code)["text"]
    rules = p.rules or {}
    det = rules.get("tagged_deterministic_policy_code", "-")
    return (f"- [{item['category']} / {item['code']} | Deterministic: {det}] "
            f"{p.policy_name}: {rules.get('agent_instructions', '')}")


# ---------------------------------------------------------------------------
# live context
# ---------------------------------------------------------------------------
def _entity_items(entities: dict[str, Any] | None, now: datetime) -> list[ContextItem]:
    items = []
    for key, raw in (entities or {}).items():
        if isinstance(raw, dict) and "value" in raw:
            when = raw.get("observed_at")
            observed = datetime.fromisoformat(when) if isinstance(when, str) else None
            items.append(ContextItem(
                label=str(key), value=raw["value"], source=str(raw.get("source") or "CONVERSATION"),
                observed_at=_utc(observed), authoritative=bool(raw.get("authoritative", False))))
        else:
            items.append(ContextItem(label=str(key), value=raw, source="CONVERSATION",
                                     observed_at=None, authoritative=False))
    return sorted(items, key=lambda i: i.observed_at or datetime.min.replace(tzinfo=timezone.utc))


def _context_items(session: Session, *, account: Account, program: Program,
                   customer: Customer | None, vs: VoiceSession | None, mode: str,
                   task_ref: str | None, now: datetime) -> list[ContextItem]:
    items = [
        ContextItem("account_id", account.account_id, "CMS", now, True, raw=True),
        ContextItem("program", program.program_name, "CMS", now, True),
        ContextItem("reply language mode", mode, "SESSION", now, True),
    ]
    if customer is not None:
        items.append(ContextItem("caller first name", customer.customer_first_name,
                                 "CMS", now, True))
    if task_ref:
        items.append(ContextItem("active task", task_ref, "SESSION", now, True))
    if vs is None:
        items.append(ContextItem("caller verified", False, "SESSION", now, True))
        return items

    verified = (vs.verified_at is not None and vs.verified_account_id == account.account_id
                and vs.verification_locked_at is None)
    items.append(ContextItem(
        "caller verified", True if verified else False, "SESSION",
        _utc(vs.verified_at) if verified else now, True))
    if verified and vs.verification_method:
        items.append(ContextItem("verification method", vs.verification_method, "SESSION",
                                 _utc(vs.verified_at), True))
    if vs.verification_locked_at is not None:
        items.append(ContextItem("verification", "locked: hand the call to a human",
                                 "SESSION", _utc(vs.verification_locked_at), True))
    if vs.active_agent:
        items.append(ContextItem("active agent", vs.active_agent, "SESSION", now, True))
    if vs.pending_intents:
        items.append(ContextItem("queued requests", vs.pending_intents, "CONVERSATION", None, False))
    if vs.parked_tasks:
        items.append(ContextItem("parked tasks", vs.parked_tasks, "CONVERSATION", None, False))
    if vs.context_summary:
        items.append(ContextItem("earlier in this call", vs.context_summary, "CONVERSATION",
                                 None, False))
    items.extend(ContextItem(f"caller said: {i.label}", i.value, i.source, i.observed_at,
                             i.authoritative) for i in _entity_items(vs.entities, now))

    pending = session.scalar(select(ToolConfirmation).where(
        ToolConfirmation.session_id == vs.voice_session_id,
        ToolConfirmation.status == "PENDING", ToolConfirmation.expires_at > now)
        .order_by(ToolConfirmation.created_at.desc()).limit(1))
    if pending is not None:
        items.append(ContextItem(
            "waiting for the caller's yes",
            f"{pending.read_back} (confirmation_id {pending.confirmation_id})",
            "SESSION", _utc(pending.created_at), True, raw=True))
    return items


def _memory_items(session: Session, customer_id: str | None, now: datetime) -> list[ContextItem]:
    if not customer_id:
        return []
    rows = session.scalars(select(CustomerMemory).where(
        CustomerMemory.customer_id == customer_id,
        (CustomerMemory.expires_at.is_(None)) | (CustomerMemory.expires_at > now))
        .order_by(CustomerMemory.observed_at.desc()).limit(10))
    return [ContextItem(f"hint from an earlier call, {m.memory_key.lower()}", m.value, "MEMORY",
                        _utc(m.observed_at), False, expires_at=_utc(m.expires_at))
            for m in rows]


def _render_items(items: list[ContextItem]) -> str:
    """One masked line per item. Opaque ids (``raw``) are inserted unmasked afterwards."""
    masked = mask_json([{"label": i.label, "value": i.value} for i in items])
    lines = []
    for item, safe in zip(items, masked):
        shown = ContextItem(item.label, item.value if item.raw else safe["value"], item.source,
                            item.observed_at, item.authoritative)
        lines.append(shown.line())
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# assemble
# ---------------------------------------------------------------------------
def _pinned_specs(session: Session, version: AgentVersion,
                  owned: set[str]) -> dict[str, request_specs.Spec]:
    """The exact specifications this version pinned (published rows, read by hash)."""
    pins = (version.config or {}).get("specs") or {}
    found: dict[str, request_specs.Spec] = {}
    for code, digest in pins.items():
        if code not in owned:
            continue
        row = session.scalar(select(RequestSpec).where(RequestSpec.code == code,
                                                       RequestSpec.content_hash == digest))
        if row is not None:
            found[code] = request_specs.Spec(code, row.content, digest)
    return found


def _spec_index(code: str, spec: request_specs.Spec | None) -> str:
    if spec is not None:
        return request_specs.render_index(spec)
    entry = BY_CODE.get(code)
    return f"{code}: {entry.name if entry else code}"


def assemble(session: Session, *, agent_code: str, account_id: str,
             session_id: str | None = None, language: str | None = None,
             task_ref: str | None = None, version_id: str | None = None,
             as_of: date | None = None, now: datetime | None = None,
             require_verification: bool | None = None) -> AssembledPrompt:
    now = now or datetime.now(timezone.utc)
    required = settings.require_caller_verification if require_verification is None \
        else require_verification
    as_of = as_of or clock.today()

    agent = session.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == agent_code))
    if agent is None or agent.kind == "library":
        raise NotFound("agent not found", details={"agent_code": agent_code})
    version = (session.get(AgentVersion, version_id) if version_id else session.scalar(
        select(AgentVersion).where(AgentVersion.voice_agent_id == agent.voice_agent_id,
                                   AgentVersion.status == "ACTIVE")))
    if version is None or version.voice_agent_id != agent.voice_agent_id:
        raise IllegalState("agent has no such version to assemble", code="NO_ACTIVE_VERSION",
                           details={"agent_code": agent_code, "version_id": version_id})

    account = session.get(Account, account_id)
    program = session.get(Program, account.program_id) if account else None
    if account is None or program is None:
        raise NotFound("account not found", details={"account_id": account_id})
    customer = session.get(Customer, account.customer_id)
    vs = session.get(VoiceSession, session_id) if session_id else None
    if vs is not None and vs.account_id and vs.account_id != account_id:
        raise IllegalState("this call is about a different account", code="ACCOUNT_MISMATCH")
    mode = language_mode(language or (vs.language if vs else None))

    # 1. components: only what the version pinned
    pins = (version.config or {}).get("prompt_components") or {}
    parts: list[tuple[str, str]] = []
    manifest_components = []
    marked_for_off = False          # the pinned text itself has lines for "verification not required"
    for ctype in SECTION_ORDER:
        langs = pins.get(ctype) or {}
        chosen_lang = mode if mode in langs else "*"
        comp = session.get(PromptComponent, langs.get(chosen_lang)) if chosen_lang in langs else None
        if comp is None:
            raise IllegalState(f"version does not pin a '{ctype}' component",
                               code="COMPONENT_NOT_PINNED",
                               details={"agent_version_id": version.agent_version_id,
                                        "type": ctype})
        marked_for_off = marked_for_off or NO_VERIFY_MARK.strip() in comp.content
        parts.append((ctype, render_verification(comp.content, required)))
        manifest_components.append({"type": ctype, "language": chosen_lang,
                                    "id": comp.prompt_component_id,
                                    "content_hash": comp.content_hash})

    # 2. policies for this agent
    owned = set((version.config or {}).get("owns_codes") or [])
    policy_items = _policy_selection(session, owned, account.program_id, as_of)

    # 3. live context
    context = _context_items(session, account=account, program=program, customer=customer,
                             vs=vs, mode=mode, task_ref=task_ref, now=now)
    memory = _memory_items(session, customer.customer_id if customer else None, now)

    specs = _pinned_specs(session, version, owned)
    retired_codes = {c for c, sp in specs.items() if sp.get("retired_for_voice")}
    routing = routing_table(session, agent.direction, agent.agent_code) \
        if agent.kind == "coordinator" else {}
    hints = route_hints(session, agent.direction, agent.agent_code) if routing else {}
    budget = budget_for(agent.kind)
    dropped: list[str] = []
    warnings: list[str] = []

    def build() -> list[tuple[str, str]]:
        header = (f"Program: {program.program_name} ({program.programme_code}). "
                  f"Interest-free days {program.interest_free_days}, grace days "
                  f"{program.grace_days}, GST {program.gst_bp / 100:.2f}%.")
        policy_block = [header]
        if owned:
            policy_block.append("ACTIVE PROGRAM POLICIES FOR YOUR REQUEST TYPES:" if policy_items
                                else "No program policy applies to your request types.")
        policy_block += [_policy_text(i) for i in policy_items]
        built = [(name.upper(), body) for name, body in parts]
        terms = {k: v for k, v in (locale.get(mode).table("glossary").items()
                                   if mode != locale.REFERENCE else [])
                 if v != locale.term(k, locale.REFERENCE)}
        if terms:
            built.append(("PREFERRED TERMS", "Use these words for these ideas in this language:\n"
                          + "\n".join(f"- {locale.term(k, locale.REFERENCE)}: {v}"
                                      for k, v in terms.items())))
        if agent.kind == "specialist" and owned:
            built.append(("YOUR REQUEST CODES", "These are the exact codes for what you handle. "
                          "Use them exactly as written in tool arguments, never a variation:\n"
                          + "\n".join(_spec_index(c, specs.get(c)) for c in sorted(owned)
                                      if c not in retired_codes)))
            focus = specs.get((task_ref or "").upper())
            if focus is not None:
                group = [specs[c] for c in request_specs.group_of(focus.code) if c in specs]
                built.append(("THE REQUEST YOU ARE WORKING ON" if len(group) <= 1 else
                              "THE REQUESTS THIS TASK COULD BE (choose the one the caller asked for)",
                              "\n\n".join(request_specs.render_full(g) for g in group) if len(group) > 1
                              else request_specs.render_full(focus)))
        if agent.kind == "coordinator" and not required and not marked_for_off:
            built.append(("CALLER IDENTIFICATION", NO_VERIFY_NOTICE))
        built.append(("PROGRAM POLICIES", "\n".join(policy_block)))
        if routing:
            built.append(("REQUEST CODES", "Use only these codes in intents; the system picks "
                          "the specialist.\n" + "\n".join(
                              f"{agent}: " + ", ".join(
                                  f"{c} ({hints[c]})" if c in hints else c for c in codes)
                              for agent, codes in routing.items())))
        built.append(("LIVE CONTEXT", _render_items(context + memory)))
        return built

    def render(built: list[tuple[str, str]]) -> str:
        return "\n\n".join(f"## {name}\n{body}" for name, body in built)

    sections = build()
    text = render(sections)
    # Over budget: drop in a fixed order. With no active task, policies are never dropped.
    if estimate_tokens(text) > budget and memory:
        dropped.append(f"{len(memory)} memory hint(s)")
        memory = []
        sections = build()
        text = render(sections)
    if estimate_tokens(text) > budget and task_ref:
        kept = [i for i in policy_items if i["code"] in (task_ref, "*")]
        if len(kept) < len(policy_items):
            dropped.append(f"{len(policy_items) - len(kept)} policy(ies) unrelated to {task_ref}")
            policy_items = kept
            sections = build()
            text = render(sections)
    if estimate_tokens(text) > budget:
        convo = [i for i in context if i.label.startswith("caller said: ")]
        for extra in convo[:-MAX_ENTITIES_KEPT]:
            context.remove(extra)
        if len(convo) > MAX_ENTITIES_KEPT:
            dropped.append(f"{len(convo) - MAX_ENTITIES_KEPT} older caller detail(s)")
            sections = build()
            text = render(sections)
    if estimate_tokens(text) > budget:
        warnings.append(f"prompt is about {estimate_tokens(text)} tokens (estimate), over the "
                        f"{budget}-token budget; nothing further can be dropped safely")

    manifest = {
        "agent_code": agent.agent_code, "agent_version_id": version.agent_version_id,
        "config_hash": version.config_hash, "language_mode": mode,
        "locale_pack": locale.pack_hash(mode),
        "program_id": account.program_id, "components": manifest_components,
        "caller_verification": "required" if required else "not_required",
        "policies": [{"policy_id": i["policy"].policy_id, "policy_code": i["policy"].policy_code,
                      "version": i["policy"].policy_version,
                      "rules_hash": _sha(i["policy"].rules or {}), "reason": i["reason"]}
                     for i in policy_items],
        "context": [{"label": c.label, "source": c.source, "authoritative": c.authoritative}
                    for c in context + memory],
        "routing": routing,
        "owned_codes": sorted(owned) if agent.kind == "specialist" else [],
        "specs": {c: s.hash for c, s in specs.items()},
        "dropped": dropped,
    }
    return AssembledPrompt(
        text=text, sections=sections, manifest=manifest,
        prompt_hash=_sha(_sha(manifest) + "\n" + text),
        policy_ids=[i["policy"].policy_id for i in policy_items],
        component_ids=[c["id"] for c in manifest_components],
        agent_version_id=version.agent_version_id, language_mode=mode,
        token_estimate=estimate_tokens(text), budget_tokens=budget, warnings=warnings)
