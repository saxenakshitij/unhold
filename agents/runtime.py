"""Google ADK Runtime:
- Phase 1: Multi-turn text execution via ADK Runner.run_async() (with deterministic
  local policy-driven tool fallback when GEMINI_API_KEY is not configured).
- Phase 2: Real-time bidirectional voice via ADK Runner.run_live() + Gemini Live API
  over FastAPI WebSockets.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from google.adk.agents import LiveRequestQueue
from google.adk.agents.run_config import RunConfig, StreamingMode
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from sqlalchemy import func, select

from agents.config import ADK_APP_NAME, ADK_LIVE_MODEL, ADK_TEXT_MODEL, has_gemini_api_key
from agents.inbound import build_inbound_live_voice_agent, build_inbound_root_agent
from agents.instructions import build_outbound_task_brief, build_program_policy_brief
from agents import guardrails
from agents.gateway import DEFAULT_GATEWAY
from agents.outbound import risk_and_offers
from agents.outbound import (build_collections_ots_agent, build_dispute_form_agent,
                             build_pre_due_reminder_agent, build_surplus_refund_agent)
from agents.tools import (
    CURRENT_AGENT_CODE,
    CURRENT_ACCOUNT_ID,
    CURRENT_CALLER_VERIFIED,
    CURRENT_LIVE_KBA_REQUIRED,
    CURRENT_TURN_GUARD,
    CURRENT_VOICE_SESSION_ID,
    _clear_kba_state,
    answer_customer_query,
    capture_beneficiary_bank_details,
    check_permissible_policy,
    escalate_to_human_agent,
    submit_dispute_form,
    log_complaint_or_dispute,
    log_service_request,
    record_promise_to_pay,
)
from cms.core.db import session_scope
from cms.core.ids import new
from cms.core.pii import mask_text
from cms.models import Account, OutboundCampaignTask, VoiceAction, VoiceAgent, VoiceSession, VoiceTurn
from cms.services.conversation_store import ConversationStore

logger = logging.getLogger(__name__)


def _build_session_service():
    db_url = os.getenv("ADK_SESSION_DB_URL")
    if db_url:
        try:
            from google.adk.sessions import DatabaseSessionService

            return DatabaseSessionService(db_url=db_url)
        except Exception:
            pass
    return InMemorySessionService()


_SESSION_SERVICE = _build_session_service()

_AGENT_META = {
    "INBOUND": (
        "adk.inbound",
        "Unhold Inbound ADK Coordinator",
        "Multi-agent inbound coordinator (Query, Request & Policy Gate, Dispute Specialists)",
        ["QUERY", "FEE_WAIVER", "LIMIT_INCREASE", "CARD_BLOCK", "CHARGEBACK", "FRAUD"],
    ),
    "PRE_DUE_REMINDER": (
        "outbound.predue",
        "Unhold Pre-Due Reminder Agent",
        "Outbound payment reminder & Promise-to-Pay agent triggered N days before due date",
        ["PRE_DUE_REMINDER", "PTP_CAPTURE", "BILL_QUERY"],
    ),
    "COLLECTIONS_OTS": (
        "outbound.collections",
        "Unhold Collections & OTS Agent",
        "Bucket-driven delinquency collections & policy-gated One-Time Settlement agent",
        ["COLLECTIONS", "PTP_CAPTURE", "ONE_TIME_SETTLEMENT"],
    ),
    "SURPLUS_REFUND": (
        "outbound.surplus",
        "Unhold Surplus Refund Agent",
        "Outbound agent capturing beneficiary bank details when a surplus ages past the threshold",
        ["SURPLUS_REFUND", "BENEFICIARY_CAPTURE", "SURPLUS_WITHDRAWAL"],
    ),
    "DISPUTE_FORM": (
        "outbound.dispute",
        "Unhold Dispute Form Agent",
        "Outbound agent completing the dispute form after a dispute is raised",
        ["DISPUTE_FORM", "CHARGEBACK", "UNRECOGNISED_AUTHORISATION"],
    ),
}
_AGENT_META.update(risk_and_offers.AGENT_META)
_AGENT_META["OF_OFFERS"] = (
    "outbound.of_offers",
    "Product Offer Studio Agent",
    "Outbound product-offer agent configured in Agent Studio (talk track, offer fields, intent capture)",
    ["OFFER_PRESENTMENT", "INTENT_CAPTURE"],
)
_AGENT_META["CV_COLLECTIONS"] = (
    "outbound.cv_collections",
    "Collections Studio Agent",
    "Outbound collections agent configured in Agent Studio (stages, fields, actions, guardrails)",
    ["COLLECTIONS", "PTP_CAPTURE", "CALLBACK", "PAYMENT_LINK"],
)


def _supported_languages() -> list[str]:
    from cms.domain import languages

    return [lang.label for lang in languages.LANGUAGES.values()]


_SUPPORTED_LANGUAGES = _supported_languages()


def _ensure_voice_agent(db, mode: str) -> VoiceAgent:
    code, name, persona, intents = _AGENT_META.get(mode, _AGENT_META["INBOUND"])
    agent = db.scalar(select(VoiceAgent).where(VoiceAgent.agent_code == code))
    if not agent:
        agent = VoiceAgent(
            voice_agent_id=new("voice_agent"),
            agent_code=code,
            agent_name=name,
            persona=persona,
            model=ADK_TEXT_MODEL,
            languages=_SUPPORTED_LANGUAGES,
            handled_intents=intents,
            agent_status="ACTIVE",
        )
        db.add(agent)
        db.flush()
    elif agent.languages != _SUPPORTED_LANGUAGES:
        agent.languages = _SUPPORTED_LANGUAGES
    return agent


def _ensure_voice_session(
    account_id: str,
    *,
    session_id: str | None,
    mode: str,
    channel: str,
    task_id: str | None = None,
) -> tuple[str, str]:
    with session_scope() as db:
        agent = _ensure_voice_agent(db, mode)
        if session_id:
            existing = db.get(VoiceSession, session_id)
            if existing:
                return existing.voice_session_id, agent.agent_code
        acc = db.get(Account, account_id)
        direction = "INBOUND" if mode == "INBOUND" else "OUTBOUND"
        vs = VoiceSession(
            voice_session_id=session_id or new("voice_session"),
            agent_id=agent.voice_agent_id,
            customer_id=acc.customer_id if acc else None,
            account_id=account_id,
            channel=channel,
            direction=direction,
            campaign_code=None if mode == "INBOUND" else mode,
            started_at=datetime.now(timezone.utc),
            session_status="ACTIVE",
            intent=mode,
            sentiment="NEUTRAL",
        )
        db.add(vs)
        if task_id:
            task = db.get(OutboundCampaignTask, task_id)
            if task:
                task.voice_session_id = vs.voice_session_id
                if task.status == "QUEUED":
                    task.status = "IN_PROGRESS"
        db.flush()
        return vs.voice_session_id, agent.agent_code


def _build_agent(mode: str, *, live: bool = False, task_id: str | None = None):
    mdl = ADK_LIVE_MODEL if live else ADK_TEXT_MODEL
    if mode == "CV_COLLECTIONS":
        from agents import collections_sim
        return collections_sim.build_agent(task_id, model=mdl)
    if mode == "OF_OFFERS":
        from agents import offer_sim
        return offer_sim.build_agent(task_id, model=mdl)
    if mode in ("PRE_DUE_REMINDER", "OUTBOUND_PRE_DUE_REMINDER"):
        return build_pre_due_reminder_agent(model=mdl)
    if mode in ("COLLECTIONS_OTS", "OUTBOUND_COLLECTIONS_OTS"):
        return build_collections_ots_agent(model=mdl)
    if mode == "SURPLUS_REFUND":
        return build_surplus_refund_agent(model=mdl)
    if mode == "DISPUTE_FORM":
        return build_dispute_form_agent(model=mdl)
    if mode in risk_and_offers.BUILDERS:
        return risk_and_offers.BUILDERS[mode](model=mdl)
    if live:
        return build_inbound_live_voice_agent(model=mdl)
    return build_inbound_root_agent(model=mdl)


_IFSC = re.compile(r"\b([A-Za-z]{4}0[A-Za-z0-9]{6})\b")
_ACCT = re.compile(r"\b(\d{9,18})\b")


def _surplus_fallback(message: str, task_id: str | None) -> tuple[str, list[dict[str, Any]]]:
    low = message.lower()
    actions: list[dict[str, Any]] = []
    if not task_id:
        return "This call needs a surplus refund task.", actions
    if any(k in low for k in ("keep it", "keep the balance", "not interested", "no refund")):
        from cms.services.surplus import SurplusRefundService
        with session_scope() as db:
            SurplusRefundService(db).record_outcome(
                task_id, outcome="DECLINED", note=f"Customer keeps the surplus: {message}"[:400],
                actor="outbound.surplus")
        return "Understood — the balance stays on your card and will be used against future spends.", actions
    ifsc = _IFSC.search(message)
    acct = _ACCT.search(message)
    if not (ifsc and acct):
        return ("To refund your surplus I need the account holder name, bank account number "
                "and IFSC code of your bank account."), actions
    name = re.search(r"(?:name(?: is)?|holder(?: is)?)\s*[:\-]?\s*([A-Za-z][A-Za-z .]{1,60}?)(?:,|\.|$| account| ifsc| bank)",
                     message, re.I)
    bank = re.search(r"(?:bank(?: is)?)\s*[:\-]?\s*([A-Za-z][A-Za-z .]{1,40}?)(?:,|\.|$| account| ifsc)",
                     message, re.I)
    acct_type = "CURRENT" if "current" in low else "SAVINGS"
    with session_scope() as db:
        holder = name.group(1).strip() if name else None
        if not holder:
            t = db.get(OutboundCampaignTask, task_id)
            from cms.models import Customer
            c = db.get(Customer, t.customer_id) if t else None
            holder = c.customer_full_name if c else "Account holder"
    res = capture_beneficiary_bank_details(
        task_id, holder, acct.group(1), ifsc.group(1).upper(),
        bank_name=bank.group(1).strip() if bank and "ifsc" not in bank.group(1).lower() else "",
        account_type=acct_type)
    actions.append({"tool": "capture_beneficiary_bank_details", "result": res})
    if not res.get("ok"):
        return f"I couldn't save those details: {res.get('message')}. Could you repeat them?", actions
    return (f"Thank you. I've saved {res['bank_name']} account {res['account_masked']} "
            f"(IFSC {res['ifsc_code']}) and raised refund request {res.get('request_number') or res['service_request_id']} "
            f"for INR {res['amount_paise'] / 100:,.2f}. Our operations team approves it before the payout."), actions


_REASON_WORDS = (
    ("UNAUTHORISED", ("did not make", "didn't make", "not me", "unauthori", "fraud", "don't recognise", "dont recognise")),
    ("DUPLICATE_CHARGE", ("twice", "duplicate", "double")),
    ("AMOUNT_MISMATCH", ("wrong amount", "more than", "overcharged", "amount mismatch")),
    ("CANCELLED_NOT_REFUNDED", ("cancel", "refund")),
    ("NOT_RECEIVED", ("not received", "never received", "not delivered", "never delivered", "didn't receive")),
    ("DEFECTIVE_GOODS", ("defective", "damaged", "broken")),
)


def _dispute_fallback(message: str, task_id: str | None) -> tuple[str, list[dict[str, Any]]]:
    low = message.lower()
    actions: list[dict[str, Any]] = []
    if not task_id:
        return "This call needs a dispute form task.", actions
    reason = next((code for code, words in _REASON_WORDS if any(w in low for w in words)), "OTHER")
    in_possession = not any(w in low for w in ("lost", "stolen", "don't have the card", "dont have the card"))
    contacted = any(w in low for w in ("contacted", "spoke to", "called the merchant", "emailed the merchant"))
    date_match = re.search(r"\b(20\d\d-\d\d-\d\d)\b", message)
    res = submit_dispute_form(task_id, reason, message[:1000], card_in_possession=in_possession,
                              merchant_contacted=contacted,
                              merchant_contact_date_iso=date_match.group(1) if date_match else "")
    actions.append({"tool": "submit_dispute_form", "result": res})
    if not res.get("ok"):
        return f"I couldn't submit the form: {res.get('message')}", actions
    return (f"Thank you. Your dispute form is submitted with reason "
            f"{reason.replace('_', ' ').lower()}. We'll update you as the dispute progresses."), actions


def _extract_inr_paise(text: str, default_paise: int = 40000) -> int:
    m = re.search(r"(?:inr|rs\.?|₹)\s*([0-9][0-9,]*(?:\.[0-9]+)?)", text, re.I)
    if not m:
        m = re.search(r"\b([0-9][0-9,]*(?:\.[0-9]+)?)\b", text)
    if not m:
        return default_paise
    val = float(m.group(1).replace(",", ""))
    return max(100, int(round(val * 100)))


def _local_policy_fallback(
    account_id: str, message: str, *, mode: str, task_id: str | None
) -> tuple[str, list[dict[str, Any]]]:
    """Deterministic policy-driven fallback executing the exact same ADK tools
    when GEMINI_API_KEY is not configured in .env."""
    low = message.lower()
    actions: list[dict[str, Any]] = []

    if mode == "CV_COLLECTIONS":
        from agents import collections_sim
        return collections_sim.fallback(account_id, message, task_id)
    if mode == "OF_OFFERS":
        from agents import offer_sim
        return offer_sim.fallback(account_id, message, task_id)
    if mode == "SURPLUS_REFUND":
        return _surplus_fallback(message, task_id)
    if mode == "DISPUTE_FORM":
        return _dispute_fallback(message, task_id)
    if mode in risk_and_offers.FALLBACKS:
        return risk_and_offers.FALLBACKS[mode](message, task_id)

    if "escalat" in low or "supervisor" in low or "human" in low:
        res = escalate_to_human_agent(message)
        actions.append({"tool": "escalate_to_human_agent", "result": res})
        return "I have escalated your session to a human specialist right away.", actions

    status_q = _status_query_code(low)
    if status_q:
        qres = answer_customer_query(account_id, status_q)
        actions.append({"tool": "answer_customer_query", "result": qres})
        return (f"[{status_q.replace('_', ' ').title()}] "
                f"{json.dumps(qres.get('result', {}), default=str)} "
                f"(Logged Query SR: {qres.get('service_request_id')})", actions)

    if ("promise" in low or "ptp" in low or "will pay" in low) and task_id:
        amt = _extract_inr_paise(message, default_paise=100000)
        ptp_dt = (date.today() + timedelta(days=3)).isoformat()
        res = record_promise_to_pay(task_id, ptp_dt, amt, f"Customer committed to pay via agent: {message}")
        actions.append({"tool": "record_promise_to_pay", "result": res})
        return (
            f"Thank you! I have recorded your Promise-to-Pay of INR {amt / 100:,.2f} "
            f"for {ptp_dt} on task {task_id}.",
            actions,
        )

    new_type = _new_request_fallback(account_id, message, low)
    if new_type:
        return new_type

    if "one time settlement" in low or "ots" in low or "settle" in low:
        amt = _extract_inr_paise(message, default_paise=1000000)
        chk = check_permissible_policy(account_id, "ONE_TIME_SETTLEMENT", requested_amount_paise=amt)
        actions.append({"tool": "check_permissible_policy", "result": chk})
        if not chk.get("permitted"):
            return f"OTS request cannot be logged under program policy: {chk.get('summary')}", actions
        logged = log_service_request(account_id, "ONE_TIME_SETTLEMENT", message, requested_amount_paise=amt)
        actions.append({"tool": "log_service_request", "result": logged})
        if task_id and logged.get("ok"):
            with session_scope() as db:
                t = db.get(OutboundCampaignTask, task_id)
                if t:
                    t.status = "OTS_LOGGED"
                    t.service_request_id = logged.get("service_request_id")
                    t.outcome_summary = f"OTS logged ({logged.get('service_request_id')})"
        return (
            f"One-Time Settlement policy check passed ({chk.get('decision')}). "
            f"Logged Service Request {logged.get('service_request_id')} "
            f"(Status: {logged.get('status')}, Team: {chk.get('approval_team') or 'Auto-Resolved'}).",
            actions,
        )

    if "waiv" in low:
        amt = _extract_inr_paise(message, default_paise=40000)
        if "interest" in low or "emi" in low:
            chk = check_permissible_policy(account_id, "INTEREST_WAIVER", requested_amount_paise=amt)
            actions.append({"tool": "check_permissible_policy", "result": chk})
            if not chk.get("permitted"):
                return f"EMI Interest Waiver is not permissible: {chk.get('summary')}", actions
            logged = log_service_request(account_id, "INTEREST_WAIVER", message, requested_amount_paise=amt)
            actions.append({"tool": "log_service_request", "result": logged})
            return (
                f"EMI Interest Waiver checked ({chk.get('decision')}). "
                f"Logged SR {logged.get('service_request_id')} ({logged.get('status')}).",
                actions,
            )
        fee_code = "LATE_PAYMENT_CHARGE"
        if "annual" in low:
            fee_code = "ANNUAL_MEMBERSHIP_FEE"
        elif "joining" in low:
            fee_code = "JOINING_FEE"
        elif "forex" in low or "foreign" in low:
            fee_code = "FOREIGN_CURRENCY_MARKUP"
        chk = check_permissible_policy(
            account_id, "FEE_WAIVER", fee_policy_code=fee_code, requested_amount_paise=amt
        )
        actions.append({"tool": "check_permissible_policy", "result": chk})
        if not chk.get("permitted"):
            return f"{fee_code.replace('_', ' ').title()} waiver is not permissible: {chk.get('summary')}", actions
        logged = log_service_request(
            account_id, "FEE_WAIVER", message, fee_policy_code=fee_code, requested_amount_paise=amt
        )
        actions.append({"tool": "log_service_request", "result": logged})
        return (
            f"{fee_code.replace('_', ' ').title()} waiver checked ({chk.get('decision')}). "
            f"Logged SR {logged.get('service_request_id')} (Status: {logged.get('status')}, "
            f"Team: {chk.get('approval_team') or 'Auto-Resolved'}).",
            actions,
        )

    if "limit increase" in low or "increase limit" in low or "credit limit" in low:
        amt = _extract_inr_paise(message, default_paise=20000000)
        chk = check_permissible_policy(account_id, "LIMIT_INCREASE", requested_amount_paise=amt)
        actions.append({"tool": "check_permissible_policy", "result": chk})
        if not chk.get("permitted"):
            return f"Credit Limit Increase is not permissible: {chk.get('summary')}", actions
        logged = log_service_request(account_id, "LIMIT_INCREASE", message, requested_amount_paise=amt)
        actions.append({"tool": "log_service_request", "result": logged})
        return (
            f"Credit Limit Increase checked ({chk.get('decision')}). "
            f"Logged SR {logged.get('service_request_id')} ({logged.get('status')}).",
            actions,
        )

    if "supplementary" in low:
        chk = check_permissible_policy(account_id, "SUPPLEMENTARY_CARD")
        actions.append({"tool": "check_permissible_policy", "result": chk})
        if not chk.get("permitted"):
            return f"Supplementary Card is not permissible: {chk.get('summary')}", actions
        logged = log_service_request(account_id, "SUPPLEMENTARY_CARD", message)
        actions.append({"tool": "log_service_request", "result": logged})
        return (
            f"Supplementary Card request logged ({logged.get('service_request_id')}, "
            f"Status: {logged.get('status')}).",
            actions,
        )

    if "fraud" in low or "chargeback" in low or "dispute" in low or "complaint" in low:
        ccode = "FRAUD" if "fraud" in low else ("CHARGEBACK" if "chargeback" in low else "SERVICE_QUALITY")
        res = log_complaint_or_dispute(account_id, ccode, message)
        actions.append({"tool": "log_complaint_or_dispute", "result": res})
        if not res.get("ok"):
            return f"Could not log {ccode}: {res.get('message')}", actions
        return (
            f"Logged {ccode.replace('_', ' ').title()} complaint ({res.get('service_request_id')}, "
            f"Status: {res.get('status')}).",
            actions,
        )

    # Default: route to the best matching Core CMS Query
    qcode = "OUTSTANDING_BALANCE"
    if "due date" in low:
        qcode = "PAYMENT_DUE_DATE"
    elif "minimum" in low or "mad" in low:
        qcode = "MINIMUM_DUE"
    elif "bill" in low or "tad" in low or "total due" in low:
        qcode = "TOTAL_AMOUNT_DUE"
    elif "limit" in low:
        qcode = "AVAILABLE_LIMIT"
    elif "block" in low:
        qcode = "BLOCK_CODE_STATUS"
    elif "surplus" in low:
        qcode = "SURPLUS_BALANCE"
    elif "delinquen" in low or "dpd" in low or "overdue" in low:
        qcode = "DELINQUENCY_STATUS"
    elif "transaction" in low or "spend" in low:
        qcode = "RECENT_TRANSACTIONS"
    elif "card" in low:
        qcode = "CARD_STATUS"

    qres = answer_customer_query(account_id, qcode)
    actions.append({"tool": "answer_customer_query", "result": qres})
    return (
        f"[{qcode.replace('_', ' ').title()}] "
        f"{json.dumps(qres.get('result', {}), default=str)} "
        f"(Logged Query SR: {qres.get('service_request_id')})",
        actions,
    )


_ASKING = ("status", "did i", "have i", "what", "when", "why", "which", "show",
           "tell me", "am i", "do i", "is my", "was my", "how much", "history", "?")


def _status_query_code(low: str) -> str | None:
    """Questions that would otherwise fall into a request branch (settle, waive,
    promise, limit) or that no keyword covered."""
    asking = any(w in low for w in _ASKING)
    if ("did you call" in low or "you called" in low or "was this call" in low
            or "call from the bank" in low or "really the bank" in low):
        return "CALL_VERIFICATION"
    if "offer" in low and asking:
        return "PRE_APPROVED_OFFERS"
    if "waiv" in low and ("eligib" in low or "will my" in low or "how much more" in low
                          or "qualify" in low):
        return "FEE_WAIVER_ELIGIBILITY"
    if asking and "waiv" not in low and ("interest" in low or "finance charge" in low
                   or "late payment charge" in low or "late fee" in low):
        return "INTEREST_CHARGE_EXPLANATION"
    if asking and ("promise" in low or "ptp" in low):
        return "PROMISE_TO_PAY_STATUS"
    if asking and ("settlement" in low or "ots" in low.split()):
        return "SETTLEMENT_STATUS"
    if "limit" in low and ("history" in low or "changed" in low or "reduced" in low
                           or "went down" in low or "went up" in low):
        return "LIMIT_CHANGE_HISTORY"
    if "consent" in low:
        return "CONSENTS_ON_FILE"
    return None


def _gated_request(account_id: str, code: str, message: str, params: dict | None = None,
                   label: str | None = None) -> tuple[str, list[dict[str, Any]]]:
    actions: list[dict[str, Any]] = []
    label = label or code.replace("_", " ").title()
    chk = check_permissible_policy(account_id, code)
    actions.append({"tool": "check_permissible_policy", "result": chk})
    if chk.get("ok") and not chk.get("permitted") and chk.get("reason_code") != "POLICY_NOT_CONFIGURED":
        return f"{label} is not possible right now: {chk.get('summary')}", actions
    logged = log_service_request(account_id, code, message,
                                 parameters_json=json.dumps(params or {}))
    actions.append({"tool": "log_service_request", "result": logged})
    if not logged.get("ok"):
        return f"{label} could not be logged: {logged.get('message')}", actions
    payload = logged.get("response_payload") or {}
    done = logged.get("status") == "RESOLVED"
    return (f"{label}: request {logged.get('service_request_id')} "
            + ("completed. " + ", ".join(f"{k}={v}" for k, v in payload.items() if k != "executed")
               if done else f"sent for approval ({logged.get('status')}).")), actions


def _new_request_fallback(account_id: str, message: str, low: str):
    if "upgrade" in low:
        variant = re.search(r"\b(gold|platinum|select)\b", low)
        return _gated_request(account_id, "CARD_UPGRADE", message,
                              {"target_variant": variant.group(1).upper()} if variant else {},
                              "Card upgrade")
    if ("international" in low or "domestic" in low) and any(
            w in low for w in ("enable", "disable", "switch", "turn", "block", "allow", "activate", "stop")):
        scope = "INTERNATIONAL" if "international" in low else "DOMESTIC"
        enabled = not any(w in low for w in ("disable", "off", "block", "stop"))
        return _gated_request(account_id, "DOMESTIC_INTL_USAGE", message,
                              {"scope": scope, "enabled": enabled},
                              f"{scope.title()} usage {'on' if enabled else 'off'}")
    if "statement" in low and any(w in low for w in ("resend", "re-send", "again", "retrigger",
                                                     "didn't get", "did not get", "not received")):
        return _gated_request(account_id, "STATEMENT_RETRIGGER", message, {},
                              "Statement re-send")
    if "address" in low and any(w in low for w in ("change", "update", "new", "moved")):
        pin = re.search(r"\b(\d{6})\b", message)
        body = message.split(" to ", 1)[1] if " to " in message else ""
        parts = [p.strip() for p in re.sub(r"\b\d{6}\b", "", body).split(",") if p.strip()]
        if not (pin and len(parts) >= 3):
            return ("Please share the new address as: line 1, city, state and the 6-digit PIN code.",
                    [])
        params = {"line1": parts[0], "city": parts[-2], "state": parts[-1],
                  "pincode": pin.group(1), "address_type": "CORRESPONDENCE"}
        if len(parts) > 3:
            params["line2"] = ", ".join(parts[1:-2])
        return _gated_request(account_id, "ADDRESS_CHANGE", message, params, "Address update")
    return None


def _finalize_turn_sync(vs_id: str, reply_text: str) -> list[dict[str, Any]]:
    with session_scope() as db:
        vs = db.get(VoiceSession, vs_id)
        if vs:
            vs.summary = mask_text(reply_text)[:400]
            if not vs.outcome:
                vs.outcome = "RESOLVED"
        actions = list(
            db.scalars(
                select(VoiceAction)
                .where(VoiceAction.session_id == vs_id)
                .order_by(VoiceAction.acted_at.asc())
            )
        )
        return [
            {
                "voice_action_id": a.voice_action_id,
                "action_type": a.action_type,
                "reference_type": a.reference_type,
                "reference_id": a.reference_id,
                "description": a.description,
                "amount_paise": a.amount_paise,
            }
            for a in actions
        ]


def _append_voice_turn_sync(
    vs_id: str,
    speaker: str,
    text: str,
    *,
    voice_action_id: str | None = None,
) -> dict[str, Any]:
    """Persist one live utterance or tool event in order on VoiceTurn (masked)."""
    clean = (text or "").strip()
    if not clean:
        return {}
    with session_scope() as db:
        turn = ConversationStore(db).append_turn(
            vs_id, speaker.upper()[:12], clean, voice_action_id=voice_action_id)
        return {
            "turn_id": turn.turn_id,
            "sequence_no": turn.sequence_no,
            "speaker": turn.speaker,
            "text": turn.text,
            "voice_action_id": turn.voice_action_id,
        }


def _close_voice_session_sync(vs_id: str) -> None:
    with session_scope() as db:
        vs = db.get(VoiceSession, vs_id)
        if not vs:
            return
        if vs.session_status == "ACTIVE" or vs.ended_at is None:
            ConversationStore(db).close_session(vs_id)
        actions = list(
            db.scalars(
                select(VoiceAction)
                .where(VoiceAction.session_id == vs_id)
                .order_by(VoiceAction.acted_at.asc())
            )
        )
        if actions and not vs.summary:
            bits = [f"{a.action_type}:{a.reference_id or ''}" for a in actions[:5]]
            vs.summary = f"Live call completed with {len(actions)} agent action(s): {', '.join(bits)}"[:400]
        if not vs.outcome:
            vs.outcome = "ESCALATED" if vs.escalated else "RESOLVED"
        turns = list(
            db.scalars(
                select(VoiceTurn)
                .where(VoiceTurn.session_id == vs_id)
                .order_by(VoiceTurn.sequence_no.asc())
            )
        )
        from agents.session_eval import assess_session
        from cms.services.preferences import PreferenceService, detect_session_language

        assess_session(vs, actions, turns)
        detected_lang = detect_session_language(turns)
        if detected_lang:
            vs.language = detected_lang
        if vs.customer_id:
            PreferenceService(db).update_from_session_majority(vs.customer_id)


async def _set_session_state(adk_session, delta: dict[str, Any]) -> None:
    """Update an existing ADK session's state (read by the instruction provider)."""
    from google.adk.events import Event, EventActions

    try:
        await _SESSION_SERVICE.append_event(adk_session, Event(
            author="system", invocation_id=new("operation"),
            actions=EventActions(state_delta=delta)))
    except Exception:  # the reply still follows the customer's language by instruction
        logger.exception("could not update agent session state %s", delta)


def _record_turn_sync(vs_id: str, speaker: str, text: str,
                      agent_code: str | None = None) -> str | None:
    """Store one masked utterance. Tracing must never break a customer turn."""
    try:
        with session_scope() as db:
            return ConversationStore(db).append_turn(
                vs_id, speaker, text, agent_code=agent_code).turn_id
    except Exception:
        logger.exception("could not record %s turn for %s", speaker, vs_id)
        return None


def _record_tool_calls_sync(vs_id: str, agent_code: str, turn_id: str | None,
                            calls: list[dict[str, Any]]) -> None:
    """Store each tool call with its arguments (when the engine exposes them),
    result, outcome and latency. Failures are logged, never raised."""
    for call in calls:
        try:
            result = call.get("result")
            failed = isinstance(result, dict) and result.get("ok") is False
            with session_scope() as db:
                ConversationStore(db).record_tool_call(
                    vs_id, agent_code=agent_code, tool_name=call["tool"],
                    arguments=call.get("arguments"), result=result,
                    status="ERROR" if failed else "OK", turn_id=turn_id,
                    error_code=str(result.get("error"))[:48] if failed and result.get("error") else None,
                    latency_ms=call.get("latency_ms"),
                    operation_id=result.get("operation_id") if isinstance(result, dict) else None,
                    service_request_id=(result.get("service_request_id")
                                        if isinstance(result, dict) else None))
        except Exception:
            logger.exception("could not record tool call %s for %s", call.get("tool"), vs_id)


async def run_agent_turn(
    account_id: str,
    message: str,
    *,
    session_id: str | None = None,
    mode: str = "INBOUND",
    task_id: str | None = None,
    caller_verified: bool = False,
    language: str | None = None,
) -> dict[str, Any]:
    """Run one customer turn through the Google ADK multi-agent system (or local fallback).

    ``language`` forces a reply language; otherwise it follows the customer's
    message, the language already in use, then their saved preference.
    """
    mode_u = mode.upper()
    vs_id, agent_code = await asyncio.to_thread(
        _ensure_voice_session,
        account_id,
        session_id=session_id,
        mode=mode_u,
        channel="CHAT",
        task_id=task_id,
    )
    tok_sid = CURRENT_VOICE_SESSION_ID.set(vs_id)
    tok_agent = CURRENT_AGENT_CODE.set(agent_code)
    tok_ver = CURRENT_CALLER_VERIFIED.set(bool(caller_verified))
    tok_acc = CURRENT_ACCOUNT_ID.set(account_id)

    try:
        customer_turn_id = await asyncio.to_thread(_record_turn_sync, vs_id, "CUSTOMER", message)
        policy_brief = await asyncio.to_thread(build_program_policy_brief, account_id)
        task_brief = await asyncio.to_thread(build_outbound_task_brief, task_id) if task_id else ""
        from agents.collections_sim import FORCE_FALLBACK
        use_model = has_gemini_api_key() and not FORCE_FALLBACK.get()
        engine_used = "google_adk_gemini" if use_model else "adk_local_policy_router"
        tool_traces: list[dict[str, Any]] = []
        #: What gets stored: tool_traces plus arguments and latency. Kept apart so the
        #: /chat response shape does not change.
        recorded_calls: list[dict[str, Any]] = []
        reply_text = ""

        lang = await asyncio.to_thread(DEFAULT_GATEWAY.session_language, account_id, vs_id,
                                       message, language)
        check = await asyncio.to_thread(guardrails.begin_turn, account_id, vs_id, message, lang)
        tok_guard = CURRENT_TURN_GUARD.set(check.guard)
        if check.care_reply:
            # A high-severity care signal: no automation on this turn.
            engine_used = "care_handoff"
            reply_text = check.care_reply
        elif check.out_of_scope_reply:
            # Out-of-scope, off-topic, privacy-violating, or prompt-injection turn:
            # politely refuse without invoking any tools or mutating account state.
            engine_used = "out_of_scope_guard"
            reply_text = check.out_of_scope_reply
        elif use_model:
            agent = _build_agent(mode_u, live=False, task_id=task_id)
            runner = Runner(
                agent=agent,
                app_name=ADK_APP_NAME,
                session_service=_SESSION_SERVICE,
            )
            adk_session = await _SESSION_SERVICE.get_session(
                app_name=ADK_APP_NAME, user_id=account_id, session_id=vs_id
            )
            if not adk_session:
                await _SESSION_SERVICE.create_session(
                    app_name=ADK_APP_NAME,
                    user_id=account_id,
                    session_id=vs_id,
                    state={
                        "account_id": account_id,
                        "program_policy_brief": policy_brief,
                        "outbound_task_brief": task_brief,
                        "language": lang,
                    },
                )
            elif adk_session.state.get("language") != lang:
                await _set_session_state(adk_session, {"language": lang})
            from google.adk.agents.run_config import RunConfig

            content = types.Content(role="user", parts=[types.Part(text=message)])
            chunks: list[str] = []
            pending: dict[str, list[tuple[dict[str, Any], float]]] = {}
            async for event in runner.run_async(
                user_id=account_id,
                session_id=vs_id,
                new_message=content,
                run_config=RunConfig(max_llm_calls=12),
            ):
                if event.content and event.content.parts:
                    for part in event.content.parts:
                        if getattr(part, "text", None):
                            chunks.append(part.text)
                        if getattr(part, "function_call", None):
                            fc = part.function_call
                            pending.setdefault(fc.name, []).append(
                                (dict(fc.args or {}), time.monotonic()))
                        if getattr(part, "function_response", None):
                            fr = part.function_response
                            tool_traces.append({"tool": fr.name, "result": fr.response})
                            args, started = (pending.get(fr.name) or [({}, None)]).pop(0)
                            recorded_calls.append({
                                "tool": fr.name, "result": fr.response, "arguments": args,
                                "latency_ms": (int((time.monotonic() - started) * 1000)
                                               if started is not None else None)})
            reply_text = "\n".join(c for c in chunks if c).strip() or "Action completed."
        else:
            reply_text, tool_traces = await asyncio.to_thread(
                _local_policy_fallback, account_id, message, mode=mode_u, task_id=task_id
            )
            # The keyword router does not expose call arguments: stored as not captured.
            recorded_calls = [{"tool": t["tool"], "result": t.get("result"), "arguments": None}
                              for t in tool_traces]

        CURRENT_TURN_GUARD.reset(tok_guard)
        await asyncio.to_thread(_record_tool_calls_sync, vs_id, agent_code,
                                customer_turn_id, recorded_calls)
        await asyncio.to_thread(_record_turn_sync, vs_id, "AGENT", reply_text, agent_code)
        confidence = await asyncio.to_thread(guardrails.end_turn, vs_id, check, tool_traces)
        logged_actions = await asyncio.to_thread(_finalize_turn_sync, vs_id, reply_text)

        return {
            "session_id": vs_id,
            "mode": mode_u,
            "engine": engine_used,
            "reply": reply_text,
            "tool_traces": tool_traces,
            "logged_actions": logged_actions,
            "confidence": confidence,
            "language": lang,
        }
    finally:
        CURRENT_TURN_GUARD.set(None)
        CURRENT_VOICE_SESSION_ID.reset(tok_sid)
        CURRENT_AGENT_CODE.reset(tok_agent)
        CURRENT_CALLER_VERIFIED.reset(tok_ver)
        CURRENT_ACCOUNT_ID.reset(tok_acc)


def _live_kickoff(mode: str, vs_id: str, kba: bool) -> str:
    """The first instruction of a live call: inbound answers, outbound places the call."""
    if mode == "INBOUND":
        return ("The call has just connected. Immediately greet the caller warmly in one short sentence "
                "and ask the pre-selected first security question from your instructions right away."
                if kba else
                "The call has just connected. Immediately greet the caller warmly in one short sentence "
                "and ask how you can help.")
    with session_scope() as db:
        spoken = db.scalar(select(func.count()).select_from(VoiceTurn).where(
            VoiceTurn.session_id == vs_id, VoiceTurn.speaker.in_(("CUSTOMER", "AGENT"))))
    if spoken:
        return ("This outbound call continues by voice from here. Do not greet or introduce yourself again "
                "and do not repeat completed stages: continue the conversation from the last thing said, "
                "following your instructions.")
    return ("You are placing this outbound call and the customer has just answered. Open the call exactly "
            "as your opening stage says: introduce yourself and the bank, say the call is recorded, and "
            "confirm you are speaking with the customer before sharing any details.")


async def run_live_voice_session(
    websocket: WebSocket,
    account_id: str,
    *,
    session_id: str | None = None,
    mode: str = "INBOUND",
    task_id: str | None = None,
    caller_verified: bool = False,
    caller_phone: str | None = None,
    caller_name: str | None = None,
    language: str | None = None,
) -> None:
    """Phase 2: Real-time bidirectional voice bridge using Google ADK + Gemini Live API.

    The call opens in ``language`` if given, else the customer's saved preference.
    """
    await websocket.accept()
    mode_u = mode.upper()
    vs_id, agent_code = await asyncio.to_thread(
        _ensure_voice_session,
        account_id,
        session_id=session_id,
        mode=mode_u,
        channel="VOICE",
        task_id=task_id,
    )
    tok_sid = CURRENT_VOICE_SESSION_ID.set(vs_id)
    tok_agent = CURRENT_AGENT_CODE.set(agent_code)
    tok_ver = CURRENT_CALLER_VERIFIED.set(bool(caller_verified))
    tok_kba = CURRENT_LIVE_KBA_REQUIRED.set(not bool(caller_verified))
    tok_acc = CURRENT_ACCOUNT_ID.set(account_id)
    from cms.domain import languages as _languages

    lang = await asyncio.to_thread(DEFAULT_GATEWAY.session_language, account_id, vs_id,
                                   None, language)
    speech = _languages.get(lang)

    try:
        if not has_gemini_api_key():
            await websocket.send_json({
                "type": "session",
                "session_id": vs_id,
                "account_id": account_id,
                "caller_phone": caller_phone,
                "caller_name": caller_name,
                "kba_required": not bool(caller_verified),
                "language": lang,
                "engine": "local_fallback",
                "notice": "Set GEMINI_API_KEY in .env to enable native Gemini Live audio streaming. Text messages over WebSocket still execute live CMS tools.",
            })
            while True:
                raw = await websocket.receive_json()
                if raw.get("type") == "close":
                    break
                if raw.get("type") == "text" and raw.get("text"):
                    res = await run_agent_turn(
                        account_id,
                        raw["text"],
                        session_id=vs_id,
                        mode=mode_u,
                        task_id=task_id,
                        caller_verified=caller_verified,
                        language=language,
                    )
                    await websocket.send_json({"type": "text", "text": res["reply"]})
                    for tr in res["tool_traces"]:
                        await websocket.send_json({"type": "tool", "name": tr["tool"], "result": tr["result"]})
            return

        await websocket.send_json({
            "type": "session",
            "session_id": vs_id,
            "account_id": account_id,
            "caller_phone": caller_phone,
            "caller_name": caller_name,
            "kba_required": not bool(caller_verified),
            "language": lang,
            "speech_code": speech.speech_code,
            "engine": "gemini_live",
            "model": ADK_LIVE_MODEL,
        })
        agent = _build_agent(mode_u, live=True, task_id=task_id)
        runner = Runner(agent=agent, app_name=ADK_APP_NAME, session_service=_SESSION_SERVICE)

        def _preselect_kba():
            from agents.tools import init_kba_session

            return init_kba_session(
                vs_id,
                account_id,
                required=not bool(caller_verified),
                verified=bool(caller_verified),
            )

        policy_brief, task_brief, init_kba = await asyncio.gather(
            asyncio.to_thread(build_program_policy_brief, account_id),
            asyncio.to_thread(build_outbound_task_brief, task_id) if task_id else asyncio.sleep(0, result=""),
            asyncio.to_thread(_preselect_kba),
        )
        from agents.config import (
            build_live_speech_config,
            choose_voice_persona,
            persona_instruction_block,
        )
        persona = choose_voice_persona()
        gender_word = "feminine" if persona.gender == "FEMALE" else "masculine"
        live_state = {
            "account_id": account_id,
            "program_policy_brief": policy_brief,
            "outbound_task_brief": task_brief,
            "is_live_voice": True,
            "language": lang,
            "initial_kba_question": init_kba,
            # The inbound persona block scripts a "thank you for calling" greeting, which an
            # outbound agent placing the call must not use.
            "voice_persona_brief": persona_instruction_block(persona) if mode_u == "INBOUND" else "",
        }
        # A call that began as typed turns already has an agent session under this id:
        # continue it by voice instead of failing to create it again.
        existing = await _SESSION_SERVICE.get_session(
            app_name=ADK_APP_NAME, user_id=account_id, session_id=vs_id)
        if existing:
            await _set_session_state(existing, live_state)
        else:
            await _SESSION_SERVICE.create_session(
                app_name=ADK_APP_NAME, user_id=account_id, session_id=vs_id, state=live_state)
        active_queue: list[LiveRequestQueue] = [LiveRequestQueue()]
        # Proactively trigger an instant opening line so the other party hears the agent immediately
        # without waiting for VAD silence or an extra tool round-trip.
        if mode_u == "INBOUND":
            opening = (
                f"The call has just connected. Immediately open with your name FIRST: "
                f"'Hello, I'm {persona.name}, thank you for calling Sunrise Bank, how may I assist you?' "
                f"(or its exact {gender_word} equivalent in the caller's language; NEVER say 'from Unhold') "
                "and ask the pre-selected first security question from your instructions right away."
                if init_kba
                else f"The call has just connected. Immediately open with your name FIRST: "
                f"'Hello, I'm {persona.name}, thank you for calling Sunrise Bank, how may I assist you?' "
                f"(or its exact {gender_word} equivalent in the caller's language; NEVER say 'from Unhold')."
            )
        else:
            opening = (_live_kickoff(mode_u, vs_id, bool(init_kba))
                       + f" Your name on this call is {persona.name}.")
        kickoff = opening + (
            f" Open in {speech.label} using {gender_word} first-person grammar, keep a strictly Indian "
            "accent in every language (including if switching back to English), and immediately adapt "
            "to whatever language the caller speaks or requests."
        )
        active_queue[0].send_content(types.Content(role="user", parts=[types.Part(text=kickoff)]))

        def _make_live_run_config(handle: str | None = None) -> RunConfig:
            return RunConfig(
                streaming_mode=StreamingMode.BIDI,
                response_modalities=["AUDIO"],
                speech_config=build_live_speech_config(
                    speech.speech_code, voice_name=persona.voice_name
                ),
                session_resumption=types.SessionResumptionConfig(handle=handle),
                context_window_compression=types.ContextWindowCompressionConfig(
                    sliding_window=types.SlidingWindow()
                ),
                input_audio_transcription=types.AudioTranscriptionConfig(),
                output_audio_transcription=types.AudioTranscriptionConfig(),
            )

        from agents.audio_recorder import CallAudioRecorder, parse_pcm_rate
        import logging
        import time

        log = logging.getLogger(__name__)
        recorder = CallAudioRecorder(vs_id)
        ws_lock = asyncio.Lock()
        client_closed = False

        # Non-blocking ordered DB turn writer so SQLite never stalls Gemini Live audio reads.
        turn_queue: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue()

        async def _turn_writer() -> None:
            while True:
                item = await turn_queue.get()
                if item is None:
                    break
                speaker, txt = item
                try:
                    await asyncio.to_thread(_append_voice_turn_sync, vs_id, speaker, txt)
                except Exception as db_exc:
                    log.warning("voice turn write skipped on %s: %s", vs_id, db_exc)

        writer_task = asyncio.create_task(_turn_writer())

        def _safe_turn(speaker: str, txt: str) -> None:
            if txt and txt.strip():
                turn_queue.put_nowait((speaker, txt))

        async def _ws_send(payload: dict[str, Any]) -> bool:
            nonlocal client_closed
            try:
                async with ws_lock:
                    await websocket.send_json(payload)
                return True
            except Exception:
                client_closed = True
                return False

        async def _upstream():
            nonlocal client_closed
            try:
                while not client_closed:
                    msg = await websocket.receive_json()
                    mtype = msg.get("type")
                    if mtype == "ping":
                        await _ws_send({"type": "pong"})
                        continue
                    if mtype == "close":
                        client_closed = True
                        active_queue[0].close()
                        break
                    if mtype == "audio" and msg.get("data"):
                        pcm = base64.b64decode(msg["data"])
                        recorder.append_pcm16(pcm, sample_rate=16000, track="caller")
                        active_queue[0].send_realtime(
                            types.Blob(data=pcm, mime_type="audio/pcm;rate=16000")
                        )
                    elif mtype == "text" and msg.get("text"):
                        user_txt = str(msg["text"]).strip()
                        if user_txt:
                            _safe_turn("CUSTOMER", user_txt)
                            active_queue[0].send_content(
                                types.Content(role="user", parts=[types.Part(text=user_txt)])
                            )
            except WebSocketDisconnect:
                client_closed = True
                active_queue[0].close()
            except Exception as up_exc:
                log.warning("Live voice upstream closed on %s: %s", vs_id, up_exc)
                client_closed = True
                active_queue[0].close()

        async def _downstream():
            nonlocal client_closed
            resumption_handle: str | None = None
            consecutive_failures = 0
            max_outer_reconnects = 6
            needs_reconnected_notice = False
            agent_hangup_requested = False
            customer_turns = 0
            last_agent_turn_text = ""

            _FAREWELL_PHRASES = (
                "have a great day",
                "have a wonderful day",
                "have a good day",
                "have a nice day",
                "goodbye",
                "take care",
                "आपका दिन शुभ हो",
                "शुभ दिन",
                "अलविदा",
                "कॉल करने के लिए धन्यवाद",
            )

            def _is_closing_farewell(txt: str) -> bool:
                if customer_turns < 1 or not txt:
                    return False
                low = txt.lower()
                # Ignore anything that still asks a follow-up question
                if "?" in low or "anything else" in low or "और कोई सहायता" in low or "और कुछ" in low:
                    return False
                return any(p in low for p in _FAREWELL_PHRASES)

            while not client_closed:
                in_buf: list[str] = []
                out_buf: list[str] = []
                attempt_started = time.monotonic()
                run_config = _make_live_run_config(resumption_handle)
                stream_error: Exception | None = None
                try:
                    async for event in runner.run_live(
                        user_id=account_id,
                        session_id=vs_id,
                        live_request_queue=active_queue[0],
                        run_config=run_config,
                    ):
                        if client_closed:
                            break
                        if needs_reconnected_notice:
                            needs_reconnected_notice = False
                            await _ws_send({"type": "reconnected"})
                        if time.monotonic() - attempt_started > 15.0:
                            consecutive_failures = 0

                        # Track latest Gemini Live session resumption handle
                        res_upd = getattr(event, "live_session_resumption_update", None)
                        if res_upd and getattr(res_upd, "new_handle", None):
                            resumption_handle = res_upd.new_handle

                        # Capture native input/output speech transcriptions from Gemini Live API
                        in_tr = getattr(event, "input_transcription", None)
                        if in_tr and getattr(in_tr, "text", None):
                            finished_in = bool(getattr(in_tr, "finished", False))
                            if finished_in and in_buf and in_tr.text.strip() == "".join(in_buf).strip():
                                pass
                            else:
                                in_buf.append(in_tr.text)
                                if not await _ws_send({
                                    "type": "input_transcript",
                                    "text": in_tr.text,
                                    "finished": finished_in,
                                }):
                                    break
                            if finished_in:
                                full_in = "".join(in_buf).strip()
                                in_buf.clear()
                                if full_in:
                                    customer_turns += 1
                                    _safe_turn("CUSTOMER", full_in)

                        out_tr = getattr(event, "output_transcription", None)
                        if out_tr and getattr(out_tr, "text", None):
                            finished_out = bool(getattr(out_tr, "finished", False))
                            if finished_out and out_buf and out_tr.text.strip() == "".join(out_buf).strip():
                                if not await _ws_send({
                                    "type": "output_transcript",
                                    "text": "",
                                    "finished": True,
                                }):
                                    break
                            else:
                                out_buf.append(out_tr.text)
                                if not await _ws_send({
                                    "type": "output_transcript",
                                    "text": out_tr.text,
                                    "finished": finished_out,
                                }):
                                    break
                            if finished_out:
                                full_out = "".join(out_buf).strip()
                                out_buf.clear()
                                if full_out:
                                    last_agent_turn_text = full_out
                                    _safe_turn("AGENT", full_out)

                        if getattr(event, "interrupted", False):
                            if not await _ws_send({"type": "interrupted"}):
                                break

                        if event.content and event.content.parts:
                            for part in event.content.parts:
                                if getattr(part, "inline_data", None) and part.inline_data.data:
                                    mime = part.inline_data.mime_type or "audio/pcm;rate=24000"
                                    recorder.append_pcm16(
                                        part.inline_data.data,
                                        sample_rate=parse_pcm_rate(mime, 24000),
                                        track="agent",
                                    )
                                    if not await _ws_send({
                                        "type": "audio",
                                        "data": base64.b64encode(part.inline_data.data).decode("ascii"),
                                        "mime_type": mime,
                                    }):
                                        break
                                if getattr(part, "text", None):
                                    if not await _ws_send({"type": "text", "text": part.text}):
                                        break
                                    _safe_turn("AGENT", part.text)
                                if getattr(part, "function_response", None):
                                    fr = part.function_response
                                    resp_obj = fr.response if isinstance(fr.response, dict) else {"result": fr.response}
                                    sr_id = resp_obj.get("service_request_id")
                                    sr_alias = resp_obj.get("sr_alias") or (f"SR-{resp_obj['request_number']}" if resp_obj.get("request_number") else sr_id)
                                    if not await _ws_send({
                                        "type": "tool",
                                        "name": fr.name,
                                        "result": resp_obj,
                                        "service_request_id": sr_id,
                                        "sr_alias": sr_alias,
                                        "request_number": resp_obj.get("request_number"),
                                    }):
                                        break
                                    summary_txt = f"[TOOL {fr.name}]" + (f" created {sr_alias}" if sr_alias else "")
                                    _safe_turn("SYSTEM", summary_txt)
                                    await asyncio.to_thread(_record_tool_calls_sync, vs_id, agent_code, None,
                                                            [{"tool": fr.name, "result": resp_obj, "arguments": None}])
                                    if fr.name == "end_voice_call" and resp_obj.get("ok"):
                                        agent_hangup_requested = True

                        if getattr(event, "turn_complete", False):
                            if in_buf:
                                full_in = "".join(in_buf).strip()
                                in_buf.clear()
                                if full_in:
                                    customer_turns += 1
                                    _safe_turn("CUSTOMER", full_in)
                            if out_buf:
                                full_out = "".join(out_buf).strip()
                                out_buf.clear()
                                if full_out:
                                    last_agent_turn_text = full_out
                                    _safe_turn("AGENT", full_out)
                            if not await _ws_send({"type": "turn_complete"}):
                                break
                            if agent_hangup_requested or _is_closing_farewell(last_agent_turn_text):
                                await _ws_send({"type": "agent_hangup", "reason": "COMPLETED"})
                                # Brief pause so final audio frames flush cleanly before closing
                                await asyncio.sleep(1.5)
                                client_closed = True
                                active_queue[0].close()
                                break
                            last_agent_turn_text = ""
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    stream_error = exc
                    log.warning("Live voice downstream error on %s: %s: %s", vs_id, type(exc).__name__, exc)

                # Flush any buffered transcript fragments before deciding whether to reconnect
                if in_buf:
                    _safe_turn("CUSTOMER", "".join(in_buf).strip())
                    in_buf.clear()
                if out_buf:
                    _safe_turn("AGENT", "".join(out_buf).strip())
                    out_buf.clear()

                if client_closed:
                    break

                # Gemini Live stream ended or errored while the caller is still connected -> auto-reconnect!
                consecutive_failures += 1
                reason = f"{type(stream_error).__name__}: {stream_error}" if stream_error else "stream_ended_by_upstream"
                log.warning(
                    "Live voice stream interrupted on %s (%s) — reconnect attempt %d/%d (has_handle=%s)",
                    vs_id, reason, consecutive_failures, max_outer_reconnects, bool(resumption_handle),
                )
                if consecutive_failures > max_outer_reconnects:
                    err_msg = f"Live voice stream interrupted after {max_outer_reconnects} reconnects: {reason}"
                    _safe_turn("SYSTEM", f"[CALL_ERROR] {err_msg}")
                    await _ws_send({
                        "type": "error",
                        "code": type(stream_error).__name__ if stream_error else "STREAM_ENDED",
                        "message": err_msg,
                    })
                    break

                # Swap to a fresh LiveRequestQueue so _upstream streams seamlessly into the resumed session
                old_q = active_queue[0]
                active_queue[0] = LiveRequestQueue()
                try:
                    old_q.close()
                except Exception:
                    pass
                needs_reconnected_notice = True
                await _ws_send({
                    "type": "reconnecting",
                    "attempt": consecutive_failures,
                    "max_attempts": max_outer_reconnects,
                })
                await asyncio.sleep(min(0.3 * (2 ** (consecutive_failures - 1)), 2.5))

        up_task = asyncio.create_task(_upstream())
        down_task = asyncio.create_task(_downstream())
        try:
            done, pending = await asyncio.wait(
                {up_task, down_task}, return_when=asyncio.FIRST_COMPLETED
            )
            client_closed = True
            active_queue[0].close()
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        finally:
            client_closed = True
            active_queue[0].close()
            turn_queue.put_nowait(None)
            try:
                await asyncio.wait_for(writer_task, timeout=5.0)
            except Exception:
                writer_task.cancel()
    except WebSocketDisconnect:
        pass
    finally:
        if "recorder" in locals():
            await asyncio.to_thread(recorder.finalize)
        await asyncio.to_thread(_close_voice_session_sync, vs_id)
        _clear_kba_state(vs_id)
        CURRENT_VOICE_SESSION_ID.reset(tok_sid)
        CURRENT_AGENT_CODE.reset(tok_agent)
        CURRENT_CALLER_VERIFIED.reset(tok_ver)
        CURRENT_LIVE_KBA_REQUIRED.reset(tok_kba)
        CURRENT_ACCOUNT_ID.reset(tok_acc)
