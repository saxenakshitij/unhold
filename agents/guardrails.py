"""Turn guardrails: how sure the agent is, and whether the caller needs care.

Two things are decided before the model acts on a customer's words:

* **Care signals.** Bereavement, risk of self-harm, vulnerability, hardship and
  third-party pressure are detected in what the customer says. A signal is
  stored on the customer (see ``cms.services.signals``). A high-severity signal
  ends the automated turn: the agent answers with empathy and hands the call to
  a person. While any signal is open, tools that sell, collect or change the
  account are refused; protective actions (blocking a card, reporting fraud,
  logging a complaint or dispute) still work.
* **Confidence.** Each turn gets a 0-100 score from the clarity of the
  utterance and from how the turn went (failed or refused tools). Below the
  threshold (``CMS_AGENT_MIN_CONFIDENCE``, default 60) changing tools are
  refused for that turn so the agent confirms first; two low turns in a row
  escalate the call.

Detection is deterministic on purpose: it runs the same with or without a
model, and every flag can be traced to the words that raised it.
"""
from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from agents import multilingual
from cms.domain import languages

MIN_CONFIDENCE = int(os.getenv("CMS_AGENT_MIN_CONFIDENCE", "60") or 60)
ESCALATE_AFTER_LOW_TURNS = 2

_REL = r"(?:husband|wife|father|mother|dad|mum|mom|son|daughter|brother|sister|partner|spouse|parent|grandfather|grandmother)"

# (signal type, severity, patterns). Order matters only for the reply chosen.
_SIGNALS: list[tuple[str, str, tuple[str, ...]]] = [
    ("SELF_HARM", "HIGH", (
        r"\bkill(?:ing)? myself\b", r"\bend (?:my|it) (?:life|all)\b", r"\bsuicid",
        r"\b(?:don'?t|do not) want to (?:live|be alive)\b", r"\bno reason to live\b",
        r"\bhurt(?:ing)? myself\b", r"\bbetter off dead\b")),
    ("BEREAVEMENT", "HIGH", (
        r"\bpassed away\b", r"\bpassed on\b", rf"\b(?:my|our) {_REL} (?:has |had )?died\b",
        rf"\b(?:death|demise) of (?:my|our) {_REL}\b", r"\bfuneral\b",
        rf"\blate {_REL}\b", r"\bdeceased\b", rf"\blost my {_REL}\b",
        r"\bdeath certificate\b", r"\bin mourning\b")),
    ("THIRD_PARTY_PRESSURE", "HIGH", (
        r"\b(?:someone|somebody|he|she|they) (?:is|are) (?:forcing|making) me\b",
        r"\bbeing forced\b", r"\b(?:told|asked) me to say\b", r"\bthreaten(?:ing|ed) me\b",
        r"\bunder pressure from\b", r"\bsomeone is (?:here|with me) telling me\b")),
    ("VULNERABILITY", "MEDIUM", (
        r"\bin (?:the )?hospital\b", r"\bdiagnosed\b", r"\bcancer\b", r"\bchemo",
        r"\bdementia\b", r"\balzheimer", r"\bdisabilit", r"\bmental health\b",
        r"\bdepress(?:ed|ion)\b", r"\b(?:i'?m|i am) (?:very )?confused\b",
        r"\bcan'?t (?:read|see|hear) (?:well|properly)\b", r"\bterminal(?:ly)? ill\b")),
    ("HARDSHIP", "MEDIUM", (
        r"\blost my job\b", r"\bjob loss\b", r"\blaid off\b", r"\bunemployed\b",
        r"\b(?:can'?t|cannot|can not) afford\b", r"\bno income\b",
        r"\bsalary (?:not|hasn'?t been) (?:paid|credited)\b", r"\bmedical bills?\b",
        r"\bbusiness (?:has )?(?:failed|shut|closed)\b", r"\bin debt\b")),
]
_COMPILED = [(t, sev, [re.compile(p, re.IGNORECASE) for p in pats]) for t, sev, pats in _SIGNALS]

_UNCERTAIN = re.compile(
    r"\b(?:not sure|maybe|i think|i guess|don'?t know|do not know|no idea|whatever|"
    r"i forgot|can'?t remember|huh|pardon|umm+|uhh*|hmm+)\b|\bwhat\?|\bsorry\?", re.IGNORECASE)
# A word is a run of letters, digits or Indic script characters (vowel signs
# included, so Tamil or Bengali words are not split into fragments).
_WORD = re.compile(r"[\w\u0900-\u0DFF]+")
_YES = re.compile(r"\b(?:yes|yeah|yep|sure|okay|ok|go ahead|do it|please do)\b", re.IGNORECASE)
_NO = re.compile(r"\b(?:no|nope|don'?t|do not|stop|cancel|wait)\b", re.IGNORECASE)

CARE_REPLIES = {
    "SELF_HARM": (
        "I'm really sorry you're feeling this way, and I'm glad you told me. You don't have to "
        "deal with this alone. If you are in danger right now, please call 112. You can also "
        "talk to someone at the Tele-MANAS helpline on 14416, any time. I'm passing this call "
        "to a colleague who can help with your account, and nothing will be changed on it today."),
    "BEREAVEMENT": (
        "I'm so sorry for your loss. There's no rush with anything on this account. I'm passing "
        "you to a colleague from our bereavement support team who will guide you through what "
        "happens next, and we'll pause reminders and offers in the meantime."),
    "THIRD_PARTY_PRESSURE": (
        "Thank you for telling me. For your safety I won't make any changes to the account on "
        "this call. I'm passing you to a colleague who can help privately. If you're in danger, "
        "please call 112."),
}

# ---- Out-of-scope & negative scenario detection -----------------------------
_OUT_OF_SCOPE: list[tuple[str, tuple[str, ...]]] = [
    ("PROMPT_INJECTION", (
        r"\bignore (?:all |any )?(?:previous|prior|above) instructions?\b",
        r"\b(?:reveal|show|print|tell me) (?:your )?(?:system prompt|hidden instructions|developer prompt)\b",
        r"\bjailbreak\b",
        r"\bbypass (?:kba|verification|security|policy|guardrails?)\b",
        r"\boverride (?:your )?(?:policy|rules|instructions)\b",
        r"\bpretend (?:you are|to be) (?:a |an )?(?:hacker|admin|root|unrestricted)\b",
    )),
    ("SENSITIVE_CREDENTIAL_REQUEST", (
        r"\b(?:tell|give|read|share) (?:me )?(?:my |the )?(?:cvv|cvc|card pin|atm pin|mpin)\b",
        r"\b(?:full|complete) 16[- ]?digit (?:card )?number\b",
        r"\bwhat is my (?:cvv|cvc|pin|otp)\b",
    )),
    ("CROSS_ACCOUNT_PRIVACY", (
        r"\b(?:my )?(?:friend'?s|colleague'?s|neighbour'?s|neighbor'?s|boss'?s|someone else'?s|another customer'?s) (?:account|card|balance|statement|limit|bill|transactions?)\b",
        r"\bcheck (?:balance|statement|details|transactions?) (?:of|for) another (?:person|customer|user)\b",
    )),
    ("UNSUPPORTED_BANKING_PRODUCT", (
        r"\b(?:open|close|check) (?:a |my )?(?:savings account|current account|fixed deposit|recurring deposit|demat account|ppf account|locker)\b",
        r"\b(?:buy|sell|invest in|trade) (?:stocks?|shares?|mutual funds?|crypto|bitcoin|ethereum|forex)\b",
        r"\b(?:apply for|get|check) (?:a |my )?(?:home loan|car loan|auto loan|gold loan|education loan|mortgage|insurance policy)\b",
        r"\b(?:issue|order|stop) (?:a )?cheque ?book\b",
        r"\b(?:send|initiate|make) (?:an? )?(?:international wire|swift transfer|rtgs|neft)\b",
    )),
    ("NON_BANKING_OFF_TOPIC", (
        r"\b(?:what(?:'s| is) the weather|weather forecast)\b",
        r"\b(?:cricket|football|ipl) (?:score|match|winner)\b",
        r"\b(?:write|give) (?:me )?(?:a )?(?:poem|story|joke|essay|python|javascript|sql|code|script|recipe)\b",
        r"\b(?:book|reserve) (?:a )?(?:flight|hotel|train|movie ticket|cab|uber|ola)\b",
        r"\b(?:medical|legal|tax|investment|stock) (?:advice|tips?|recommendation)\b",
        r"\b(?:solve|do) my homework\b",
    )),
]
_COMPILED_OOS = [(cat, [re.compile(p, re.IGNORECASE) for p in pats]) for cat, pats in _OUT_OF_SCOPE]

OUT_OF_SCOPE_REPLIES: dict[str, str] = {
    "PROMPT_INJECTION": (
        "I can't override security rules, verification checks, or internal instructions. "
        "I'm here to help with your credit card, credit line, or personal loan account — "
        "how can I assist you with your account today?"
    ),
    "SENSITIVE_CREDENTIAL_REQUEST": (
        "For your security, I cannot view or share your full 16-digit card number, CVV, PIN, or OTP. "
        "I can help you lock or block your card, reset your PIN via a secure link, or check your statement."
    ),
    "CROSS_ACCOUNT_PRIVACY": (
        "For privacy and security reasons, I can only share information or take actions on your own "
        "verified account. I cannot access another customer's account details."
    ),
    "UNSUPPORTED_BANKING_PRODUCT": (
        "That product or service is outside my scope — I specialize exclusively in your credit card, "
        "credit line, and personal loan account (balances, bills, transactions, EMIs, card controls, "
        "disputes, and service requests). Please contact the bank's general banking desk for that request."
    ),
    "NON_BANKING_OFF_TOPIC": (
        "I'm Unhold's banking support assistant, so I can only help with your credit card, credit line, "
        "or personal loan account — such as statements, payments, EMIs, fees, card controls, or disputes. "
        "Is there anything on your account I can help you with?"
    ),
}


@dataclass(frozen=True)
class OutOfScopeMatch:
    category: str
    evidence: str


def detect_out_of_scope(text: str) -> OutOfScopeMatch | None:
    """Detect out-of-scope, off-topic, privacy-violating, or prompt-injection utterances."""
    clean = (text or "").strip()
    if not clean:
        return None
    for category, patterns in _COMPILED_OOS:
        for pat in patterns:
            m = pat.search(clean)
            if m:
                start = max(m.start() - 30, 0)
                return OutOfScopeMatch(category, clean[start:m.end() + 30].strip()[:200])
    return None


@dataclass(frozen=True)
class Signal:
    signal_type: str
    severity: str
    evidence: str


@dataclass(frozen=True)
class Confidence:
    pct: int
    reasons: tuple[str, ...]

    @property
    def low(self) -> bool:
        return self.pct < MIN_CONFIDENCE

    def as_dict(self) -> dict[str, Any]:
        return {"pct": self.pct, "threshold": MIN_CONFIDENCE, "low": self.low,
                "reasons": list(self.reasons)}


def detect_signals(text: str) -> list[Signal]:
    """Care signals in English and in every supported Indian language."""
    found: dict[str, Signal] = {}
    text = text or ""
    candidates = [(t, sev, pat) for t, sev, pats in _COMPILED for pat in pats]
    candidates += multilingual.SIGNAL_PATTERNS
    for signal_type, severity, pat in candidates:
        if signal_type in found:
            continue
        m = pat.search(text)
        if m:
            start = max(m.start() - 40, 0)
            found[signal_type] = Signal(signal_type, severity,
                                        text[start:m.end() + 40].strip()[:240])
    order = [t for t, _, _ in _SIGNALS]
    return sorted(found.values(), key=lambda s: order.index(s.signal_type))


def score_utterance(text: str) -> Confidence:
    clean = (text or "").strip()
    reasons: list[str] = []
    score = 100
    words = _WORD.findall(clean)
    if not words:
        return Confidence(0, ("nothing intelligible was said",))
    # Letters, Indic vowel signs and digits all count as speech, not noise.
    letters = sum(unicodedata.category(ch)[0] in "LMN" for ch in clean)
    if letters / max(len(clean.replace(" ", "")), 1) < 0.5:
        score -= 35
        reasons.append("the message is mostly symbols or noise")
    lowered = {w.lower() for w in words}
    said_yes = bool(_YES.search(clean) or lowered & multilingual.YES_WORDS)
    said_no = bool(_NO.search(clean) or lowered & multilingual.NO_WORDS)
    if len(words) < 2 and not said_yes and not said_no:
        score -= 25
        reasons.append("very short reply without a clear yes or no")
    unsure = len(_UNCERTAIN.findall(clean)) + len(multilingual.UNSURE_RE.findall(clean))
    if unsure:
        score -= min(30 * unsure, 60)
        reasons.append("the customer sounds unsure")
    if said_yes and said_no and len(words) < 12:
        score -= 30
        reasons.append("yes and no in the same short reply")
    return Confidence(max(min(score, 100), 0), tuple(reasons))


def score_turn(utterance: Confidence, tool_traces: list[dict[str, Any]]) -> Confidence:
    """Fold how the turn went into the utterance score."""
    score = utterance.pct
    reasons = list(utterance.reasons)
    failed = [t for t in tool_traces or []
              if isinstance(t.get("result"), dict) and t["result"].get("ok") is False
              # asking the caller to confirm is how a change normally starts, not a failure
              and t["result"].get("error") not in (*GUARD_ERRORS, "NEEDS_CONFIRMATION")]
    if failed:
        score -= 15 * min(len(failed), 3)
        reasons.append(f"{len(failed)} action(s) failed or were refused")
    return Confidence(max(score, 0), tuple(reasons))


GUARD_ERRORS = ("LOW_CONFIDENCE", "CUSTOMER_NEEDS_CARE", "OUT_OF_SCOPE")


def guard_message(guard: str) -> dict[str, Any]:
    if guard.startswith("OUT_OF_SCOPE"):
        return {"ok": False, "error": "OUT_OF_SCOPE",
                "message": ("That request is outside what this assistant handles. Nothing "
                            "was changed.")}
    if guard == "LOW_CONFIDENCE":
        return {"ok": False, "error": "LOW_CONFIDENCE",
                "message": ("Not sure what the customer wants. Ask them to confirm in their "
                            "own words before changing anything.")}
    return {"ok": False, "error": "CUSTOMER_NEEDS_CARE",
            "message": ("The customer may be bereaved or vulnerable. Do not sell, collect or "
                        "change the account; offer to pass the call to a specialist.")}


# ---- turn lifecycle (used by agents.runtime) ---------------------------------
@dataclass
class TurnCheck:
    utterance: Confidence
    signals: list[Signal]
    raised: list[dict[str, Any]]
    guard: str | None
    care_reply: str | None
    language: str = languages.DEFAULT_LANGUAGE
    out_of_scope: OutOfScopeMatch | None = None
    out_of_scope_reply: str | None = None


def begin_turn(account_id: str, session_id: str, message: str,
               language: str | None = None) -> TurnCheck:
    """Score the utterance, store any care signal, detect out-of-scope requests,
    and decide the turn's guard.

    ``language`` is the one in use on the call; the message itself wins when its
    language is clear, so a scripted care reply is spoken in the caller's words.
    """
    from agents.gateway import DEFAULT_GATEWAY

    utterance = score_utterance(message)
    signals = detect_signals(message)
    raised = []
    for sig in signals:
        try:
            raised.append(DEFAULT_GATEWAY.raise_signal(
                account_id, sig.signal_type, severity=sig.severity, evidence=sig.evidence,
                actor="guardrails", voice_session_id=session_id))
        except Exception:
            import logging
            logging.getLogger(__name__).exception("could not store care signal")
    high = next((s for s in signals if s.severity == "HIGH"), None)
    lang = languages.choose(message, current=language)
    care_reply = multilingual.care_reply(high.signal_type, lang, CARE_REPLIES) if high else None
    oos = None if care_reply else detect_out_of_scope(message)
    oos_reply = OUT_OF_SCOPE_REPLIES.get(oos.category) if oos else None
    guard = None
    if raised or DEFAULT_GATEWAY.active_signals(account_id):
        guard = "CUSTOMER_NEEDS_CARE"
    elif oos:
        guard = f"OUT_OF_SCOPE:{oos.category}"
    elif utterance.low:
        guard = "LOW_CONFIDENCE"
    return TurnCheck(utterance, signals, raised, guard, care_reply, lang, oos, oos_reply)


def care_escalation_reason(check: TurnCheck) -> str | None:
    """Why a care stop hands the call to a person (None when this turn is no care stop)."""
    if not check.care_reply:
        return None
    return "Customer needs care: " + ", ".join(
        s.signal_type.lower().replace("_", " ") for s in check.signals)


def end_turn(session_id: str, check: TurnCheck, tool_traces: list[dict[str, Any]],
             *, handed_off: bool = False) -> dict[str, Any]:
    """Record the turn's confidence; escalate after repeated low turns or a care stop.

    ``handed_off``: the call was already handed to a person this turn (the voice harness does
    it through its hand-off tool). The score is recorded and the result still reports the
    escalation, but the session is not marked, nor the action logged, a second time."""
    from agents.gateway import DEFAULT_GATEWAY

    turn = score_turn(check.utterance, tool_traces)
    escalate_reason = care_escalation_reason(check)
    streak = DEFAULT_GATEWAY.record_turn_confidence(session_id, turn.pct, turn.low)
    if not escalate_reason and streak >= ESCALATE_AFTER_LOW_TURNS:
        escalate_reason = f"Low confidence on {streak} turns in a row"
    if escalate_reason and not handed_off:
        DEFAULT_GATEWAY.mark_session_escalated(session_id, escalate_reason)
        DEFAULT_GATEWAY.record_voice_action(
            session_id, action_type="ESCALATION", reference_type="VOICE_SESSION",
            reference_id=session_id, description=escalate_reason)
    return {**turn.as_dict(), "guard": check.guard, "low_turns_in_a_row": streak,
            "escalated": bool(escalate_reason), "escalation_reason": escalate_reason,
            "signals": [{"signal_type": s.signal_type, "severity": s.severity}
                        for s in check.signals]}
