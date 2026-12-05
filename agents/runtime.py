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
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from google.adk.agents import LiveRequestQueue
from google.adk.agents.run_config import RunConfig, StreamingMode
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from sqlalchemy import select

from agents.config import ADK_APP_NAME, ADK_LIVE_MODEL, ADK_TEXT_MODEL, has_gemini_api_key
from agents.inbound import build_inbound_root_agent
from agents.instructions import build_outbound_task_brief, build_program_policy_brief
from agents.outbound import (build_collections_ots_agent, build_dispute_form_agent,
                             build_pre_due_reminder_agent, build_surplus_refund_agent)
from agents.tools import (
    CURRENT_AGENT_CODE,
    CURRENT_ACCOUNT_ID,
    CURRENT_TURN_ID,
    CURRENT_CALLER_VERIFIED,
    CURRENT_VOICE_SESSION_ID,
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
from cms.models import Account, OutboundCampaignTask, VoiceAction, VoiceAgent, VoiceSession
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
        "Unstop Inbound ADK Coordinator",
        "Multi-agent inbound coordinator (Query, Request & Policy Gate, Dispute Specialists)",
        ["QUERY", "FEE_WAIVER", "LIMIT_INCREASE", "CARD_BLOCK", "CHARGEBACK", "FRAUD"],
    ),
    "PRE_DUE_REMINDER": (
        "outbound.predue",
        "Unstop Pre-Due Reminder Agent",
        "Outbound payment reminder & Promise-to-Pay agent triggered N days before due date",
        ["PRE_DUE_REMINDER", "PTP_CAPTURE", "BILL_QUERY"],
    ),
    "COLLECTIONS_OTS": (
        "outbound.collections",
        "Unstop Collections & OTS Agent",
        "Bucket-driven delinquency collections & policy-gated One-Time Settlement agent",
        ["COLLECTIONS", "PTP_CAPTURE", "ONE_TIME_SETTLEMENT"],
    ),
    "SURPLUS_REFUND": (
        "outbound.surplus",
        "Unstop Surplus Refund Agent",
        "Outbound agent capturing beneficiary bank details when a surplus ages past the threshold",
        ["SURPLUS_REFUND", "BENEFICIARY_CAPTURE", "SURPLUS_WITHDRAWAL"],
    ),
    "DISPUTE_FORM": (
        "outbound.dispute",
        "Unstop Dispute Form Agent",
        "Outbound agent completing the dispute form after a dispute is raised",
        ["DISPUTE_FORM", "CHARGEBACK", "UNRECOGNISED_AUTHORISATION"],
    ),
}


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
            languages=["en-IN", "hi-IN"],
            handled_intents=intents,
            agent_status="ACTIVE",
        )
        db.add(agent)
        db.flush()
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


def _build_agent(mode: str, *, live: bool = False):
    mdl = ADK_LIVE_MODEL if live else ADK_TEXT_MODEL
    if mode == "PRE_DUE_REMINDER":
        return build_pre_due_reminder_agent(model=mdl)
    if mode == "COLLECTIONS_OTS":
        return build_collections_ots_agent(model=mdl)
    if mode == "SURPLUS_REFUND":
        return build_surplus_refund_agent(model=mdl)
    if mode == "DISPUTE_FORM":
        return build_dispute_form_agent(model=mdl)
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

    if mode == "SURPLUS_REFUND":
        return _surplus_fallback(message, task_id)
    if mode == "DISPUTE_FORM":
        return _dispute_fallback(message, task_id)

    if "escalat" in low or "supervisor" in low or "human" in low:
        res = escalate_to_human_agent(message)
        actions.append({"tool": "escalate_to_human_agent", "result": res})
        return "I have escalated your session to a human specialist right away.", actions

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


def _close_voice_session_sync(vs_id: str) -> None:
    with session_scope() as db:
        vs = db.get(VoiceSession, vs_id)
        if vs and vs.session_status == "ACTIVE":
            ConversationStore(db).close_session(vs_id)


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


async def run_agent_turn(
    account_id: str,
    message: str,
    *,
    session_id: str | None = None,
    mode: str = "INBOUND",
    task_id: str | None = None,
    caller_verified: bool = False,
) -> dict[str, Any]:
    """Run one customer turn through the Google ADK multi-agent system (or local fallback)."""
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

    tok_turn = None
    try:
        customer_turn_id = await asyncio.to_thread(_record_turn_sync, vs_id, "CUSTOMER", message)
        # Tool calls in this turn are traced (and de-duplicated) against this turn.
        tok_turn = CURRENT_TURN_ID.set(customer_turn_id)
        policy_brief = await asyncio.to_thread(build_program_policy_brief, account_id)
        task_brief = await asyncio.to_thread(build_outbound_task_brief, task_id) if task_id else ""
        engine_used = "google_adk_gemini" if has_gemini_api_key() else "adk_local_policy_router"
        tool_traces: list[dict[str, Any]] = []
        reply_text = ""

        if has_gemini_api_key():
            agent = _build_agent(mode_u, live=False)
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
                    },
                )
            from google.adk.agents.run_config import RunConfig

            content = types.Content(role="user", parts=[types.Part(text=message)])
            chunks: list[str] = []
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
                        if getattr(part, "function_response", None):
                            fr = part.function_response
                            tool_traces.append({"tool": fr.name, "result": fr.response})
            reply_text = "\n".join(c for c in chunks if c).strip() or "Action completed."
        else:
            reply_text, tool_traces = await asyncio.to_thread(
                _local_policy_fallback, account_id, message, mode=mode_u, task_id=task_id
            )

        # Tool calls were traced by the tool checkpoint (agents.tools.registry).
        await asyncio.to_thread(_record_turn_sync, vs_id, "AGENT", reply_text, agent_code)
        logged_actions = await asyncio.to_thread(_finalize_turn_sync, vs_id, reply_text)

        return {
            "session_id": vs_id,
            "mode": mode_u,
            "engine": engine_used,
            "reply": reply_text,
            "tool_traces": tool_traces,
            "logged_actions": logged_actions,
        }
    finally:
        if tok_turn is not None:
            CURRENT_TURN_ID.reset(tok_turn)
        CURRENT_VOICE_SESSION_ID.reset(tok_sid)
        CURRENT_AGENT_CODE.reset(tok_agent)
        CURRENT_CALLER_VERIFIED.reset(tok_ver)
        CURRENT_ACCOUNT_ID.reset(tok_acc)


async def run_live_voice_session(
    websocket: WebSocket,
    account_id: str,
    *,
    session_id: str | None = None,
    mode: str = "INBOUND",
    task_id: str | None = None,
    caller_verified: bool = False,
) -> None:
    """Phase 2: Real-time bidirectional voice bridge using Google ADK + Gemini Live API."""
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
    tok_acc = CURRENT_ACCOUNT_ID.set(account_id)

    try:
        if not has_gemini_api_key():
            await websocket.send_json({
                "type": "session",
                "session_id": vs_id,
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
                    )
                    await websocket.send_json({"type": "text", "text": res["reply"]})
                    for tr in res["tool_traces"]:
                        await websocket.send_json({"type": "tool", "name": tr["tool"], "result": tr["result"]})
            return

        await websocket.send_json({
            "type": "session",
            "session_id": vs_id,
            "engine": "gemini_live",
            "model": ADK_LIVE_MODEL,
        })
        agent = _build_agent(mode_u, live=True)
        runner = Runner(agent=agent, app_name=ADK_APP_NAME, session_service=_SESSION_SERVICE)
        policy_brief = await asyncio.to_thread(build_program_policy_brief, account_id)
        task_brief = await asyncio.to_thread(build_outbound_task_brief, task_id) if task_id else ""
        await _SESSION_SERVICE.create_session(
            app_name=ADK_APP_NAME,
            user_id=account_id,
            session_id=vs_id,
            state={
                "account_id": account_id,
                "program_policy_brief": policy_brief,
                "outbound_task_brief": task_brief,
            },
        )
        queue = LiveRequestQueue()
        run_config = RunConfig(
            streaming_mode=StreamingMode.BIDI,
            response_modalities=["AUDIO"],
        )

        async def _upstream():
            try:
                while True:
                    msg = await websocket.receive_json()
                    mtype = msg.get("type")
                    if mtype == "close":
                        queue.close()
                        break
                    if mtype == "audio" and msg.get("data"):
                        pcm = base64.b64decode(msg["data"])
                        queue.send_realtime(types.Blob(data=pcm, mime_type="audio/pcm;rate=16000"))
                    elif mtype == "text" and msg.get("text"):
                        queue.send_content(
                            types.Content(role="user", parts=[types.Part(text=msg["text"])])
                        )
            except WebSocketDisconnect:
                queue.close()

        async def _downstream():
            async for event in runner.run_live(
                user_id=account_id,
                session_id=vs_id,
                live_request_queue=queue,
                run_config=run_config,
            ):
                if event.content and event.content.parts:
                    for part in event.content.parts:
                        if getattr(part, "inline_data", None) and part.inline_data.data:
                            await websocket.send_json({
                                "type": "audio",
                                "data": base64.b64encode(part.inline_data.data).decode("ascii"),
                                "mime_type": part.inline_data.mime_type or "audio/pcm;rate=24000",
                            })
                        if getattr(part, "text", None):
                            await websocket.send_json({"type": "text", "text": part.text})
                        if getattr(part, "function_response", None):
                            fr = part.function_response
                            await websocket.send_json({
                                "type": "tool",
                                "name": fr.name,
                                "result": fr.response,
                            })

        up_task = asyncio.create_task(_upstream())
        down_task = asyncio.create_task(_downstream())
        try:
            done, pending = await asyncio.wait(
                {up_task, down_task}, return_when=asyncio.FIRST_COMPLETED
            )
            queue.close()
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        finally:
            queue.close()
    except WebSocketDisconnect:
        pass
    finally:
        await asyncio.to_thread(_close_voice_session_sync, vs_id)
        CURRENT_VOICE_SESSION_ID.reset(tok_sid)
        CURRENT_AGENT_CODE.reset(tok_agent)
        CURRENT_CALLER_VERIFIED.reset(tok_ver)
        CURRENT_ACCOUNT_ID.reset(tok_acc)
