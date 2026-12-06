"""Agent tools: every call goes through one checkpoint (``agents.tools.registry``).

Modules:

* ``context``  - who is calling, for which call, under which rules (harness / legacy)
* ``registry`` - ``@tool`` registration and the checkpoint
* ``reads``    - account overview, queries, waivable charges, policy pre-check, cards
* ``requests`` - service requests and complaints (shared path with the API route)
* ``session``  - caller verification and hand-off to a human
* ``outbound`` - promise to pay, beneficiary capture, dispute form

This module re-exports the names the runtime, the ADK agent builders and the tests
import, so ``from agents.tools import ...`` keeps working.
"""
from __future__ import annotations

from agents.gateway import DEFAULT_GATEWAY
from agents.tools.context import (CURRENT_ACCOUNT_ID, CURRENT_AGENT_CODE, CURRENT_CALLER_VERIFIED,
                                  CURRENT_LIVE_KBA_REQUIRED, CURRENT_TURN_GUARD, CURRENT_TURN_ID,
                                  CURRENT_VOICE_SESSION_ID, HARNESS, LEGACY, ToolContext,
                                  current_context, harness_context, use_context)
from agents.tools.live import (_clear_kba_state, _format_inr, _humanize_inr_payload, _other_account,
                               _other_task, accept_offer, activate_card_on_call,
                               confirm_transaction_genuine, decline_offer, end_voice_call,
                               flag_customer_vulnerability, get_caller_security_question,
                               init_kba_session, report_transaction_fraud, schedule_callback,
                               send_email_change_otp, send_payment_link, set_preferred_language,
                               verify_caller_security_answer, verify_email_change_otp)
from agents.tools.outbound import (capture_beneficiary_bank_details, record_promise_to_pay,
                                   submit_dispute_form)
from agents.tools.reads import (answer_customer_query, check_permissible_policy,
                                get_account_overview, list_cards, list_waivable_transactions)
from agents.tools.registry import REGISTRY, tools_for
from agents.tools.requests import (log_complaint_or_dispute,
                                   log_service_request)
from agents.tools.session import escalate_to_human_agent, handoff_to_human, verify_caller

__all__ = [
    "DEFAULT_GATEWAY", "REGISTRY", "tools_for",
    "ToolContext", "HARNESS", "LEGACY", "current_context", "harness_context", "use_context",
    "CURRENT_ACCOUNT_ID", "CURRENT_AGENT_CODE", "CURRENT_CALLER_VERIFIED",
    "CURRENT_TURN_ID", "CURRENT_VOICE_SESSION_ID",
    "get_account_overview", "answer_customer_query", "list_waivable_transactions",
    "check_permissible_policy", "list_cards",
    "log_service_request", "log_complaint_or_dispute",
    "verify_caller", "handoff_to_human", "escalate_to_human_agent",
    "CURRENT_LIVE_KBA_REQUIRED", "CURRENT_TURN_GUARD", "_clear_kba_state", "accept_offer",
    "activate_card_on_call", "confirm_transaction_genuine", "decline_offer", "end_voice_call",
    "flag_customer_vulnerability", "get_caller_security_question", "init_kba_session",
    "report_transaction_fraud", "schedule_callback", "send_email_change_otp",
    "send_payment_link", "set_preferred_language", "verify_caller_security_answer",
    "verify_email_change_otp",
    "record_promise_to_pay", "capture_beneficiary_bank_details", "submit_dispute_form",
]
