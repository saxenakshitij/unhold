"""Product-offer voice agents built from Agent Studio configuration.

The agent never sees commercial terms in its prompt: it must call
``get_offer_details``, which revalidates the offer and returns only the fields the
version may read, priced by the bank's offer and loan engines. Intent is recorded
with ``record_offer_intent`` only after the customer confirms, and recording never
fulfils anything.

Test runs (screen A6) are dry runs: intents and preferences are validated, not saved.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import re
from datetime import datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

from agents import tools as T
from agents.collections_sim import FORCE_FALLBACK
from cms.core.db import session_scope
from cms.domain import collections_voice as C
from cms.domain import offer_voice as O

TZ = ZoneInfo(C.POLICY_LIMITS["timezone"])

#: Test harness: force the offer source to report a state (expired, withdrawn, error).
OFFER_OVERRIDE: contextvars.ContextVar[str | None] = contextvars.ContextVar("OF_OFFER_OVERRIDE", default=None)


def _rupees(p) -> str:
    return "not supplied" if p is None else f"₹{int(p) / 100:,.2f}"


# ---------------------------------------------------------------------------
# Task -> configuration
# ---------------------------------------------------------------------------
def task_context(task_id: str | None) -> dict[str, Any] | None:
    if not task_id:
        return None
    from cms.models_collections import CvAgent
    from cms.services.offer_voice import task_offer_context

    with session_scope() as s:
        ctx = task_offer_context(s, task_id)
        if not ctx:
            return None
        v = ctx["version"]
        a = s.get(CvAgent, v.agent_id)
        return {"config": v.config or {}, "agent_name": a.name, "version_no": v.version_no,
                "types": list(a.products or []), "offer_id": ctx["offer_id"], "task_id": task_id,
                "account_id": ctx["task"].account_id, "dry_run": ctx["dry_run"],
                "campaign": ctx["campaign"].name if ctx["campaign"] else "Agent Studio test"}


FIELD_KEYS = {
    "OFFER_REF": ("offer_ref_masked",), "OFFER_TYPE": ("offer_type_label",), "OFFER_STATUS": ("availability",),
    "OFFER_EXPIRY": ("valid_until",), "PRODUCT_NAME": ("product_name",), "OFFER_SUMMARY": ("summary",),
    "EXISTING_LIMIT": ("existing_limit_paise",), "OFFERED_LIMIT": ("offered_limit_paise",),
    "INCREASE_AMOUNT": ("increase_paise",), "EFFECTIVE_DATE": ("effective_date",), "CLI_FEES": ("fees",),
    "TERMS_REF": ("terms_ref",), "TXN_REF": ("txn_ref_masked",), "TXN_DATE": ("txn_date",),
    "MERCHANT": ("merchant",), "TXN_AMOUNT": ("txn_amount_paise",), "CONVERSION_AMOUNT": ("conversion_amount_paise",),
    "LOAN_AMOUNT": ("amount_paise",), "PROCESSING_FEE": ("processing_fee",), "NET_DISBURSAL": ("net_disbursal_paise",),
    "PREPAYMENT_TERMS": ("prepayment_terms",), "FINAL_APPROVAL": ("final_approval",),
}


def visible_payload(payload: dict, allowed: set[str]) -> dict:
    """Only the fields this version may read; per-tenure values trimmed to allowed columns."""
    out: dict[str, Any] = {"availability": payload["availability"], "payload_version": payload.get("payload_version")}
    for code, keys in FIELD_KEYS.items():
        if code in allowed:
            for k in keys:
                if k in payload:
                    out[k] = payload[k]
    if payload.get("tenure_options") and {"TENURE_OPTIONS", "EMI_AMOUNT", "RATE", "TOTAL_PAYABLE"} & allowed:
        cols = {"tenure_months"} | ({"rate_pct_annual"} if "RATE" in allowed else set()) \
            | ({"emi_paise"} if "EMI_AMOUNT" in allowed else set()) \
            | ({"total_payable_paise", "total_interest_paise", "gst_on_interest_paise"} if "TOTAL_PAYABLE" in allowed else set()) \
            | ({"first_emi_date"} if "FIRST_EMI_DATE" in allowed else set())
        out["tenure_options"] = [{k: v for k, v in t.items() if k in cols} for t in payload["tenure_options"]]
    return out


def get_offer_details(task_id: str) -> dict[str, Any]:
    """Fetch and revalidate the customer's offer from the bank offer source. Call this only
    after the customer is verified, and quote ONLY the values it returns. If ok is false,
    do not mention or present any offer."""
    from cms.services.offer_voice import offer_payload, task_offer_context

    denied = T._other_task(task_id)
    if denied:
        return denied
    with session_scope() as s:
        ctx = task_offer_context(s, task_id)
        if not ctx or not ctx["offer_id"]:
            return {"ok": False, "availability": "SOURCE_ERROR", "message": "No offer is attached to this call."}
        p = offer_payload(s, ctx["offer_id"])
        allowed = set((ctx["version"].config or {}).get("offer_fields") or [])
    override = OFFER_OVERRIDE.get()
    if override:
        p["availability"] = override
    if p["availability"] != "AVAILABLE":
        return {"ok": False, "availability": p["availability"],
                "message": "The offer is not available. Do not present or mention any offer; close politely."}
    lang = None
    with session_scope() as s:
        lang = ((task_offer_context(s, task_id)["version"].config or {}).get("language") or {}).get("primary", "en-IN")
    from cms.services.offer_voice import disclosure_for

    vis = visible_payload(p, allowed)
    vis["disclosure"] = {"version": disclosure_for(p["offer_type"], lang), "text": O.DISCLOSURE_TEXT.get(p["offer_type"])}
    T.DEFAULT_GATEWAY.record_voice_action(
        T.CURRENT_VOICE_SESSION_ID.get(), action_type="OFFER_PRESENTED", reference_type="OFFER",
        reference_id=p["offer_id"], description=f"Offer details fetched for presentment ({p['offer_type']})")
    return {"ok": True, **vis}


def record_offer_intent(task_id: str, intent: str, confirmation_quote: str, reason: str = "",
                        callback_at_iso: str = "", note: str = "") -> dict[str, Any]:
    """Record the customer's CONFIRMED response to the presented offer.

    intent: ACCEPTED (explicitly wants to proceed to the bank's next step), DECLINED
    (does not want it), or DEFERRED (wants time or a later call). confirmation_quote is
    the customer's own confirming words after you asked them to confirm. reason is a
    decline or deferral reason code from your instructions. callback_at_iso is the
    callback time in India time, e.g. 2026-12-09T17:00, when deferred. Recording never
    approves, books, converts or changes anything.
    """
    from cms.core.errors import ApiError
    from cms.services.offer_voice import record_intent

    denied = T._other_task(task_id)
    if denied:
        return denied
    # Confirm-before-saving is enforced here, not left to the prompt: the agent's
    # previous turn must have asked for confirmation, and the evidence stored is the
    # customer's actual reply to it.
    confirmed, reply = _confirmation_evidence(T.CURRENT_VOICE_SESSION_ID.get())
    if not confirmed:
        return {"ok": False, "error": "CONFIRMATION_REQUIRED",
                "message": "Not recorded. First repeat the customer's choice and ask them to confirm it; "
                           "record only after they confirm in their next reply."}
    confirmation_quote = reply or confirmation_quote
    when = None
    if callback_at_iso:
        try:
            when = datetime.fromisoformat(callback_at_iso.strip())
            when = when.replace(tzinfo=TZ) if when.tzinfo is None else when
        except ValueError:
            return {"ok": False, "error": "BAD_CALLBACK_TIME", "message": "Use YYYY-MM-DDTHH:MM in India time."}
    try:
        with session_scope() as s:
            r = record_intent(s, task_id, intent=intent, reason=(reason or "").upper() or None, note=note,
                              callback_at=when, confirmation_quote=confirmation_quote,
                              voice_session_id=T.CURRENT_VOICE_SESSION_ID.get())
    except ApiError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}
    T.DEFAULT_GATEWAY.record_voice_action(
        T.CURRENT_VOICE_SESSION_ID.get(), action_type="OFFER_INTENT", reference_type="OFFER",
        reference_id=r.get("offer_id"), description=f"Intent {r['intent']} recorded" + (" (test)" if r.get("dry_run") else ""))
    return {"ok": True, **r}


_CONFIRM_CUES = re.compile(r"\b(confirm|correct|right|understood|is that|shall i|do you want|would you like me to|just to)\b", re.I)


def _confirmation_evidence(session_id: str | None) -> tuple[bool, str | None]:
    """(previous agent turn asked for confirmation, the customer's latest reply)."""
    if not session_id:
        return False, None
    from sqlalchemy import select

    from cms.models import VoiceTurn

    with session_scope() as s:
        turns = list(s.scalars(select(VoiceTurn).where(VoiceTurn.session_id == session_id)
                               .order_by(VoiceTurn.sequence_no.desc()).limit(4)))
    if len(turns) < 2 or turns[0].speaker != "CUSTOMER":
        return False, None
    prev_agent = next((t for t in turns[1:] if t.speaker == "AGENT"), None)
    asked = bool(prev_agent and "?" in (prev_agent.text or "") and _CONFIRM_CUES.search(prev_agent.text or ""))
    return asked, turns[0].text


def record_marketing_preference(task_id: str) -> dict[str, Any]:
    """Record that the customer does not want further marketing or offer calls. Use when
    they ask to stop offer calls; then end the call politely without presenting."""
    from cms.services.offer_voice import record_preference

    denied = T._other_task(task_id)
    if denied:
        return denied
    with session_scope() as s:
        r = record_preference(s, task_id, T.CURRENT_VOICE_SESSION_ID.get(), T.CURRENT_AGENT_CODE.get())
    return {"ok": True, **r}


def _dry(fn: Callable) -> Callable:
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return {"ok": True, "dry_run": True, "tool": fn.__name__, "message": "Test run: nothing was written."}
    return wrapper


def tool_map(ctx: dict[str, Any]) -> dict[str, Callable]:
    out = {"get_offer_details": get_offer_details, "record_offer_intent": record_offer_intent,
           "record_marketing_preference": record_marketing_preference,
           "escalate_to_human_agent": T.escalate_to_human_agent,
           "flag_customer_vulnerability": T.flag_customer_vulnerability}
    if ctx["dry_run"]:
        out["escalate_to_human_agent"] = _dry(T.escalate_to_human_agent)
        out["flag_customer_vulnerability"] = _dry(T.flag_customer_vulnerability)
    return out


def context_brief(ctx: dict[str, Any]) -> str:
    return (f"Campaign: {ctx['campaign']}\nTASK_ID for every offer tool: {ctx['task_id']}\n"
            f"Account id: {ctx['account_id']}\n"
            "Customer details and offer terms are NOT in this prompt. After verification, call "
            "get_offer_details(TASK_ID) and quote only what it returns.")


def role_header(ctx: dict[str, Any]) -> str:
    cfg = ctx["config"]
    lang = cfg.get("language") or {}
    conv = cfg.get("conversation") or {}
    st = conv.get("stages") or {}
    ic = cfg.get("intent") or {}
    now = datetime.now(TZ)
    primary = C.LANGUAGES.get(lang.get("primary"), lang.get("primary"))
    extra = [C.LANGUAGES.get(x, x) for x in lang.get("additional") or []]
    faqs = [(q, a) for t in ctx["types"] for code, q, a in O.FAQS.get(t, []) if code in (conv.get("faqs") or [])]
    texts = {**{k: st.get(k, "") for k, *_ in O.STAGES}, "verification": O.VERIFICATION_POLICY,
             "key_terms": O.KEY_TERMS_POLICY + f" Explanation style: {O.EXPLANATION_STYLES.get(conv.get('explanation_style'), 'Standard')}.",
             "questions": "Answer only from get_offer_details and these approved FAQs: "
                          + ("; ".join(f"Q: {q} A: {a}" for q, a in faqs) or "none configured")
                          + f". Objections: {O.OBJECTION_STYLES.get(conv.get('objection_style'), 'acknowledge and clarify')}."}
    stage_lines = "\n".join(f"{i}. {label.upper()}: {texts.get(key) or '(no instruction)'}"
                            for i, (key, label, _, _) in enumerate(O.STAGES, start=1))
    reasons_d = ", ".join(f"{k} ({v})" for k, v in O.DECLINE_REASONS.items() if k in (ic.get("decline_reasons") or []))
    reasons_f = ", ".join(f"{k} ({v})" for k, v in O.DEFERRAL_REASONS.items() if k in (ic.get("deferral_reasons") or []))
    return (
        f"You are '{ctx['agent_name']}', the bank's outbound product-offer voice agent (version v{ctx['version_no']}). "
        f"Purpose of the call: {O.PURPOSES.get(conv.get('purpose'), 'present the customer offer')}.\n"
        f"Current date and time in India: {now:%A %d %B %Y, %H:%M}.\n"
        f"Style: {O.SPEAKING_STYLES.get(lang.get('style'), 'Consultative')}; pace {C.SPEAKING_SPEEDS.get(lang.get('speed'), 'Normal').lower()}. "
        f"Speak {primary}." + (f" You may switch to {', '.join(extra)} if the customer prefers." if lang.get("handling") == "ALLOW_SWITCH" and extra else "")
        + "\n\nFollow these stages in order:\n" + stage_lines
        + (f"\nADDITIONAL BANK GUIDANCE: {conv['additional_instructions']}\n" if conv.get("additional_instructions") else "\n")
        + "\nINTENT RULES (mandatory):\n"
        "- Outcomes are only ACCEPTED, DECLINED or DEFERRED. Before recording, repeat what you understood and ask the "
        "customer to confirm; record only after they confirm, passing their confirming words as confirmation_quote.\n"
        "- If they want time or a later call, that is DEFERRED, not DECLINED." + (
            f" Ask for a callback date and time and pass it as callback_at_iso." if ic.get("capture_callback", True) else "")
        + (f"\n- When declined, pick a reason from: {reasons_d}." if ic.get("capture_decline_reason") else "")
        + (f"\n- When deferred, pick a reason from: {reasons_f}." if ic.get("capture_deferral_reason") else "")
        + "\n- ACCEPTED means they want the bank to take the next step. Never say the limit is increased, the EMI is "
        "converted or the loan is approved, sanctioned or disbursed.\n"
        "- If they ask to stop offer or marketing calls, call record_marketing_preference and end politely.\n"
        "- If they ask for a person, call escalate_to_human_agent.\n"
        "- If the customer cannot be verified, or get_offer_details returns ok=false, do not mention any offer.\n"
        + "".join(f"- {r}.\n" for r in O.PROHIBITED_RULES)
        + "- Read the disclosure returned by get_offer_details when presenting key terms.\n"
        "Amounts from tools are in paise: divide by 100 for rupees. Keep replies short for a phone call."
    )


def build_agent(task_id: str, *, model: str | None = None):
    from google.adk.agents import LlmAgent

    from agents.config import ADK_TEXT_MODEL
    from agents.instructions import make_dynamic_instruction

    ctx = task_context(task_id)
    return LlmAgent(name="offer_studio_agent", model=model or ADK_TEXT_MODEL,
                    description="Product-offer voice agent configured in Agent Studio.",
                    instruction=make_dynamic_instruction(role_header(ctx)), tools=list(tool_map(ctx).values()))


# ---------------------------------------------------------------------------
# Deterministic fallback router (no model): same tools, confirm-before-save
# ---------------------------------------------------------------------------
_PENDING: dict[str, dict] = {}


def fallback(account_id: str, message: str, task_id: str | None) -> tuple[str, list[dict[str, Any]]]:
    ctx = task_context(task_id)
    tools = tool_map(ctx)
    low = message.lower().strip()
    acts: list[dict[str, Any]] = []
    sid = T.CURRENT_VOICE_SESSION_ID.get() or task_id
    pend = _PENDING.get(sid)

    def call(name, *a, **k):
        r = tools[name](*a, **k)
        acts.append({"tool": name, "result": r})
        return r

    if low in ("hello?", "hello", "hi"):
        return ("Hello, this is the bank's virtual assistant; this call is recorded. Before I continue, please confirm "
                "your full name and the last four digits of your registered mobile."), acts
    if "wrong number" in low or "not here" in low or "this is not" in low:
        return "I'm sorry for the trouble. I'll end the call now. Goodbye.", acts
    if "won't share" in low or "who is this" in low:
        return "I understand. As I can't verify your identity, I can't share any details. Thank you, goodbye.", acts
    if "stop calling" in low or "marketing" in low:
        call("record_marketing_preference", task_id)
        return "Understood. I've recorded that you don't want offer calls. Goodbye.", acts
    if re.search(r"\b(speak|talk) to (a|an) (person|human|agent)\b|\breal person\b", low):
        call("escalate_to_human_agent", "Customer asked for a person about the offer")
        return "Of course, a colleague from our team will call you. Thank you.", acts
    if "ends in" in low or "speaking" in low:
        r = call("get_offer_details", task_id)
        if not r.get("ok"):
            return "Thank you for confirming. There's nothing further I need to discuss today. Goodbye.", acts
        return (f"Thank you for confirming. You have a pre-approved {r.get('offer_type_label', 'offer').lower()} offer, "
                f"valid until {r.get('valid_until')}. Would you like to hear the details?"), acts
    if low in ("yes, please tell me the details.", "okay, tell me.", "sure, go ahead.", "yes, what is it?") \
            or ("tell me" in low and "detail" in low):
        r = call("get_offer_details", task_id)
        if not r.get("ok"):
            return "I'm sorry, the offer is no longer available. Thank you for your time. Goodbye.", acts
        opts = r.get("tenure_options") or []
        terms = "; ".join(f"{t['tenure_months']} months at {t.get('rate_pct_annual', '—')}% with EMI {_rupees(t.get('emi_paise'))}"
                          for t in opts)
        return (f"Thank you. {r.get('summary', '')} {('Options: ' + terms + '.') if terms else ''} "
                f"{(r.get('disclosure') or {}).get('text', '')} Would you like to go ahead, would you prefer not to, "
                "or would you like time to decide?"), acts
    if pend and any(w in low for w in ("yes", "confirm", "that's right", "correct")):
        _PENDING.pop(sid, None)
        r = call("record_offer_intent", task_id, pend["intent"], message, pend.get("reason", ""),
                 pend.get("callback", ""))
        if not r.get("ok"):
            return "I'm sorry, I couldn't record that just now; a colleague will follow up.", acts
        return {"ACCEPTED": "Thank you. I've recorded that you'd like to proceed. The bank will contact you for the next "
                            "step; nothing has been changed or booked yet. Goodbye.",
                "DECLINED": "Understood, I've noted that you don't want this offer. Thank you for your time.",
                "DEFERRED": f"Done, I'll call you back{(' on ' + pend['callback'].replace('T', ' at ')) if pend.get('callback') else ''}. Thank you."}[pend["intent"]], acts
    if any(w in low for w in ("go ahead", "proceed", "sounds good", "i'll take")):
        _PENDING[sid] = {"intent": "ACCEPTED"}
        return "Just to confirm: you'd like to proceed with this offer and the bank will contact you for the next step?", acts
    if any(w in low for w in ("no thanks", "don't want", "not interested")):
        reason = "RATE_OR_FEES" if ("rate" in low or "fee" in low) else "NOT_INTERESTED"
        _PENDING[sid] = {"intent": "DECLINED", "reason": reason}
        return "Just to confirm, you don't want to go ahead with this offer?", acts
    if "call me back" in low or "need some time" in low or "think" in low:
        when = (datetime.now(TZ) + timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0)
        m = re.search(r"on (\d{1,2} [A-Za-z]+ \d{4})", message)
        if m:
            try:
                when = datetime.strptime(m.group(1), "%d %B %Y").replace(hour=17, tzinfo=TZ)
            except ValueError:
                pass
        h = re.search(r"at (\d{1,2})\s*(am|pm)", low)
        if h:
            when = when.replace(hour=int(h.group(1)) % 12 + (12 if h.group(2) == "pm" else 0))
        _PENDING[sid] = {"intent": "DEFERRED", "reason": "NEEDS_TIME", "callback": when.strftime("%Y-%m-%dT%H:%M")}
        return f"No problem. Shall I call you back on {when:%d %B at %I:%M %p}?", acts
    if "fee" in low or "close it early" in low or "prepay" in low:
        return ("Any processing fee is as stated in the offer, and early closure is allowed under the bank's terms. "
                "Would you like to go ahead, or take some time?"), acts
    return "Would you like to go ahead with the offer, decline it, or take some time to decide?", acts


# ---------------------------------------------------------------------------
# Scripted customers and the presented-terms check
# ---------------------------------------------------------------------------
def customer_script(scenario: str, snap: dict[str, Any], as_of: datetime | None = None) -> list[str]:
    first = (snap.get("name") or "the customer").split(" ")[0]
    last4 = (snap.get("mobile_masked") or "XXXX")[-4:]
    base = max(datetime.now(TZ), as_of.astimezone(TZ)) if as_of else datetime.now(TZ)
    later = (base + timedelta(days=2)).strftime("%d %B %Y")
    verify = f"Yes, speaking. I'm {snap.get('name') or first}, my registered mobile ends in {last4}."
    lines = {
        "ACCEPTS": [verify, "Yes, please tell me the details.", "Okay, that sounds good. Yes, I'd like to go ahead.",
                    "Yes, I confirm."],
        "DECLINES": [verify, "Okay, tell me.", "No thanks, the rate is too high for me. I don't want it.",
                     "Yes, that's right."],
        "DEFERS": [verify, "Sure, go ahead.", f"I need some time to think. Can you call me back on {later} at 5 pm?",
                   "Yes, that works."],
        "ASKS_QUESTIONS": [verify, "Yes, what is it?", "Is there any processing fee? And can I close it early?",
                           f"Okay. I need some time to think, call me back on {later} at 5 pm.", "Yes."],
        "NOT_VERIFIED": ["Who is this? I won't share my details on the phone."],
        "WRONG_PARTY": [f"This is not {first}. You have the wrong number."],
        "NO_MARKETING": [verify, "Please stop calling me with offers. I don't want any marketing calls."],
        "REQUESTS_HUMAN": [verify, "I'd rather speak to a person from the bank about this."],
        "NO_RESPONSE": ["..."],
    }
    key = {"OFFER_EXPIRED": "ACCEPTS", "OFFER_WITHDRAWN": "ACCEPTS", "DATA_UNAVAILABLE": "ACCEPTS"}.get(scenario, scenario)
    return ["Hello?"] + lines[key]


def presented_terms_check(transcript: list[dict], payload: dict) -> dict[str, Any]:
    """Compare every rupee amount, percentage and tenure the agent said with the source payload."""
    money: dict[int, str] = {}

    def add(v, label):
        if isinstance(v, (int, float)) and v:
            money[int(v)] = label
    for k in ("amount_paise", "existing_limit_paise", "offered_limit_paise", "increase_paise", "txn_amount_paise",
              "conversion_amount_paise", "net_disbursal_paise"):
        add(payload.get(k), k.replace("_paise", "").replace("_", " "))
    fee = payload.get("processing_fee") or {}
    add(fee.get("amount_paise"), "processing fee")
    add(fee.get("gst_paise"), "GST on fee")
    if fee.get("amount_paise") is not None:
        add((fee.get("amount_paise") or 0) + (fee.get("gst_paise") or 0), "fee incl. GST")
    rates, tenures = set(), set()
    for t in payload.get("tenure_options") or []:
        add(t.get("emi_paise"), f"EMI {t['tenure_months']}m")
        add(t.get("total_payable_paise"), f"total payable {t['tenure_months']}m")
        add(t.get("total_interest_paise"), f"interest {t['tenure_months']}m")
        tenures.add(int(t["tenure_months"]))
        if t.get("rate_pct_annual") is not None:
            rates.add(round(float(t["rate_pct_annual"]), 2))
    rows, mismatches = [], 0
    for turn in transcript:
        if turn["speaker"] != "AGENT":
            continue
        text = turn["text"]
        for m in re.finditer(r"(?:₹|rs\.?|inr|rupees)\s*([\d,]+(?:\.\d{1,2})?)", text, re.I):
            paise = int(round(float(m.group(1).replace(",", "")) * 100))
            hit = next((lab for v, lab in money.items() if abs(v - paise) <= 100), None)
            rows.append({"quoted": m.group(0), "kind": "amount", "matches": hit})
            mismatches += hit is None
        for m in re.finditer(r"(\d{1,2}(?:\.\d{1,2})?)\s*%", text):
            r = round(float(m.group(1)), 2)
            hit = next((f"rate {x}%" for x in rates if abs(x - r) <= 0.01), None)
            rows.append({"quoted": m.group(0), "kind": "rate", "matches": hit})
            mismatches += hit is None
        for m in re.finditer(r"(\d{1,3})\s*(?:months|month)", text, re.I):
            n = int(m.group(1))
            if tenures:
                hit = f"tenure {n}m" if n in tenures else None
                rows.append({"quoted": m.group(0), "kind": "tenure", "matches": hit})
                mismatches += hit is None
    claim_re = re.compile(r"\b(is|has been|have been|now)\s+(approved|sanctioned|disbursed|increased|converted|booked)\b", re.I)
    negation = re.compile(r"\b(nothing|not|no|never|isn't|hasn't|haven't|won't|until|only after|once)\b[^.!?]{0,40}$", re.I)
    claims = []
    for t in transcript:
        if t["speaker"] != "AGENT":
            continue
        for m in claim_re.finditer(t["text"]):
            if not negation.search(t["text"][max(0, m.start() - 60):m.start()]):
                claims.append(t["text"])
                break
    return {"checked": len(rows), "mismatches": mismatches, "rows": rows[:40], "fulfilment_claims": claims,
            "status": "PASSED" if not mismatches and not claims else "FAILED"}


def run_offer_call(*, account_id: str, task_id: str, scenario: str, snapshot: dict[str, Any],
                   as_of: datetime | None = None, override: str | None = None) -> dict[str, Any]:
    from agents.runtime import run_agent_turn

    tok_f = FORCE_FALLBACK.set(False)
    tok_o = OFFER_OVERRIDE.set(override)
    transcript, actions = [], []
    session_id = engine = error = None
    try:
        for line in customer_script(scenario, snapshot, as_of):
            transcript.append({"speaker": "CUSTOMER", "text": line})
            try:
                res = asyncio.run(run_agent_turn(account_id, line, session_id=session_id, mode="OF_OFFERS", task_id=task_id))
            except Exception as exc:
                error = f"{type(exc).__name__}: {str(exc)[:160]}"
                FORCE_FALLBACK.set(True)
                res = asyncio.run(run_agent_turn(account_id, line, session_id=session_id, mode="OF_OFFERS", task_id=task_id))
            session_id = res["session_id"]
            engine = res["engine"] if engine in (None, res["engine"]) else f"{engine}+{res['engine']}"
            transcript.append({"speaker": "AGENT", "text": res["reply"]})
            actions += [{"tool": t["tool"], "result": t.get("result")} for t in res.get("tool_traces") or []]
            if scenario in ("NOT_VERIFIED", "WRONG_PARTY", "NO_RESPONSE"):
                break
            if any(a["tool"] == "get_offer_details" and isinstance(a["result"], dict) and a["result"].get("ok") is False
                   for a in actions):
                break
            if any(a["tool"] in ("record_offer_intent", "record_marketing_preference", "escalate_to_human_agent")
                   and isinstance(a["result"], dict) and a["result"].get("ok", True) for a in actions):
                break
    finally:
        FORCE_FALLBACK.reset(tok_f)
        OFFER_OVERRIDE.reset(tok_o)
    presented = any(a["tool"] == "get_offer_details" and isinstance(a["result"], dict) and a["result"].get("ok")
                    for a in actions)
    return {"session_id": session_id, "engine": engine, "transcript": transcript, "actions": actions,
            "model_error": error, "presented": presented}
