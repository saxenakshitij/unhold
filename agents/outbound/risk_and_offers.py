"""Outbound agents for fraud alerts, card activation and offer calls.

Each has an ADK builder and a deterministic fallback used when no Gemini key is
configured; both call the same tools, so the footprint is identical.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from google.adk.agents import LlmAgent

from agents.config import ADK_TEXT_MODEL
from agents.instructions import make_dynamic_instruction
from agents.tools import (
    accept_offer,
    activate_card_on_call,
    answer_customer_query,
    confirm_transaction_genuine,
    decline_offer,
    escalate_to_human_agent,
    flag_customer_vulnerability,
    get_account_overview,
    report_transaction_fraud,
)

AGENT_META = {
    "FRAUD_ALERT": (
        "outbound.fraud", "Unhold Unusual Spend Agent",
        "Outbound agent confirming purchases that are out of character for the customer",
        ["FRAUD_ALERT", "CARD_BLOCK", "FRAUD"],
    ),
    "CARD_ACTIVATION": (
        "outbound.activation", "Unhold Card Activation Agent",
        "Outbound agent helping customers activate a card that was issued but not used",
        ["CARD_ACTIVATION"],
    ),
    "OFFER_INTIMATION": (
        "outbound.offers", "Unhold Offers Agent",
        "Outbound agent telling customers about pre-approved offers and booking accepted ones",
        ["OFFER_INTIMATION", "LIMIT_INCREASE", "LOAN_CONVERSION", "PERSONAL_LOAN"],
    ),
}


def build_fraud_alert_agent(*, model: str | None = None) -> LlmAgent:
    return LlmAgent(
        name="fraud_alert_agent", model=model or ADK_TEXT_MODEL,
        description="Outbound agent confirming an out-of-character transaction.",
        instruction=make_dynamic_instruction(
            "You are Unhold's Outbound Unusual Spend Agent.\n"
            "1. Read out the merchant, amount and time of the flagged transaction from the task "
            "context and ask whether the customer made it.\n"
            "2. Never ask for a PIN, CVV, OTP, password or full card number.\n"
            "3. If they made it, call `confirm_transaction_genuine` with the task_id.\n"
            "4. If they did not, call `report_transaction_fraud` with the task_id and what they "
            "said; tell them the card is blocked for good and quote the complaint number.\n"
            "5. If they are unsure, do not guess: escalate to a human agent.\n"
            "6. Follow the CAMPAIGN_FRAUD_ALERT policy instructions below."),
        tools=[get_account_overview, confirm_transaction_genuine, report_transaction_fraud,
               escalate_to_human_agent])


def build_card_activation_agent(*, model: str | None = None) -> LlmAgent:
    return LlmAgent(
        name="card_activation_agent", model=model or ADK_TEXT_MODEL,
        description="Outbound agent activating a card that was issued but not activated.",
        instruction=make_dynamic_instruction(
            "You are Unhold's Outbound Card Activation Agent.\n"
            "1. Ask whether the customer has received the card ending in the digits in the task "
            "context.\n"
            "2. If they have it and want to use it, call `activate_card_on_call` with the "
            "task_id and confirm it is ready to use.\n"
            "3. If it has not arrived or they do not want it, do not activate it; say a team "
            "member will follow up.\n"
            "4. Follow the CAMPAIGN_CARD_ACTIVATION policy instructions below."),
        tools=[get_account_overview, answer_customer_query, activate_card_on_call,
               flag_customer_vulnerability, escalate_to_human_agent])


def build_offer_agent(*, model: str | None = None) -> LlmAgent:
    return LlmAgent(
        name="offer_agent", model=model or ADK_TEXT_MODEL,
        description="Outbound agent explaining a pre-approved offer and booking it on a yes.",
        instruction=make_dynamic_instruction(
            "You are Unhold's Outbound Offers Agent.\n"
            "1. Explain the offer in the task context in one or two sentences: what it is, the "
            "amount, the rate or tenure if any, and until when it is open.\n"
            "2. Call `accept_offer` only after a clear yes. For EMI offers ask which of the "
            "offered tenures they want and pass it.\n"
            "3. If they say no or not now, call `decline_offer` with their reason and end "
            "politely. Do not push.\n"
            "4. Follow the CAMPAIGN_OFFER_INTIMATION policy instructions below."),
        tools=[get_account_overview, answer_customer_query, accept_offer, decline_offer,
               flag_customer_vulnerability, escalate_to_human_agent])


BUILDERS: dict[str, Callable[..., LlmAgent]] = {
    "FRAUD_ALERT": build_fraud_alert_agent,
    "CARD_ACTIVATION": build_card_activation_agent,
    "OFFER_INTIMATION": build_offer_agent,
}

# ---- deterministic fallbacks -------------------------------------------------
_NO = ("not me", "didn't make", "did not make", "don't recognise", "dont recognise",
       "do not recognise", "fraud", "never made", "wasn't me", "was not me", "unauthori")
_YES = ("yes", "yeah", "i made", "it was me", "that was me", "i did", "genuine", "correct",
        "sure", "okay", "ok", "go ahead", "please do", "i want", "accept", "interested")
_DECLINE = ("no thanks", "no thank", "not interested", "don't want", "dont want",
            "do not want", "not now", "decline", "no,", "nope")


def _has(text: str, words) -> bool:
    return any(w in text for w in words)


def fraud_fallback(message: str, task_id: str | None) -> tuple[str, list[dict[str, Any]]]:
    low = message.lower()
    if not task_id:
        return "This call needs a fraud alert task.", []
    if _has(low, _NO):
        res = report_transaction_fraud(task_id, message[:400])
        acts = [{"tool": "report_transaction_fraud", "result": res}]
        if not res.get("ok"):
            return f"I couldn't record that: {res.get('message')}", acts
        return ("Thank you for telling us. I've blocked the card for good so it can't be used "
                f"again and opened fraud complaint {res.get('complaint_id')}. You can ask for a "
                "replacement card whenever you're ready."), acts
    if _has(low, _YES):
        res = confirm_transaction_genuine(task_id)
        acts = [{"tool": "confirm_transaction_genuine", "result": res}]
        if not res.get("ok"):
            return f"I couldn't record that: {res.get('message')}", acts
        return "Thanks for confirming. Nothing changes on your card, and sorry for the trouble.", acts
    return ("I'm calling to check a recent transaction on your card. Did you make it? A simple "
            "yes or no is enough."), []


def activation_fallback(message: str, task_id: str | None) -> tuple[str, list[dict[str, Any]]]:
    low = message.lower()
    if not task_id:
        return "This call needs a card activation task.", []
    if _has(low, ("not received", "haven't received", "didn't receive", "not arrived",
                  "hasn't arrived", "don't want", "dont want")):
        return ("Understood, I won't activate it. A team member will follow up about the "
                "card."), []
    if _has(low, _YES) or "activate" in low:
        res = activate_card_on_call(task_id)
        acts = [{"tool": "activate_card_on_call", "result": res}]
        if not res.get("ok"):
            return f"I couldn't activate the card: {res.get('message')}", acts
        return (f"Done. Your card ending {res.get('last_four')} is active and ready to use."), acts
    return "Have you received your new card, and would you like me to activate it now?", []


def offer_fallback(message: str, task_id: str | None) -> tuple[str, list[dict[str, Any]]]:
    low = message.lower()
    if not task_id:
        return "This call needs an offer task.", []
    if _has(low, _DECLINE) or low.strip() in ("no", "no."):
        res = decline_offer(task_id, message[:200])
        acts = [{"tool": "decline_offer", "result": res}]
        if not res.get("ok"):
            return f"I couldn't record that: {res.get('message')}", acts
        return "No problem, I've noted that. Thanks for your time.", acts
    if _has(low, _YES):
        tenure = re.search(r"\b(\d{1,2})\s*(?:months?|m\b)", low)
        res = accept_offer(task_id, int(tenure.group(1)) if tenure else 0)
        acts = [{"tool": "accept_offer", "result": res}]
        if not res.get("ok"):
            return f"I couldn't book the offer: {res.get('message')}", acts
        ref = res.get("service_request_id") or res.get("loan_id") or res.get("offer_id")
        return f"Done — {res.get('headline')} is booked (reference {ref}).", acts
    return "Would you like me to go ahead with this offer?", []


FALLBACKS: dict[str, Callable[[str, str | None], tuple[str, list[dict[str, Any]]]]] = {
    "FRAUD_ALERT": fraud_fallback,
    "CARD_ACTIVATION": activation_fallback,
    "OFFER_INTIMATION": offer_fallback,
}
