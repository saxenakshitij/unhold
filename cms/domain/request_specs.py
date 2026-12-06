"""Request specifications: the operational knowledge a specialist works from.

One YAML file per catalogue code in ``specs/requests/``, checked against
``specs/request_spec.schema.json``. A spec says what problem the customer is solving, what
must be true first, what to collect and from where, the ordered workflow, the decision rules,
what is read back, which tool and service execute it and how each outcome is worded.

A spec *guides* the agent. It is never the authority: ``ServiceRequestService.validate``,
the policy engine and the CMS decide, and the tests prove the spec agrees with them (the
examples in each spec must pass or fail the real validation as stated).

Specs are code-owned, like tool contracts: they change in the same commit as the validation
they describe, are published read-only to ``request_spec`` with a content hash, and an agent
version pins the hashes it was released with.
"""
from __future__ import annotations

import hashlib
import json
import string
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from cms.core.config import BASE_DIR
from cms.domain.catalogue import BY_CODE

SPECS_DIR = BASE_DIR / "specs" / "requests"
SCHEMA_PATH = BASE_DIR / "specs" / "request_spec.schema.json"

#: True once every catalogue code an inbound specialist owns has a spec (W6 slice 3): a missing
#: spec is then a release blocker and the harness refuses the code (fail closed).
COVERAGE_COMPLETE = True

#: Fail closed: for these agents a request code runs through the harness only if the agent's ACTIVE
#: version pins a published spec for it (the coordinator is not offered the code, and the harness
#: refuses it if it is named anyway). Each specialist joins as its specs land; at COVERAGE_COMPLETE
#: every specialist is covered.
SPEC_REQUIRED_AGENTS = frozenset({"card_specialist", "waiver_specialist"})


def retired(code: str) -> bool:
    """A request the product decided not to offer by voice (``retired_for_voice`` in its spec)."""
    spec = get(code)
    return bool(spec and spec.get("retired_for_voice"))


def spec_required(agent_code: str) -> bool:
    return COVERAGE_COMPLETE or agent_code in SPEC_REQUIRED_AGENTS

_KIND_BY_CATEGORY = {"REQUEST": "request", "COMPLAINT": "complaint", "QUERY": "query"}


@dataclass(frozen=True)
class Spec:
    code: str
    data: dict[str, Any]
    hash: str

    @property
    def kind(self) -> str:
        return self.data["kind"]

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)


def content_hash(data: dict[str, Any]) -> str:
    blob = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


@lru_cache(maxsize=1)
def _validator() -> Draft202012Validator:
    return Draft202012Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))


def schema_errors(data: dict[str, Any]) -> list[str]:
    return [f"{'/'.join(str(p) for p in e.absolute_path) or '<spec>'}: {e.message}"
            for e in sorted(_validator().iter_errors(data), key=lambda e: list(e.absolute_path))]


def _parse(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


@lru_cache(maxsize=1)
def load_all() -> dict[str, Spec]:
    specs: dict[str, Spec] = {}
    for path in sorted(SPECS_DIR.glob("*.yaml")):
        data = _parse(path)
        specs[str(data.get("code") or path.stem)] = Spec(
            str(data.get("code") or path.stem), data, content_hash(data))
    return specs


def reload() -> None:
    load_all.cache_clear()
    owners.cache_clear()
    _groups.cache_clear()


def get(code: str) -> Spec | None:
    return load_all().get(code)


def hashes(codes: list[str] | set[str] | tuple[str, ...]) -> dict[str, str]:
    """Hash of the spec of each code that has one (what an agent version pins)."""
    specs = load_all()
    return {c: specs[c].hash for c in sorted(codes) if c in specs}


def coverage() -> list[str]:
    """Catalogue codes that still have no spec (queries get a reduced spec but need one too)."""
    return sorted(set(BY_CODE) - set(load_all()))


# ---------------------------------------------------------------------------
# what the agent reads
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def _groups() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for code, spec in load_all().items():
        if spec.get("route_group"):
            out.setdefault(spec["route_group"], []).append(code)
    return {g: sorted(codes) for g, codes in out.items()}


def group_of(code: str) -> list[str]:
    """The codes the coordinator treats as one (its own code alone when it has no group)."""
    spec = get(code)
    group = spec.get("route_group") if spec else None
    return _groups().get(group, [code]) if group else [code]


def group_followers() -> set[str]:
    """Group members the coordinator is not offered (every member except the lead)."""
    return {c for codes in _groups().values() for c in codes if not (get(c) or {}).get("route_lead")}


def render_index(spec: Spec) -> str:
    return f"{spec.code}: {spec['intent']}"


def render_full(spec: Spec) -> str:
    """The spec as compact prompt text for the request the agent is working on."""
    d = spec.data
    lines = [f"{spec.code} ({spec.kind}). {d['intent']}"]
    pre = d.get("preconditions") or {}
    if pre.get("account"):
        lines.append("Before: " + "; ".join(pre["account"]) + ".")
    if d.get("required"):
        lines.append("Needs:")
        for r in d["required"]:
            where = {"caller": "ask the caller", "cms": "from the account",
                     "catalogue": "from the catalogue"}.get(r["source"],
                                                            f"use {r['source'].split(':', 1)[-1]}")
            extra = f" one of {', '.join(r['values'])}" if r.get("values") else ""
            ask = f' Ask: "{r["ask"]}"' if r.get("ask") else ""
            opt = " (optional)" if r.get("optional") else ""
            if r.get("infer"):
                where = "take it from what the caller already said; do not interrogate"
            lines.append(f"- {r['field']}{extra}{opt}: {where}.{ask}")
    mine = [s for s in d["workflow"] if s.get("who", "agent") == "agent"]
    system = [s for s in d["workflow"] if s.get("who") == "harness"]
    lines.append("Your steps:")
    for i, s in enumerate(mine, 1):
        tool = f" ({s['tool']})" if s.get("tool") else ""
        lines.append(f"{i}. {s['do']}{tool}")
    if system:
        lines.append("Then the system does the following itself. Not your job, and not a reason "
                     "to finish early:")
        for s in system:
            lines.append(f"- {s['do']}")
    if d.get("decision_rules"):
        lines.append("Rules:")
        for r in d["decision_rules"]:
            note = f" {r['note']}" if r.get("note") else ""
            lines.append(f"- If {r['when']}: {r['then'].replace('_', ' ')}.{note}")
    if d.get("follow_up"):
        lines.append("After: " + d["follow_up"])
    return "\n".join(lines)


def enum_problem(code: str, parameters: dict[str, Any]) -> dict[str, Any] | None:
    """A required choice the specialist left out or got wrong, in the words it needs to put it
    right. Only enum fields the caller decides (not defaults the system fills in)."""
    spec = get(code)
    if spec is None:
        return None
    for field in spec.get("required", []):
        if field["type"] != "enum" or field.get("optional") or field["source"] == "catalogue":
            continue
        if field.get("target", "parameters") != "parameters":
            continue
        value = str(parameters.get(field["field"]) or "").upper()
        if value not in {v.upper() for v in field["values"]}:
            return {"field": field["field"], "values": list(field["values"]),
                    "message": f"{field['field']} must be one of {', '.join(field['values'])} "
                               f"(put it in parameters_json)."}
    return None


def stated_problem(code: str, parameters: dict[str, Any], caller_words: str) -> dict[str, Any] | None:
    """A value the specialist passed that the caller never said. Fields marked
    ``must_be_stated`` (an on/off the agent must not assume) need a cue in the caller's own words;
    without one the specialist is told what to do instead (often: use the neighbouring code)."""
    from agents.harness.lexicon import mentions_on_off

    spec = get(code)
    if spec is None:
        return None
    for field in spec.get("required", []):
        if not field.get("must_be_stated") or field.get("target", "parameters") != "parameters":
            continue
        if field["field"] in parameters and field["type"] == "boolean" and not mentions_on_off(caller_words):
            out = {"field": field["field"],
                   "message": field.get("if_not_stated")
                   or f"The caller has not said {field['field']}. Ask them; never assume it."}
            use = field.get("if_not_stated_use")
            if use and all(k in parameters for k in use["keep"]):
                # the exact request that says only what the caller said: no on/off to guess
                out["retry_with"] = {"service_request_code": use["code"],
                                     "parameters": {k: parameters[k] for k in use["keep"]}}
            return out
    return None


# ---------------------------------------------------------------------------
# cross-checks: a spec that disagrees with the code it describes is a defect
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def owners() -> dict[str, Any]:
    """code -> the sheet (agent) that owns it, from docs/agents."""
    from cms.domain.agent_sheets import load_sheets

    out: dict[str, Any] = {}
    for sheet in load_sheets():
        for code in sheet.owns_codes:
            out[code] = sheet
    return out


def _placeholders(template: str) -> set[str]:
    return {n for _, n, _, _ in string.Formatter().parse(template) if n}


def spec_problems(spec: Spec) -> list[str]:
    from agents.tool_contracts import BY_NAME
    from agents.harness import locale
    from cms.services.sr_policy import ELIGIBILITY_CHECKS

    d, code = spec.data, spec.code
    found = [f"{code}: {e}" for e in schema_errors(d)]
    if found:
        return found
    entry = BY_CODE.get(code)
    if entry is None:
        return [f"{code}: not a catalogue code"]
    if d["code"] != code:
        found.append(f"{code}: file code {d['code']} differs")
    if d["kind"] != _KIND_BY_CATEGORY.get(entry.category):
        found.append(f"{code}: kind {d['kind']} but the catalogue says {entry.category}")
    sheet = owners().get(code)
    if sheet is None:
        found.append(f"{code}: no agent owns it")
        return found

    from cms.domain import journeys

    known = journeys.load(sheet.agent_id)
    if known:
        for journey in d["journeys"]:
            if journey not in known:
                found.append(f"{code}: journey {journey} is not in specs/journeys/{sheet.agent_id}.yaml")

    fields = {r["field"]: r for r in d.get("required", [])}
    for param in entry.params:
        if param not in fields:
            found.append(f"{code}: catalogue parameter {param} is not in required")
    for r in d.get("required", []):
        if r["source"].startswith("tool:"):
            tool = r["source"].split(":", 1)[1]
            if tool not in BY_NAME:
                found.append(f"{code}: {r['field']} comes from unknown tool {tool}")
            elif tool not in sheet.tools:
                found.append(f"{code}: {r['field']} comes from {tool}, which {sheet.agent_id} "
                             f"may not use")

    for s in d["workflow"]:
        tool = s.get("tool")
        if tool and s.get("who", "agent") == "agent":
            if tool not in BY_NAME:
                found.append(f"{code}: step {s['step']} uses unknown tool {tool}")
            elif tool not in sheet.tools:
                found.append(f"{code}: step {s['step']} uses {tool}, which {sheet.agent_id} "
                             f"may not use")

    for rule in d.get("after_success", []):
        if rule["offer"] not in BY_CODE:
            found.append(f"{code}: after_success offers unknown code {rule['offer']}")
        elif rule["offer"] not in owners():
            found.append(f"{code}: after_success offers {rule['offer']}, which no agent owns")
        field = fields.get(rule["when"]["field"])
        if field is None or field["type"] != "enum":
            found.append(f"{code}: after_success reads {rule['when']['field']}, which is not an enum field")
        else:
            unknown = set(rule["when"]["in"]) - set(field["values"])
            if unknown:
                found.append(f"{code}: after_success names values {sorted(unknown)} the field does not allow")

    execution = d["execution"]
    if execution["code"] != code:
        found.append(f"{code}: execution.code is {execution['code']}")
    if execution["tool"] not in sheet.tools:
        found.append(f"{code}: executes with {execution['tool']}, which {sheet.agent_id} "
                     f"may not use")
    expected_tool = {"request": "log_service_request", "complaint": "log_complaint_or_dispute",
                     "query": "answer_customer_query"}[d["kind"]]
    if execution["tool"] != expected_tool and not (
            d["kind"] == "complaint" and execution["tool"] == "log_service_request"):
        found.append(f"{code}: a {d['kind']} executes with {expected_tool}, not {execution['tool']}")

    known_checks = {c["key"] for c in ELIGIBILITY_CHECKS}
    names = list((d.get("preconditions") or {}).get("policy_checks", []))
    names += [r["check"] for r in d.get("decision_rules", []) if r.get("check")]
    for name in names:
        if name not in known_checks:
            found.append(f"{code}: unknown policy check {name}")

    confirmation = d.get("confirmation")
    if confirmation:
        args = confirmation["args"]
        for key, arg in args.items():
            if arg["render"] == "effect" or arg["render"].startswith("fee:"):
                continue                               # computed, not read from a field
            if "field" not in arg:
                found.append(f"{code}: confirmation {key} needs a field")
            elif arg["field"] not in fields:
                found.append(f"{code}: confirmation {key} reads unknown field {arg['field']}")
        if confirmation.get("final"):
            for loc in locale.ids():
                if locale.lookup("phrases", confirmation["final"], loc) is None:
                    found.append(f"{code}: final confirmation {confirmation['final']} missing in {loc}")
        variants = confirmation.get("variants")
        names = [confirmation["template"]]
        if variants:
            names = [f"{confirmation['template']}_{v['suffix']}" for v in variants]
            for v in variants[:-1]:
                if ("when" in v) == ("present" in v):
                    found.append(f"{code}: variant {v['suffix']} needs exactly one of when / present")
                for field in list(v.get("when", {})) + ([v["present"]] if "present" in v else []):
                    if field not in fields:
                        found.append(f"{code}: variant {v['suffix']} reads unknown field {field}")
            if "when" in variants[-1] or "present" in variants[-1]:
                found.append(f"{code}: the last variant must be the default (no condition)")
        for loc in locale.ids():
            used: set[str] = set()
            for name in names:
                text = locale.lookup("readbacks", name, loc)
                if text is None:
                    found.append(f"{code}: read-back {name} missing in {loc}")
                    continue
                holders = _placeholders(text)
                used |= holders
                if not variants and holders != set(args):
                    found.append(f"{code}: read-back {name} in {loc} uses {sorted(holders)}, "
                                 f"spec gives {sorted(args)}")
                elif variants and holders - set(args):
                    found.append(f"{code}: read-back {name} in {loc} uses {sorted(holders - set(args))}, "
                                 f"which the spec does not give")
            if variants and set(args) - used:
                found.append(f"{code}: confirmation args {sorted(set(args) - used)} are used by "
                             f"no read-back in {loc}")
    for outcome, key in d["outcomes"].items():
        for loc in locale.ids():
            if locale.lookup("phrases", key, loc) is None:
                found.append(f"{code}: outcome {outcome} uses unknown phrase {key} ({loc})")
    return found


def problems() -> list[str]:
    found: list[str] = []
    for path in sorted(SPECS_DIR.glob("*.yaml")):
        data = _parse(path)
        if str(data.get("code")) != path.stem:
            found.append(f"{path.name}: code {data.get('code')!r} does not match the file name")
    for spec in load_all().values():
        found.extend(spec_problems(spec))
    from cms.domain import journeys

    for agent in journeys.agents():
        found.extend(journeys.problems(agent))
    if COVERAGE_COMPLETE:
        found.extend(f"{c}: no request spec" for c in coverage())
    return found
