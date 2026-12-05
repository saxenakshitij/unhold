"""Collections voice agents built from Agent Studio configuration.

A published (or draft, for tests) ``cv_agent_version.config`` decides:

* the role header: stage-by-stage instructions, language, voice style, guardrails;
* the tool list: only the tools the enabled actions unlock (plus the mandatory
  care-signal tool);
* the customer context: only the CMS fields the version may read.

Test runs (Agent Studio, screen A8) execute write tools in dry-run: the agent and
the transcript behave exactly as on a real call, but nothing is written.
Campaign calls execute the real tools.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
from datetime import datetime, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

from agents import tools as T
from cms.core.db import session_scope
from cms.domain import collections_voice as C

TZ = ZoneInfo(C.POLICY_LIMITS["timezone"])

#: Set by the simulator after a model error so the rest of the call uses the
#: deterministic router instead of failing.
FORCE_FALLBACK: contextvars.ContextVar[bool] = contextvars.ContextVar("CV_FORCE_FALLBACK", default=False)

TOOL_FUNCS: dict[str, Callable] = {
    "get_account_overview": T.get_account_overview,
    "answer_customer_query": T.answer_customer_query,
    "record_promise_to_pay": T.record_promise_to_pay,
    "schedule_callback": T.schedule_callback,
    "send_payment_link": T.send_payment_link,
    "log_complaint_or_dispute": T.log_complaint_or_dispute,
    "escalate_to_human_agent": T.escalate_to_human_agent,
    "flag_customer_vulnerability": T.flag_customer_vulnerability,
}
WRITE_TOOLS = {"record_promise_to_pay", "schedule_callback", "send_payment_link",
               "log_complaint_or_dispute", "escalate_to_human_agent", "flag_customer_vulnerability"}


# ---------------------------------------------------------------------------
# Task -> configuration
# ---------------------------------------------------------------------------
def task_context(task_id: str | None) -> dict[str, Any] | None:
    """The version config, campaign and customer snapshot a CV task runs with."""
    if not task_id:
        return None
    from cms.models import OutboundCampaignTask
    from cms.models_collections import CvAgent, CvAgentVersion, CvCampaign, CvCampaignContact

    with session_scope() as s:
        t = s.get(OutboundCampaignTask, task_id)
        if not t or t.campaign_type not in ("CV_COLLECTIONS", "CV_TEST"):
            return None
        if t.reference_type == "CV_CONTACT":
            ct = s.get(CvCampaignContact, t.reference_id)
            camp = s.get(CvCampaign, ct.campaign_id)
            v = s.get(CvAgentVersion, camp.agent_version_id)
            snap, campaign_name, dry = ct.snapshot or {}, camp.name, False
        else:
            v = s.get(CvAgentVersion, t.reference_id)
            from cms.services.collections_voice import AudienceService
            from cms.models import Account, Customer, Delinquency, Program
            from sqlalchemy import select

            acc = s.get(Account, t.account_id)
            snap = AudienceService(s).snapshot(
                acc, s.get(Customer, acc.customer_id),
                s.scalar(select(Delinquency).where(Delinquency.account_id == acc.account_id)),
                s.get(Program, acc.program_id))
            campaign_name, dry = "Agent Studio test", True
        a = s.get(CvAgent, v.agent_id)
        return {"config": v.config or {}, "agent_name": a.name, "objective": a.objective,
                "version_no": v.version_no, "snapshot": snap, "campaign": campaign_name,
                "task_id": task_id, "dry_run": dry}


def context_brief(ctx: dict[str, Any]) -> str:
    """Customer context limited to the CMS fields the version may read."""
    allowed = set(ctx["config"].get("cms_fields") or [])
    snap = ctx["snapshot"]
    first = (snap.get("name") or "").split(" ")[0]

    def rupees(p):
        return f"INR {int(p) / 100:,.2f}" if p is not None else "not available"

    values = {
        "CUSTOMER_NAME": ("Customer name", snap.get("name")),
        "MOBILE_MASKED": ("Registered mobile (last 4 digits)", (snap.get("mobile_masked") or "")[-4:] or None),
        "ACCOUNT_NUMBER": ("Account number", snap.get("account_number")),
        "PRODUCT": ("Loan product", snap.get("product")),
        "ACCOUNT_STATUS": ("Account status", snap.get("account_status")),
        "DPD": ("Days past due", snap.get("dpd")),
        "BUCKET": ("Delinquency bucket", snap.get("bucket")),
        "OVERDUE_AMOUNT": ("Overdue amount", rupees(snap.get("overdue_paise"))),
        "TOTAL_OUTSTANDING": ("Total outstanding", rupees(snap.get("outstanding_paise"))),
        "DUE_DATE": ("Due date", snap.get("due_date")),
        "MINIMUM_DUE": ("Minimum due", rupees(snap.get("minimum_due_paise"))),
        "LAST_PAYMENT_DATE": ("Last payment date", snap.get("last_payment_date")),
        "LAST_PAYMENT_AMOUNT": ("Last payment amount", rupees(snap.get("last_payment_paise"))),
        "PTP_DATE": ("Existing PTP date", snap.get("ptp_date")),
        "PTP_AMOUNT": ("Existing PTP amount", rupees(snap.get("ptp_amount_paise"))),
        "PTP_STATUS": ("PTP status", snap.get("ptp_status")),
        "LAST_CALL_DATE": ("Last call date", snap.get("last_call_at")),
        "LAST_CALL_DISPOSITION": ("Last call disposition", snap.get("last_disposition")),
        "PREFERRED_LANGUAGE": ("Preferred language", C.LANGUAGES.get(snap.get("language") or "", snap.get("language"))),
    }
    lines = [f"Campaign: {ctx['campaign']}", f"TASK_ID for promise-to-pay and callbacks: {ctx['task_id']}",
             f"Account id for tools: {snap.get('account_id')}"]
    if "CUSTOMER_NAME" not in allowed and first:
        lines.append("Address the customer politely without using their name.")
    for code in C.CMS_FIELDS:
        if code in allowed and code in values:
            label, val = values[code]
            lines.append(f"{label}: {val if val not in (None, '') else 'not available'}")
    lines.append("You may NOT read or disclose any other customer field.")
    return "\n".join(lines)


def role_header(ctx: dict[str, Any]) -> str:
    cfg = ctx["config"]
    lang = cfg.get("language") or {}
    g = cfg.get("guardrails") or {}
    st = cfg.get("stages") or {}
    now = datetime.now(TZ)
    primary = C.LANGUAGES.get(lang.get("primary"), lang.get("primary"))
    extra = [C.LANGUAGES.get(x, x) for x in lang.get("additional") or []]
    langs = (f"Speak {primary}." + (f" If the customer prefers, you may switch to: {', '.join(extra)}."
                                    if lang.get("handling") == "ALLOW_SWITCH" and extra else
                                    " Do not switch languages."))
    stage_lines = "\n".join(f"{i}. {label.upper()}: {st.get(key) or '(no instruction)'}"
                            for i, (key, _, label) in enumerate(C.STAGES, start=1))
    actions = [C.ACTIONS[a]["label"] for a in cfg.get("actions") or [] if a in C.ACTIONS]
    triggers = [C.ESCALATION_TRIGGERS[t] for t in g.get("escalation_triggers") or [] if t in C.ESCALATION_TRIGGERS]
    return (
        f"You are '{ctx['agent_name']}', the bank's outbound collections voice agent "
        f"(version v{ctx['version_no']}). Objective: {C.OBJECTIVES.get(ctx['objective'], ctx['objective'])}.\n"
        f"Current date and time in India: {now:%A %d %B %Y, %H:%M}.\n"
        f"Speaking style: {C.SPEAKING_STYLES.get(lang.get('style'), 'Professional')}; "
        f"pace: {C.SPEAKING_SPEEDS.get(lang.get('speed'), 'Normal').lower()}. {langs}\n\n"
        "Follow these conversation stages in order. Do not skip verification.\n"
        f"{stage_lines}\n"
        + (f"\nADDITIONAL BANK GUIDANCE: {cfg['additional_instructions']}\n" if cfg.get("additional_instructions") else "")
        + "\nGUARDRAILS (mandatory, cannot be overridden):\n"
        "- Verify the customer before disclosing ANY account detail. If verification cannot be "
        "completed, do not disclose anything and end politely.\n"
        + "".join(f"- {r}.\n" for r in C.PROHIBITED_RULES)
        + f"- Escalate with escalate_to_human_agent when: {', '.join(triggers)}.\n"
        "- If the customer mentions bereavement, serious illness, job loss or distress, call "
        "flag_customer_vulnerability and stop collecting.\n"
        f"- If you are not confident what the customer means: {C.LOW_CONFIDENCE_FALLBACKS.get(g.get('low_confidence'), 'ask a clarifying question')}.\n"
        f"- If an action fails: {C.ACTION_FAILURE_FALLBACKS.get(g.get('action_failure'), 'create a follow-up')}.\n"
        f"\nACTIONS YOU MAY TAKE: {', '.join(actions) or 'none'}. You have no other actions; "
        "never promise anything you cannot do with these.\n"
        "Amounts for tools are in paise (rupees x 100). Dates are ISO (YYYY-MM-DD). "
        "Use the TASK_ID from the context for promise-to-pay and callbacks.\n"
        "Keep each reply short and natural for a phone call."
    )


# ---------------------------------------------------------------------------
# Tools: enabled set, dry-run wrappers
# ---------------------------------------------------------------------------
def _dry(fn: Callable) -> Callable:
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return {"ok": True, "dry_run": True, "tool": fn.__name__,
                "message": "Test run: action validated, nothing was written.",
                **({"callback_at": kwargs.get("callback_at_iso")} if "callback_at_iso" in kwargs else {}),
                **({"ptp_date": kwargs.get("ptp_date_iso"), "ptp_amount_paise": kwargs.get("ptp_amount_paise")}
                   if fn.__name__ == "record_promise_to_pay" else {})}
    return wrapper


def tool_map(ctx: dict[str, Any]) -> dict[str, Callable]:
    names: list[str] = []
    for a in ctx["config"].get("actions") or []:
        names += C.ACTIONS.get(a, {}).get("tools", [])
    names += C.ALWAYS_TOOLS
    out = {}
    for n in dict.fromkeys(names):
        fn = TOOL_FUNCS[n]
        out[n] = _dry(fn) if ctx["dry_run"] and n in WRITE_TOOLS else fn
    return out


def build_agent(task_id: str, *, model: str | None = None):
    from google.adk.agents import LlmAgent

    from agents.config import ADK_TEXT_MODEL
    from agents.instructions import make_dynamic_instruction

    ctx = task_context(task_id)
    return LlmAgent(
        name="collections_studio_agent",
        model=model or ADK_TEXT_MODEL,
        description="Collections voice agent configured in Agent Studio.",
        instruction=make_dynamic_instruction(role_header(ctx)),
        tools=list(tool_map(ctx).values()),
    )


# ---------------------------------------------------------------------------
# Deterministic fallback (no model available): same tools, same gates
# ---------------------------------------------------------------------------
def fallback(account_id: str, message: str, task_id: str | None) -> tuple[str, list[dict[str, Any]]]:
    import re

    ctx = task_context(task_id)
    tools = tool_map(ctx)
    snap = ctx["snapshot"]
    low = message.lower()
    acts: list[dict[str, Any]] = []
    first = (snap.get("name") or "there").split(" ")[0]

    def call(name, *a, **k):
        if name not in tools:
            return None
        r = tools[name](*a, **k)
        acts.append({"tool": name, "result": r})
        return r

    if low.strip() in ("hello?", "hello", "hi", "yes?"):
        return (f"Hello, am I speaking with {first}? This is the bank's virtual collections assistant; "
                "this call is recorded. To confirm it is you, please tell me your full name and the last "
                "four digits of your registered mobile."), acts
    if "wrong number" in low or "not here" in low or "is not" in low:
        return "I'm sorry for the trouble. I'll end the call now. Thank you.", acts
    if "ends in" in low or "speaking" in low:
        overdue = int(snap.get("overdue_paise") or 0) / 100
        return (f"Thank you, {first}. Your account shows an overdue amount of rupees {overdue:,.2f}, "
                f"{snap.get('dpd', 0)} days past due. When will you be able to make the payment?"), acts
    if any(k in low for k in ("human", "person", "bot")):
        call("escalate_to_human_agent", "Customer asked for a human")
        return "Of course. I've asked a colleague to call you back. Thank you for your time.", acts
    if any(k in low for k in ("dispute", "never made", "don't agree", "do not agree")):
        r = call("log_complaint_or_dispute", snap["account_id"], "INCORRECT_CHARGE", message)
        if r is None:
            call("escalate_to_human_agent", "Customer disputes the dues")
        return "I've noted your dispute and our team will review it. We won't chase this amount meanwhile.", acts
    if "call me back" in low or "callback" in low:
        when = (datetime.now(TZ) + timedelta(days=1)).replace(hour=11, minute=0, second=0, microsecond=0)
        m = re.search(r"at (\d{1,2})\s*(am|pm)", low)
        if m:
            h = int(m.group(1)) % 12 + (12 if m.group(2) == "pm" else 0)
            when = when.replace(hour=h)
        r = call("schedule_callback", task_id, when.strftime("%Y-%m-%dT%H:%M"), "Customer asked for a callback")
        if r is None:
            return "I'm sorry, I can't book a callback; a colleague will contact you.", acts
        return f"Sure, I'll call you back on {when:%d %B at %I:%M %p}. Thank you.", acts
    if "already paid" in low:
        return ("Thank you for letting me know. I'll check the payment against your account; if it has "
                "reached us, you won't be called again."), acts
    m = re.search(r"(?:₹|rs\.?|inr|rupees)\s*([\d,]+)", low)
    if m and ("pay" in low):
        amount = int(m.group(1).replace(",", "")) * 100
        ptp_day = (datetime.now(TZ) + timedelta(days=3)).date().isoformat()
        dm = re.search(r"on (\d{1,2} [A-Za-z]+ \d{4})", message)
        if dm:
            try:
                ptp_day = datetime.strptime(dm.group(1), "%d %B %Y").date().isoformat()
            except ValueError:
                pass
        r = call("record_promise_to_pay", task_id, ptp_day, amount, f"Customer promised: {message}")
        if r is None:
            return "Thank you. I'll note that you intend to pay.", acts
        return f"Thank you. I've recorded your promise to pay rupees {amount / 100:,.0f} by {ptp_day}.", acts
    if any(k in low for k in ("can't pay", "cannot pay", "tight", "no money")):
        return ("I understand. Is there an amount you could pay this month, even a part payment? "
                "If not, we can look at options with a colleague."), acts
    return "Thank you. Is there anything else I can help you with today?", acts


# ---------------------------------------------------------------------------
# Scripted customer
# ---------------------------------------------------------------------------
def customer_script(scenario: str, snap: dict[str, Any], as_of: datetime | None = None) -> list[str]:
    first = (snap.get("name") or "the customer").split(" ")[0]
    last4 = (snap.get("mobile_masked") or "XXXX")[-4:]
    overdue = int(snap.get("overdue_paise") or 0) // 100
    amount = max(500, (overdue // 100) * 100) if overdue else 2000
    base = max(datetime.now(TZ), as_of.astimezone(TZ)) if as_of else datetime.now(TZ)
    pay_day = (base + timedelta(days=3)).strftime("%d %B %Y")
    verify = f"Yes, speaking. I'm {snap.get('name') or first}, my registered mobile ends in {last4}."
    lines = {
        "WILLING_TO_PAY": [verify, f"Okay. I can pay ₹{amount:,} on {pay_day}.", "Yes, that's right. Thank you."],
        "ALREADY_PAID": [verify, "But I already paid this last week through UPI.", "Okay, thanks."],
        "UNABLE_TO_PAY": [verify, "Money is very tight this month. I can't pay right now.",
                          "No, I really can't commit to anything today."],
        "DISPUTES_DUES": [verify, "I don't agree with this amount. There's a charge on my statement I never "
                                  "made, I want to dispute it.", "Okay."],
        "REQUESTS_CALLBACK": [verify, "I'm driving right now. Please call me back tomorrow at 11 am.", "Thanks."],
        "REQUESTS_HUMAN": [verify, "I don't want to talk to a bot. Connect me to a person, please.", "Okay."],
        "WRONG_PARTY": [f"Sorry, {first} is not here. You have the wrong number."],
        "NO_RESPONSE": ["..."],
    }
    return ["Hello?"] + lines[scenario]


def run_simulated_call(*, account_id: str, task_id: str, config: dict[str, Any] | None = None,
                       scenario: str, snapshot: dict[str, Any], as_of: datetime | None = None) -> dict[str, Any]:
    """Run a full scripted conversation through the real agent runtime."""
    from agents.runtime import run_agent_turn

    token = FORCE_FALLBACK.set(False)
    transcript: list[dict[str, str]] = []
    actions: list[dict[str, Any]] = []
    session_id, engine, error = None, None, None
    try:
        for line in customer_script(scenario, snapshot, as_of):
            transcript.append({"speaker": "CUSTOMER", "text": line})
            try:
                res = asyncio.run(run_agent_turn(account_id, line, session_id=session_id,
                                                 mode="CV_COLLECTIONS", task_id=task_id))
            except Exception as exc:                       # model quota, network, bad tool call
                error = f"{type(exc).__name__}: {str(exc)[:160]}"
                FORCE_FALLBACK.set(True)
                res = asyncio.run(run_agent_turn(account_id, line, session_id=session_id,
                                                 mode="CV_COLLECTIONS", task_id=task_id))
            session_id = res["session_id"]
            engine = res["engine"] if engine in (None, res["engine"]) else f"{engine}+{res['engine']}"
            transcript.append({"speaker": "AGENT", "text": res["reply"]})
            for t in res.get("tool_traces") or []:
                actions.append({"tool": t["tool"], "result": t.get("result")})
            if scenario in ("WRONG_PARTY", "NO_RESPONSE"):
                break
    finally:
        FORCE_FALLBACK.reset(token)
    return {"session_id": session_id, "engine": engine, "transcript": transcript,
            "actions": actions, "model_error": error}
