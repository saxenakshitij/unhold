"""Read tools: account facts, query answers, waivable charges, policy pre-checks, cards.

Account scope, verification, timeouts and tracing are applied by the checkpoint in
``agents.tools.registry``; these functions only fetch and shape data.
"""
from __future__ import annotations

import json
import re
from typing import Any

from agents.gateway import DEFAULT_GATEWAY
from agents.tools.context import LEGACY, current_context
from agents.tools.registry import tool
from cms.core.errors import ApiError


def parse_json_params(raw: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Malformed LLM input becomes a structured error, never an exception."""
    if not raw or not raw.strip():
        return {}, None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, {"ok": False, "error": "INVALID_JSON",
                      "message": f"Malformed parameters_json: {exc.msg}"}
    if not isinstance(parsed, dict):
        return None, {"ok": False, "error": "INVALID_JSON",
                      "message": "parameters_json must be a JSON object"}
    return parsed, None


def valid_codes(*categories: str) -> list[str]:
    """Catalogue codes in the given categories, for telling a model what it may use."""
    from cms.domain.catalogue import BY_CODE

    return sorted(code for code, entry in BY_CODE.items() if entry.category in categories)


def _for_model(out: dict[str, Any]) -> dict[str, Any]:
    """What the model reads. The outbound campaign agents (legacy mode) get rupee strings in
    place of every ``*_paise`` field, so a live voice model never reads 3407648 paise as lakhs.
    The harness's specialists keep the paise fields: their request specs name them."""
    if current_context().mode != LEGACY:
        return out
    from agents.tools.live import _humanize_inr_payload

    return _humanize_inr_payload(out)


def _as_dict(obj: Any, fields: dict[str, tuple[str, Any]]) -> dict[str, Any]:
    if isinstance(obj, dict):
        return obj
    return {out: getattr(obj, attr, default) for out, (attr, default) in fields.items()}


@tool("get_account_overview")
def get_account_overview(account_id: str) -> dict[str, Any]:
    """Retrieve Account 360 summary including balances, limits, cards, and delinquency."""
    try:
        view = DEFAULT_GATEWAY.get_account_view(account_id)
    except ApiError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}
    acc = view.get("account")
    get = (lambda k: acc.get(k)) if isinstance(acc, dict) else (lambda k: getattr(acc, k, None))
    bal = view.get("balance")
    delinq = view.get("delinquency")
    return _for_model({
        "ok": True,
        "account_id": account_id,
        "status": get("account_status"),
        "lifecycle": get("account_lifecycle"),
        "balance": None if bal is None else _as_dict(bal, {
            "total_outstanding_paise": ("total_outstanding_paise", 0),
            "billed_outstanding_paise": ("billed_outstanding_paise", 0),
            "unbilled_outstanding_paise": ("unbilled_outstanding_paise", 0),
            "surplus_paise": ("surplus_paise", 0)}),
        "limits": view.get("limits") if isinstance(view.get("limits"), dict) else {},
        "delinquency": None if delinq is None else _as_dict(delinq, {
            "dpd": ("dpd", 0), "bucket": ("bucket", "CURRENT"),
            "overdue_amount_paise": ("overdue_amount_paise", 0)}),
        "cards": [_as_dict(c, {"card_id": ("card_id", None),
                               "last_four": ("card_last_four_digits", None),
                               "status": ("card_status", None),
                               "category": ("card_category", None),
                               "network": ("card_network", None)})
                  for c in view.get("cards") or []],
        "loans": [_as_dict(ln, {"loan_id": ("loan_id", None), "status": ("loan_status", None),
                                "principal_paise": ("principal_paise", 0),
                                "tenure_months": ("tenure_months", 0)})
                  for ln in view.get("loans") or []],
        "block_codes": [b if isinstance(b, dict)
                        else {"alias": getattr(b, "block_code_alias_name", None)}
                        for b in view.get("block_codes") or []],
    })


@tool("answer_customer_query")
def answer_customer_query(account_id: str, query_code: str,
                          parameters_json: str = "") -> dict[str, Any]:
    """Answer any Core CMS customer query and auto-log it as a QUERY service request."""
    params, err = parse_json_params(parameters_json)
    if err:
        return err
    ctx = current_context()
    try:
        res = DEFAULT_GATEWAY.answer_query(account_id, query_code.upper(), params=params or {},
                                           asked_by=ctx.agent_code)
    except ApiError as exc:
        out: dict[str, Any] = {"ok": False, "error": exc.code, "message": exc.message}
        if "unknown query" in exc.message or exc.code in ("UNKNOWN_CATALOGUE_CODE", "NOT_QUERY"):
            out.update(error="UNKNOWN_QUERY_CODE", valid_codes=valid_codes("QUERY"),
                       message=f"{query_code!r} is not a query code. Use exactly one of valid_codes.")
        return out
    DEFAULT_GATEWAY.record_voice_action(
        ctx.session_id, action_type="QUERY", reference_type="SERVICE_REQUEST",
        reference_id=res.get("service_request_id"),
        description=f"Answered query {query_code.upper()}")
    return _for_model({"ok": True, **res})


@tool("list_waivable_transactions")
def list_waivable_transactions(account_id: str, fee_type: str = "") -> dict[str, Any]:
    """Search and list parent fee/charge transactions (fee_charge_id) and EMI interest
    ledger entries (entry_id) on the account so waiver requests can be logged strictly
    against their exact parent transaction ID."""
    try:
        res = DEFAULT_GATEWAY.list_waivable_transactions(
            account_id, fee_type=fee_type.upper() if fee_type else None)
    except ApiError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}
    return _for_model({"ok": True, **res})


@tool("check_permissible_policy")
def check_permissible_policy(account_id: str, service_request_code: str,
                             fee_policy_code: str = "", requested_amount_paise: int = 0,
                             fee_charge_id: str = "") -> dict[str, Any]:
    """Pre-flight lookup of the program's permissible policy for a service request."""
    try:
        res = DEFAULT_GATEWAY.evaluate_sr_policy(
            account_id, service_request_code.upper(),
            fee_policy_code=fee_policy_code.upper() if fee_policy_code else None,
            fee_charge_id=fee_charge_id or None,
            requested_amount_paise=requested_amount_paise if requested_amount_paise > 0 else None)
    except ApiError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}
    return _for_model({"ok": True, **res})


@tool("list_cards")
def list_cards(account_id: str, last4: str = "") -> dict[str, Any]:
    """List the cards on the caller's account. Pass the last four digits the caller
    gave to find the card they mean; check `match` (ONE, NONE or MANY) and read the
    card back to the caller before acting on it. Never ask for more than four digits."""
    cards = DEFAULT_GATEWAY.list_cards(account_id)
    out: dict[str, Any] = {"ok": True, "cards": cards}
    if last4:
        wanted = re.sub(r"\D", "", last4)[-4:]
        if len(wanted) != 4:
            return {"ok": False, "error": "INVALID_LAST4",
                    "message": "Ask for exactly the last four digits of the card."}
        matches = [c for c in cards if c["last4"] == wanted]
        out["matches"] = matches
        out["match"] = "NONE" if not matches else "ONE" if len(matches) == 1 else "MANY"
    return out
