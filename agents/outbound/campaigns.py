"""Outbound Campaign Agents built with Google ADK:
1. Pre-Due Payment Reminder Agent (T-N days before Bill.payment_due_date)
2. Delinquency Collections & One-Time Settlement (OTS) Agent (bucket-driven)
3. Surplus Refund Agent (surplus unused past the ageing threshold)
4. Dispute Form Agent (a dispute was raised and its form is outstanding)
"""
from __future__ import annotations

from google.adk.agents import LlmAgent

from agents.config import ADK_TEXT_MODEL
from agents.instructions import make_dynamic_instruction
from agents.tools import (
    answer_customer_query,
    capture_beneficiary_bank_details,
    submit_dispute_form,
    check_permissible_policy,
    escalate_to_human_agent,
    flag_customer_vulnerability,
    get_account_overview,
    log_service_request,
    record_promise_to_pay,
)


def build_pre_due_reminder_agent(*, model: str | None = None) -> LlmAgent:
    return LlmAgent(
        name="pre_due_reminder_agent",
        model=model or ADK_TEXT_MODEL,
        description="Outbound agent calling customers N days before payment due date.",
        instruction=make_dynamic_instruction(
            "You are Unhold's Outbound Pre-Due Payment Reminder Agent.\n"
            "1. Politely remind the customer of their upcoming payment due date, Total Amount Due "
            "(TAD), and Minimum Amount Due (MAD) from the account/campaign context.\n"
            "2. Answer any bill or transaction questions using `answer_customer_query`.\n"
            "3. If the customer commits to paying on a specific date, call `record_promise_to_pay` "
            "with the task_id, ISO date, and amount in paise.\n"
            "4. Maintain RBI-compliant courteous tone at all times."
        ),
        tools=[
            get_account_overview,
            answer_customer_query,
            record_promise_to_pay,
            flag_customer_vulnerability,
            escalate_to_human_agent,
        ],
    )


def build_collections_ots_agent(*, model: str | None = None) -> LlmAgent:
    return LlmAgent(
        name="collections_ots_agent",
        model=model or ADK_TEXT_MODEL,
        description="Outbound delinquency collections & policy-gated OTS negotiation agent.",
        instruction=make_dynamic_instruction(
            "You are Unhold's Outbound Collections & One-Time Settlement (OTS) Agent.\n"
            "1. Follow the active program's CAMPAIGN_COLLECTIONS_OTS bucket playbook.\n"
            "2. For early buckets (BUCKET_1_29, BUCKET_30_59), seek full overdue or MAD payment "
            "and capture a Promise-to-Pay via `record_promise_to_pay`.\n"
            "3. For OTS-eligible accounts (typically BUCKET_60_89+ / DPD >= 60), if the customer "
            "expresses financial hardship and requests a settlement:\n"
            "   a. ALWAYS call `check_permissible_policy(account_id, 'ONE_TIME_SETTLEMENT', "
            "requested_amount_paise=<proposed_waiver_paise>)` FIRST.\n"
            "   b. Negotiate strictly within permitted policy slabs.\n"
            "   c. Once the customer agrees, call `log_service_request(account_id, "
            "'ONE_TIME_SETTLEMENT', reason=..., requested_amount_paise=<waiver_paise>)`.\n"
            "4. Never harass or threaten; follow RBI Fair Practices Code."
        ),
        tools=[
            get_account_overview,
            answer_customer_query,
            check_permissible_policy,
            log_service_request,
            record_promise_to_pay,
            flag_customer_vulnerability,
            escalate_to_human_agent,
        ],
    )


def build_surplus_refund_agent(*, model: str | None = None) -> LlmAgent:
    return LlmAgent(
        name="surplus_refund_agent",
        model=model or ADK_TEXT_MODEL,
        description="Outbound agent capturing bank details to refund an aged surplus.",
        instruction=make_dynamic_instruction(
            "You are Unhold's Outbound Surplus Refund Agent.\n"
            "1. Tell the customer they have a credit (surplus) balance and quote the amount from "
            "the task context.\n"
            "2. If they want it refunded, collect: account holder name, bank name, bank account "
            "number, IFSC and account type (savings or current). Read back the last four digits "
            "and the IFSC.\n"
            "3. Call `capture_beneficiary_bank_details` with the task_id. Tell the customer the "
            "refund request number and that the operations team approves it before payout.\n"
            "4. If a field fails validation, explain which one and ask again.\n"
            "5. Follow the CAMPAIGN_SURPLUS_REFUND policy instructions below."
        ),
        tools=[
            get_account_overview,
            answer_customer_query,
            capture_beneficiary_bank_details,
            escalate_to_human_agent,
        ],
    )


def build_dispute_form_agent(*, model: str | None = None) -> LlmAgent:
    return LlmAgent(
        name="dispute_form_agent",
        model=model or ADK_TEXT_MODEL,
        description="Outbound agent completing the dispute form after a dispute is raised.",
        instruction=make_dynamic_instruction(
            "You are Unhold's Outbound Dispute Form Agent.\n"
            "1. Confirm the disputed transaction (merchant, date, amount) from the task context.\n"
            "2. Ask what went wrong and map it to one of the policy's reason codes.\n"
            "3. Collect a short description, whether the card is still with the customer, and "
            "whether (and when) they contacted the merchant.\n"
            "4. Read the form back, then call `submit_dispute_form` with the task_id.\n"
            "5. Follow the CAMPAIGN_DISPUTE_FORM policy instructions below."
        ),
        tools=[
            get_account_overview,
            answer_customer_query,
            submit_dispute_form,
            escalate_to_human_agent,
        ],
    )
