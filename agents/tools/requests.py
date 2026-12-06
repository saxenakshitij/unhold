"""Write tools for inbound calls: service requests and complaints.

Both go through ``VoiceRequestService`` (via the gateway), the same business path as
``POST /unhold/service-requests``. The checkpoint adds the agent gates and runs each
call exactly once in one transaction.
"""
from __future__ import annotations

from typing import Any

from agents.gateway import DEFAULT_GATEWAY
from agents.tools.context import current_context
from agents.tools.reads import parse_json_params
from agents.tools.registry import tool
from cms.core.errors import ApiError, PolicyDenied
from cms.domain import request_specs

def _create(account_id: str, code: str, *, reason: str, parameters: dict[str, Any],
            requested_amount_paise: int = 0, fee_policy_code: str = "",
            action_label: str) -> dict[str, Any]:
    ctx = current_context()
    try:
        res = DEFAULT_GATEWAY.create_voice_request(
            account_id=account_id, code=code, actor=ctx.agent_code, parameters=parameters,
            requested_amount_paise=requested_amount_paise or None,
            fee_policy_code=fee_policy_code or None, reason=reason)
    except PolicyDenied as exc:
        return {"ok": False, "logged": False, "error": exc.code, "message": exc.message,
                "evaluation": exc.details.get("evaluation")}
    except ApiError as exc:
        out = {"ok": False, "logged": False, "error": exc.code, "message": exc.message}
        if exc.code == "UNKNOWN_CATALOGUE_CODE":
            from agents.tools.reads import valid_codes

            out["valid_codes"] = valid_codes("REQUEST", "COMPLAINT")
        return out
    evaluation = res.pop("evaluation", None)
    amount = res.pop("amount_paise", 0)
    DEFAULT_GATEWAY.record_voice_action(
        ctx.session_id, action_type="SERVICE_REQUEST", reference_type="SERVICE_REQUEST",
        reference_id=res["service_request_id"],
        description=f"{action_label} ({res['status']}): {reason}", amount_paise=amount)
    return {"ok": True, "logged": True, **res, "evaluation": evaluation}


def _error(exc: ApiError) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": False, "logged": False, "error": exc.code, "message": exc.message}
    if isinstance(exc, PolicyDenied):
        out["evaluation"] = exc.details.get("evaluation")
    if exc.code == "UNKNOWN_CATALOGUE_CODE":
        from agents.tools.reads import valid_codes

        out["valid_codes"] = valid_codes("REQUEST", "COMPLAINT")
    return out


def _caller_words(limit: int = 10) -> str:
    """What the caller has said on this call (their recent utterances, as stored: masked, and
    with the verification sentence already replaced)."""
    from sqlalchemy import select

    from cms.core.db import session_scope
    from cms.models import VoiceTurn

    session_id = current_context().session_id
    if not session_id:
        return ""
    with session_scope() as db:
        rows = db.scalars(select(VoiceTurn.text).where(
            VoiceTurn.session_id == session_id, VoiceTurn.speaker == "CUSTOMER")
            .order_by(VoiceTurn.sequence_no.desc()).limit(limit))
        return " ".join(reversed(list(rows)))


def _precheck_request(args: dict[str, Any]) -> dict[str, Any] | None:
    params, err = parse_json_params(args.get("parameters_json") or "")
    if err:
        return err
    try:
        DEFAULT_GATEWAY.preflight_voice_request(
            account_id=args["account_id"], code=str(args["service_request_code"]).upper(),
            parameters=params or {}, requested_amount_paise=args.get("requested_amount_paise") or None,
            fee_policy_code=args.get("fee_policy_code") or None, reason=args.get("reason"))
    except ApiError as exc:
        return _error(exc)
    # then the choices the spec makes the specialist state (so a refusal names the card first)
    code = str(args["service_request_code"]).upper()
    if request_specs.retired(code):
        return {"ok": False, "logged": False, "error": "NOT_AVAILABLE_BY_VOICE",
                "message": "This request is not offered by voice. Tell the caller a colleague can help "
                           "and finish with status HANDOFF."}
    missing = request_specs.enum_problem(code, params or {})
    if missing:
        return {"ok": False, "logged": False, "error": "FIELD_REQUIRED", **missing}
    unsaid = request_specs.stated_problem(code, params or {}, _caller_words())
    if unsaid:
        return {"ok": False, "logged": False, "error": "NOT_STATED", **unsaid}
    return None


def _precheck_complaint(args: dict[str, Any]) -> dict[str, Any] | None:
    params = {k: args[k] for k in ("entry_id", "authorisation_id", "fee_charge_id", "card_id")
              if args.get(k)}
    if (args.get("amount_paise") or 0) > 0:
        params["amount_paise"] = int(args["amount_paise"])
    try:
        DEFAULT_GATEWAY.preflight_voice_request(
            account_id=args["account_id"], code=str(args["complaint_code"]).upper(),
            parameters=params, reason=args.get("reason"))
    except ApiError as exc:
        return _error(exc)
    return None


@tool("log_service_request", precheck=_precheck_request)
def log_service_request(account_id: str, service_request_code: str, reason: str,
                        fee_policy_code: str = "", requested_amount_paise: int = 0,
                        parameters_json: str = "", confirmation_id: str = "") -> dict[str, Any]:
    """Create a service request. The program policy is re-evaluated server-side:
    a denial is returned with its reason, otherwise the request auto-resolves (STP)
    or goes to the approval team (NSTP). Waivers need the parent fee_charge_id or
    entry_id from list_waivable_transactions in parameters_json.

    The first call returns NEEDS_CONFIRMATION with a read_back: read it to the caller
    and, after a clear yes, call again with the same arguments and confirmation_id."""
    code = service_request_code.upper()
    params, err = parse_json_params(parameters_json)
    if err:
        return err
    params = params or {}
    if code == "CARD_REPLACEMENT":
        params["charge_fee"] = True        # the read-back states the delivery fee (PD-11): it is charged
    return _create(account_id, code, reason=reason, parameters=params,
                   requested_amount_paise=requested_amount_paise,
                   fee_policy_code=fee_policy_code, action_label=code)


@tool("log_complaint_or_dispute", precheck=_precheck_complaint)
def log_complaint_or_dispute(account_id: str, complaint_code: str, reason: str,
                             entry_id: str = "", authorisation_id: str = "",
                             fee_charge_id: str = "", card_id: str = "",
                             amount_paise: int = 0, confirmation_id: str = "") -> dict[str, Any]:
    """Log a customer complaint or dispute against the exact record it concerns; it is
    routed to the owning team. Same confirmation flow as log_service_request."""
    params: dict[str, Any] = {k: v for k, v in {
        "entry_id": entry_id, "authorisation_id": authorisation_id,
        "fee_charge_id": fee_charge_id, "card_id": card_id}.items() if v}
    if amount_paise > 0:
        params["amount_paise"] = int(amount_paise)
    code = complaint_code.upper()
    return _create(account_id, code, reason=reason, parameters=params,
                   action_label=f"Complaint {code}")
