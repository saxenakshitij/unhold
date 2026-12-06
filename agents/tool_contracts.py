"""Formal contracts for the tools an agent may call.

A contract states what the LLM sees (name, description, input schema) and what the
backend guarantees (side effects, idempotency, timeout, retries, confirmation,
verification). It is **not** the implementation: the backend still validates,
authenticates and applies business rules on its own. The LLM gets the minimal
interface; the CMS enforces the rest.

This module is the code source of truth. ``tool_contract`` in the database is a
published, read-only copy written by ``cms.services.agent_registry`` and checked for
drift by its ``content_hash``. W3 attaches the implementations here.

Status: ``ACTIVE`` means implemented; ``PLANNED`` means specified but not built.
Every ACTIVE contract has an implementation registered with ``@tool`` in
``agents.tools`` whose signature matches ``input_schema`` (checked by a test).
Pure data and stdlib only, so it can be imported without Google ADK.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class ToolContractDef:
    name: str
    description: str
    category: str                       # READ | WRITE | SESSION | HANDOFF
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    side_effects: bool = False
    idempotent: bool = True
    timeout_ms: int = 3000
    retry_count: int = 0
    requires_confirmation: bool = False
    requires_verification: bool = True
    status: str = "ACTIVE"
    version: int = 1
    #: The tool writes its own trace (``verify_caller``: arguments never stored, and
    #: the attempt log doubles as the cooldown counter).
    self_traced: bool = False
    notes: str = field(default="", compare=False)

    def content_hash(self) -> str:
        payload = asdict(self)
        payload.pop("notes", None)
        blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()


def _obj(required: list[str], **props: Any) -> dict[str, Any]:
    return {"type": "object", "required": required, "properties": props,
            "additionalProperties": False}


_STR = {"type": "string"}
_INT = {"type": "integer"}
_ACCOUNT = {"type": "string", "description": "Must equal the account of this call"}
#: Returned by the first call of a write that needs the caller's yes.
_CONFIRM = {"type": "string",
            "description": "Leave empty on the first call. After the caller confirms the "
                           "read_back, call again with the confirmation_id you were given."}
_OK_OUT = {"type": "object", "required": ["ok"],
           "properties": {"ok": {"type": "boolean"}, "error": _STR, "message": _STR}}

TOOL_CONTRACTS: tuple[ToolContractDef, ...] = (
    # -- reads ---------------------------------------------------------------
    ToolContractDef(
        name="get_account_overview", category="READ",
        description="Current balances, limits, delinquency, cards, loans and block codes "
                    "for the caller's account.",
        input_schema=_obj(["account_id"], account_id=_ACCOUNT),
        output_schema=_OK_OUT, timeout_ms=3000, retry_count=2),
    ToolContractDef(
        name="answer_customer_query", category="READ",
        description="Answer one read-only question from Core CMS data and log it.",
        input_schema=_obj(["account_id", "query_code"], account_id=_ACCOUNT,
                          query_code=_STR, parameters_json=_STR),
        output_schema=_OK_OUT, side_effects=True, idempotent=False, timeout_ms=3000,
        retry_count=1,
        notes="Writes a RESOLVED QUERY service request, so a retry logs a second query."),
    ToolContractDef(
        name="list_waivable_transactions", category="READ",
        description="Posted fees, charges and EMI interest that a waiver could apply to.",
        input_schema=_obj(["account_id"], account_id=_ACCOUNT, fee_type=_STR),
        output_schema=_OK_OUT, retry_count=2),
    ToolContractDef(
        name="check_permissible_policy", category="READ",
        description="Evaluate the program policy for a request without logging it. "
                    "Returns permitted, decision, reason and approval team.",
        input_schema=_obj(["account_id", "service_request_code"], account_id=_ACCOUNT,
                          service_request_code=_STR, fee_policy_code=_STR,
                          requested_amount_paise=_INT, fee_charge_id=_STR),
        output_schema=_OK_OUT, retry_count=2),
    # -- writes --------------------------------------------------------------
    ToolContractDef(
        name="log_service_request", category="WRITE",
        description="Create a service request; policy is re-evaluated server-side and "
                    "STP requests execute immediately.",
        input_schema=_obj(["account_id", "service_request_code", "reason"],
                          account_id=_ACCOUNT, service_request_code=_STR, reason=_STR,
                          fee_policy_code=_STR, requested_amount_paise=_INT,
                          parameters_json=_STR, confirmation_id=_CONFIRM),
        output_schema=_OK_OUT, side_effects=True, idempotent=True, timeout_ms=8000,
        requires_confirmation=True, version=2,
        notes="Exactly once per confirmed intent; shares VoiceRequestService with the API."),
    ToolContractDef(
        name="log_complaint_or_dispute", category="WRITE",
        description="Register a complaint or dispute against a transaction, fee, hold "
                    "or block code and route it to the owning team.",
        input_schema=_obj(["account_id", "complaint_code", "reason"],
                          account_id=_ACCOUNT, complaint_code=_STR, reason=_STR,
                          entry_id=_STR, authorisation_id=_STR, fee_charge_id=_STR,
                          card_id=_STR, amount_paise=_INT, confirmation_id=_CONFIRM),
        output_schema=_OK_OUT, side_effects=True, idempotent=True, timeout_ms=8000,
        requires_confirmation=True, version=2),
    ToolContractDef(
        name="record_promise_to_pay", category="WRITE",
        description="Record a customer's promise to pay on an outbound collections task.",
        input_schema=_obj(["task_id", "ptp_date_iso", "ptp_amount_paise", "summary"],
                          task_id=_STR, ptp_date_iso=_STR, ptp_amount_paise=_INT,
                          summary=_STR),
        output_schema=_OK_OUT, side_effects=True, idempotent=True, timeout_ms=5000,
        requires_verification=False, version=2),
    ToolContractDef(
        name="capture_beneficiary_bank_details", category="WRITE",
        description="Store a refund beneficiary's bank details (masked) on an outbound "
                    "surplus-refund task and raise the withdrawal request.",
        input_schema=_obj(["task_id", "account_holder_name", "account_number", "ifsc_code"],
                          task_id=_STR, account_holder_name=_STR, account_number=_STR,
                          ifsc_code=_STR, bank_name=_STR, account_type=_STR,
                          confirmation_id=_CONFIRM),
        output_schema=_OK_OUT, side_effects=True, idempotent=True, timeout_ms=8000,
        requires_confirmation=True, requires_verification=False, version=2),
    ToolContractDef(
        name="submit_dispute_form", category="WRITE",
        description="Complete the dispute form for an opened dispute on an outbound task.",
        input_schema=_obj(["task_id", "reason_code", "description"], task_id=_STR,
                          reason_code=_STR, description=_STR,
                          card_in_possession={"type": "boolean"},
                          merchant_contacted={"type": "boolean"},
                          merchant_contact_date_iso=_STR, confirmation_id=_CONFIRM),
        output_schema=_OK_OUT, side_effects=True, idempotent=True, timeout_ms=8000,
        requires_confirmation=True, requires_verification=False, version=2),
    # -- handoff -------------------------------------------------------------
    ToolContractDef(
        name="escalate_to_human_agent", category="HANDOFF",
        description="Mark the call escalated to a human. Replaced by handoff_to_human.",
        input_schema=_obj(["reason"], reason=_STR), output_schema=_OK_OUT,
        side_effects=True, idempotent=True, timeout_ms=3000, requires_verification=False),
    # -- session and cards (W3) ---------------------------------------------
    ToolContractDef(
        name="verify_caller", category="SESSION", version=3, self_traced=True,
        description="Verify the caller with any ONE of: date of birth, the father's name, or the "
                    "last four digits of a card or of the registered mobile. Every detail given "
                    "must match. Three attempts per call.",
        input_schema=_obj([], dob={"type": "string", "format": "date"}, father_name=_STR,
                          card_last4=_STR, mobile_last4=_STR),
        output_schema={"type": "object", "required": ["verified"],
                       "properties": {"verified": {"type": "boolean"},
                                      "attempts_left": _INT, "locked": {"type": "boolean"}}},
        side_effects=True, idempotent=False, timeout_ms=3000, requires_verification=False,
        notes="Arguments are never stored, logged or traced, not even masked."),
    ToolContractDef(
        name="list_cards", category="READ", version=2,
        description="Cards on the caller's account with variant, status and last four "
                    "digits, for matching the card a caller names. Needs a verified caller.",
        input_schema=_obj(["account_id"], account_id=_ACCOUNT, last4=_STR),
        output_schema=_OK_OUT, retry_count=2),
    ToolContractDef(
        name="handoff_to_human", category="HANDOFF", version=2,
        description="Hand the call to a human, with a reason and the owning team.",
        input_schema=_obj(["reason"], reason=_STR, target_team=_STR),
        output_schema=_OK_OUT, side_effects=True, idempotent=True, timeout_ms=3000,
        requires_verification=False),
    # -- live outbound voice agents (legacy mode until W10) -----------------------
    ToolContractDef(
        name="get_caller_security_question", category="SESSION",
        description="Ask the caller a randomized security question before any account detail is shared.",
        input_schema=_obj(['account_id'], account_id=_ACCOUNT),
        output_schema=_OK_OUT, side_effects=False, idempotent=False, timeout_ms=5000,
        requires_verification=False),
    ToolContractDef(
        name="verify_caller_security_answer", category="SESSION",
        description="Check the caller's answer to the security question; it never says which part was wrong.",
        input_schema=_obj(['account_id', 'question_key', 'customer_answer'], account_id=_ACCOUNT, question_key=_STR, customer_answer=_STR),
        output_schema=_OK_OUT, side_effects=True, idempotent=False, timeout_ms=5000,
        requires_verification=False),
    ToolContractDef(
        name="end_voice_call", category="SESSION",
        description="End the voice call (the caller said goodbye or the task is complete).",
        input_schema=_obj([], reason=_STR),
        output_schema=_OK_OUT, side_effects=False, idempotent=False, timeout_ms=5000,
        requires_verification=False),
    ToolContractDef(
        name="send_email_change_otp", category="WRITE", version=2,
        description="Text a 6-digit one-time code to the caller's registered mobile to prove "
                    "a new e-mail address is theirs to set. Returns a challenge_id.",
        input_schema=_obj(['account_id', 'new_email'], account_id=_ACCOUNT, new_email=_STR),
        output_schema=_OK_OUT, side_effects=True, idempotent=False, timeout_ms=5000,
        requires_verification=True,
        notes="Not a change the caller must confirm: it only sends a code to the registered "
              "mobile. The code is never returned to the model nor stored."),
    ToolContractDef(
        name="verify_email_change_otp", category="WRITE", version=2,
        description="Check the one-time code the caller read out for the new e-mail. It "
                    "changes nothing; the e-mail is changed by log_service_request with the "
                    "challenge_id once the caller confirms the read-back.",
        input_schema=_obj(['account_id', 'code', 'new_email'], account_id=_ACCOUNT, code=_STR, new_email=_STR,
                          challenge_id=_STR),
        output_schema=_OK_OUT, side_effects=True, idempotent=False, timeout_ms=5000,
        requires_verification=True,
        notes="The code argument is stored as [REDACTED] in the trace, and the caller's "
              "sentence that held it is replaced (conversation_store.SECRET_ARGUMENTS)."),
    ToolContractDef(
        name="confirm_transaction_genuine", category="WRITE",
        description="Record that the caller recognises the transaction a fraud-alert call is about.",
        input_schema=_obj(['task_id'], task_id=_STR),
        output_schema=_OK_OUT, side_effects=True, idempotent=False, timeout_ms=5000,
        requires_verification=False),
    ToolContractDef(
        name="report_transaction_fraud", category="WRITE",
        description="Record that the caller does not recognise the transaction and block the card.",
        input_schema=_obj(['task_id'], task_id=_STR, note=_STR),
        output_schema=_OK_OUT, side_effects=True, idempotent=False, timeout_ms=5000,
        requires_verification=False),
    ToolContractDef(
        name="activate_card_on_call", category="WRITE",
        description="Activate the card a card-activation call is about.",
        input_schema=_obj(['task_id'], task_id=_STR),
        output_schema=_OK_OUT, side_effects=True, idempotent=False, timeout_ms=5000,
        requires_verification=False),
    ToolContractDef(
        name="accept_offer", category="WRITE",
        description="Record that the caller accepts the pre-approved offer on an offer call.",
        input_schema=_obj(['task_id'], task_id=_STR, tenure_months=_INT),
        output_schema=_OK_OUT, side_effects=True, idempotent=False, timeout_ms=5000,
        requires_verification=False),
    ToolContractDef(
        name="decline_offer", category="WRITE",
        description="Record that the caller declines the offer on an offer call.",
        input_schema=_obj(['task_id'], task_id=_STR, reason=_STR),
        output_schema=_OK_OUT, side_effects=True, idempotent=False, timeout_ms=5000,
        requires_verification=False),
    ToolContractDef(
        name="set_preferred_language", category="WRITE",
        description="Remember the language the caller prefers for future calls.",
        input_schema=_obj(['account_id', 'language'], account_id=_ACCOUNT, language=_STR),
        output_schema=_OK_OUT, side_effects=True, idempotent=False, timeout_ms=5000,
        requires_verification=False),
    ToolContractDef(
        name="flag_customer_vulnerability", category="WRITE",
        description="Raise a care signal (bereavement, hardship, vulnerability) for the customer.",
        input_schema=_obj(['account_id', 'signal_type', 'evidence'], account_id=_ACCOUNT, signal_type=_STR, evidence=_STR, severity=_STR),
        output_schema=_OK_OUT, side_effects=True, idempotent=False, timeout_ms=5000,
        requires_verification=False),
    ToolContractDef(
        name="schedule_callback", category="WRITE",
        description="Schedule a callback on an outbound task at the caller's chosen time.",
        input_schema=_obj(['task_id', 'callback_at_iso'], task_id=_STR, callback_at_iso=_STR, note=_STR),
        output_schema=_OK_OUT, side_effects=True, idempotent=False, timeout_ms=5000,
        requires_verification=False),
    ToolContractDef(
        name="send_payment_link", category="WRITE",
        description="Send the caller a payment link for the amount they agreed to pay.",
        input_schema=_obj(['account_id', 'amount_paise'], account_id=_ACCOUNT, amount_paise=_INT, reason=_STR),
        output_schema=_OK_OUT, side_effects=True, idempotent=False, timeout_ms=5000,
        requires_verification=False),
)

BY_NAME: dict[str, ToolContractDef] = {c.name: c for c in TOOL_CONTRACTS}
