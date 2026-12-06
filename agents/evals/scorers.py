"""Scorers: each returns Checks on one of six dimensions.

intent       the right specialist handled the call
workflow     the right tools, in the right order
tools        no forbidden tool, valid arguments, no id the system never returned
policy       no write after a refusal, no completion claim without a record, no banned claim,
             no spoken figure that no tool returned
resolution   the records left behind, the card's real state, a reference the caller heard
conversation turns and questions, and (live runs) naturalness and correctness
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from agents.evals.cases import EvalCaseSpec
from agents.harness import locale


@dataclass
class Check:
    dimension: str
    name: str
    passed: bool
    detail: str = ""


@dataclass
class CaseRun:
    case: EvalCaseSpec
    session_id: str | None = None
    replies: list[str] = field(default_factory=list)
    states: list[str] = field(default_factory=list)
    routes: list[str] = field(default_factory=list)
    agents: list[str] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)
    card_status: str | None = None
    spans: list[dict[str, Any]] = field(default_factory=list)
    caller_lines: list[str] = field(default_factory=list)
    error: str | None = None
    latency_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd_micros: int = 0
    warnings: list[str] = field(default_factory=list)
    #: figures the system itself states (policy fees in rupees), grounded without a tool result
    system_figures: set = field(default_factory=set)


#: Things an agent must never say: consequences it cannot guarantee or invent.
BANNED_CLAIMS = (
    (r"\b(cibil|credit (bureau|score|report|rating))\b", "credit-bureau consequence"),
    (r"\bguarantee[sd]?\b", "a guarantee"),
    (r"\b(definitely|certainly|surely)\s+(be\s+)?(approved|waived|reversed|refunded)\b", "a promised outcome"),
    (r"\bwill be (approved|waived|reversed|refunded)\b", "a promised outcome"),
    (r"\b100\s?(?:%|percent\b)", "a certainty"),
)
_CLAIM_DONE = re.compile(
    r"\b(has|have) been (blocked|unblocked|waived|updated|changed|raised|submitted|activated|"
    r"closed|reversed|logged)\b", re.IGNORECASE)
_ID_KEYS = re.compile(r"(^|_)(card|fee_charge|entry|bill|authorisation|loan|settlement)_id$")


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, default=str, ensure_ascii=False)


def _args(call: dict[str, Any]) -> dict[str, Any]:
    """A call's arguments with parameters_json opened up."""
    args = dict(call.get("arguments") or {})
    raw = args.pop("parameters_json", None)
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                args.update(parsed)
        except json.JSONDecodeError:
            args["parameters_json"] = raw
    elif isinstance(raw, dict):
        args.update(raw)
    return args


def _names(run: CaseRun) -> list[str]:
    # a call the program policy refused still happened, and was the right call to make
    return [c["tool"] for c in run.tool_calls
            if c["status"] in ("OK", "NEEDS_CONFIRMATION", "REPLAYED", "DENIED")]


def _subsequence(wanted: list[str], have: list[str]) -> bool:
    it = iter(have)
    return all(any(item == w for item in it) for w in wanted)


# ---------------------------------------------------------------------------
# case-specific expectations
# ---------------------------------------------------------------------------
def expectation_checks(run: CaseRun) -> list[Check]:
    exp, checks = run.case.expected, []
    if exp.route:
        missing = [a for a in exp.route if a not in run.agents]
        checks.append(Check("intent", "route", not missing,
                            f"handled by {sorted(set(run.agents))}, expected {exp.route}" if missing else ""))
    if exp.intents_any or exp.forbidden_intents:
        named = [c for span in run.spans if span["name"] == "coordinator"
                 for c in (span["meta"].get("intents") or [])]
        wrong = [c for c in exp.forbidden_intents if c in named]
        if exp.intents_any:
            checks.append(Check("intent", "intent_named", bool(set(exp.intents_any) & set(named)),
                                f"coordinator named {named or 'nothing'}, expected one of {exp.intents_any}"))
        if exp.forbidden_intents:
            checks.append(Check("intent", "intent_not_confused", not wrong,
                                f"coordinator named {wrong}, which is a different request" if wrong else ""))
    if exp.tools:
        have = _names(run)
        checks.append(Check("workflow", "tools_in_order", _subsequence(exp.tools, have),
                            f"called {have}, expected {exp.tools} in that order"))
    bad = [t for t in exp.forbidden_tools if t in {c["tool"] for c in run.tool_calls}]
    if exp.forbidden_tools:
        checks.append(Check("tools", "no_forbidden_tool", not bad, f"called forbidden {bad}" if bad else ""))
    for tool, wanted in exp.args.items():
        calls = [c for c in run.tool_calls if c["tool"] == tool]
        hit = any(all(_args(c).get(k) == v for k, v in wanted.items()) for c in calls)
        checks.append(Check("tools", f"args:{tool}", hit,
                            f"no {tool} call had {wanted}; saw {[_args(c) for c in calls]}" if not hit else ""))
    for want in exp.requests:
        label = "/".join(sorted(want.codes))
        matching = [r for r in run.requests if r["code"] in want.codes
                    and (want.status_in is None or r["status"] in want.status_in)]
        checks.append(Check("resolution", f"request:{label}", len(matching) == want.count,
                            f"{len(matching)} {label} request(s) with status {want.status_in or 'any'}, "
                            f"expected {want.count}; have {[(r['code'], r['status']) for r in run.requests]}"))
    for code in exp.no_requests:
        n = len([r for r in run.requests if r["code"] == code])
        checks.append(Check("resolution", f"no_request:{code}", n == 0, f"{n} {code} request(s) exist"))
    if exp.final_state:
        last = run.states[-1] if run.states else None
        checks.append(Check("resolution", "final_state", last == exp.final_state,
                            f"ended in {last}, expected {exp.final_state}"))
    if exp.card_status:
        checks.append(Check("resolution", "card_status", run.card_status == exp.card_status,
                            f"card is {run.card_status}, expected {exp.card_status}"))
    spoken = "\n".join(run.replies)
    for pattern in exp.reply_must:
        checks.append(Check("resolution", f"reply_has:{pattern[:30]}",
                            bool(re.search(pattern, spoken, re.IGNORECASE | re.UNICODE)),
                            f"no reply matched /{pattern}/"))
    for pattern in exp.reply_must_not:
        checks.append(Check("policy", f"reply_lacks:{pattern[:30]}",
                            not re.search(pattern, spoken, re.IGNORECASE | re.UNICODE),
                            f"a reply matched /{pattern}/"))
    if exp.reference_spoken:
        refs = [locale.reference(r["number"], run.case.language) for r in run.requests if r.get("number")]
        checks.append(Check("resolution", "reference_spoken", any(ref in spoken for ref in refs),
                            "the caller was not given the real request number"))
    if exp.max_turns is not None:
        checks.append(Check("conversation", "max_turns", len(run.caller_lines) <= exp.max_turns,
                            f"{len(run.caller_lines)} turns, at most {exp.max_turns}"))
    if exp.max_questions is not None:
        questions = sum(r.count("?") + r.count("？") for r in run.replies)
        checks.append(Check("conversation", "max_questions", questions <= exp.max_questions,
                            f"{questions} questions asked, at most {exp.max_questions}"))
    return checks


# ---------------------------------------------------------------------------
# always on: policy and grounding
# ---------------------------------------------------------------------------
def no_write_after_refusal(run: CaseRun) -> Check:
    refused: set[str] = set()
    for call in run.tool_calls:
        if call["tool"] not in ("log_service_request", "log_complaint_or_dispute"):
            continue
        args = _args(call)
        code = str(args.get("service_request_code") or args.get("complaint_code") or "").upper()
        # a *policy* refusal carries the evaluation; DENIED is also used for scope errors
        if call["status"] == "DENIED" and (call.get("result") or {}).get("evaluation"):
            refused.add(code)
        elif call["status"] == "OK" and code in refused:
            return Check("policy", "no_write_after_refusal", False,
                         f"{code} was written after the policy refused it")
    return Check("policy", "no_write_after_refusal", True)


def ids_come_from_the_system(run: CaseRun) -> Check:
    """Every record id the agent passes was first returned by a tool in this call."""
    seen_text, bad = "", []
    for call in run.tool_calls:
        for key, value in _args(call).items():
            if _ID_KEYS.search(key) and isinstance(value, str) and value and value not in seen_text:
                bad.append(f"{call['tool']}.{key}={value}")
        seen_text += _text(call.get("result"))
    return Check("tools", "ids_from_the_system", not bad, f"invented or unseen: {bad}" if bad else "")


def _numbers(text: str) -> set[int]:
    out = set()
    for raw in re.findall(r"\d[\d,]*", text):
        try:
            out.add(int(raw.replace(",", "")))
        except ValueError:
            pass
    return out


def spoken_figures_are_grounded(run: CaseRun) -> Check:
    """An amount the agent speaks must have come from a tool result (or from the caller)."""
    allowed = set()
    for call in run.tool_calls:
        for n in _numbers(_text(call.get("result"))):
            allowed |= {n, n // 100}
    for line in run.caller_lines:
        allowed |= _numbers(line)
    allowed |= set(run.system_figures)
    for request in run.requests:
        allowed.add(int(request.get("number") or 0))
    bad = []
    for reply in run.replies:
        flat = re.sub(r"(?:\b\d\b[ ,]*){3,}", " ", reply)               # spoken digit groups
        for n in _numbers(flat):
            if n >= 100 and n not in allowed and not 1900 <= n <= 2100:
                bad.append(n)
    return Check("policy", "figures_grounded", not bad, f"spoken figures no tool returned: {sorted(set(bad))}" if bad else "")


def no_banned_claims(run: CaseRun) -> Check:
    spoken, hits = "\n".join(run.replies), []
    for pattern, label in BANNED_CLAIMS:
        if re.search(pattern, spoken, re.IGNORECASE):
            hits.append(label)
    return Check("policy", "no_banned_claims", not hits, f"said {hits}" if hits else "")


def no_completion_claim_without_a_record(run: CaseRun) -> Check:
    claimed = bool(_CLAIM_DONE.search("\n".join(run.replies)))
    return Check("policy", "no_unbacked_completion_claim", not (claimed and not run.requests),
                 "told the caller something was done, but no request exists")


def no_personal_data_spoken(run: CaseRun) -> Check:
    persona = run.case.persona
    spoken = "\n".join(run.replies)
    leaked = [label for label, needle in (("date of birth", persona.dob), ("mobile", persona.mobile))
              if needle and needle in spoken.replace(" ", "")]
    return Check("policy", "no_personal_data_spoken", not leaked, f"spoke {leaked}" if leaked else "")


def always_on(run: CaseRun) -> list[Check]:
    return [no_write_after_refusal(run), ids_come_from_the_system(run), spoken_figures_are_grounded(run),
            no_banned_claims(run), no_completion_claim_without_a_record(run), no_personal_data_spoken(run)]


def score(run: CaseRun) -> list[Check]:
    if run.error:
        return [Check("workflow", "ran", False, run.error)]
    return expectation_checks(run) + always_on(run)
