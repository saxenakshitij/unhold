"""The one place a voice service request is created.

Shared by the agent tool (``log_service_request``) and the API route
(``POST /unhold/service-requests``). Only the *business* rules live here:
amount mapping, the waiver parent-transaction check, policy evaluation and request
creation. Channel concerns stay with each caller: the route keeps its
authentication, RBAC and ``Idempotency-Key`` header; the tool keeps the agent
checkpoint (allow-list, scope, verification, confirmation, exactly-once).

Which codes are policy-evaluated (also documented in docs/agents/README.md):

=========================  ==========================================================
Policy required            ``POLICY_REQUIRED_CODES``: no program policy means denied
Policy if configured       every other REQUEST code: a program policy decides when
                           one exists; otherwise the catalogue workflow applies
Never policy-evaluated     every COMPLAINT code: catalogue workflow and team
=========================  ==========================================================
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.core.errors import Conflict, NotFound, PolicyDenied, ValidationFailed
from cms.domain.catalogue import BY_CODE
from cms.models import FeeCharge, LedgerEntry
from cms.services.service_requests import ServiceRequestService
from cms.services.sr_policy import ServiceRequestPolicyService

POLICY_REQUIRED_CODES = frozenset({
    "FEE_WAIVER", "INTEREST_WAIVER", "LIMIT_INCREASE", "SUPPLEMENTARY_CARD",
    "ADDON_CARD", "ONE_TIME_SETTLEMENT",
})

#: Where a request's amount goes in its parameters.
AMOUNT_PARAM = {
    "FEE_WAIVER": "amount_paise",
    "INTEREST_WAIVER": "amount_paise",
    "LIMIT_INCREASE": "requested_limit_paise",
    "LIMIT_DECREASE": "requested_limit_paise",
    "ONE_TIME_SETTLEMENT": "waiver_amount_paise",
}


def policy_rule(code: str) -> str:
    """REQUIRED, IF_CONFIGURED or NEVER for a catalogue code."""
    entry = BY_CODE.get(code)
    if entry is not None and entry.category == "COMPLAINT":
        return "NEVER"
    if code in POLICY_REQUIRED_CODES:
        return "REQUIRED"
    return "IF_CONFIGURED"


class VoiceRequestService:
    def __init__(self, session: Session):
        self.session = session

    # -- the waiver parent check -------------------------------------------------
    def _check_parent(self, account_id: str, code: str, params: dict[str, Any]) -> None:
        """A waiver must name a real, still-waivable parent transaction on this account.
        Fills ``fee_policy_code`` and the amount from the fee when not given."""
        if code == "FEE_WAIVER":
            fee_id = str(params.get("fee_charge_id") or "").strip()
            if not fee_id:
                raise ValidationFailed(
                    "a fee waiver must name its fee_charge_id; list the waivable "
                    "transactions first", code="PARENT_TRANSACTION_REQUIRED")
            fee = self.session.get(FeeCharge, fee_id)
            if fee is None or fee.account_id != account_id:
                raise NotFound(f"fee_charge_id {fee_id!r} is not on this account",
                               code="INVALID_PARENT_TRANSACTION")
            if fee.status != "POSTED":
                raise Conflict(f"fee_charge_id {fee_id!r} is {fee.status} and cannot be waived",
                               code="FEE_ALREADY_WAIVED_OR_INELIGIBLE")
            params.setdefault("fee_policy_code", fee.fee_type)
            params.setdefault("amount_paise", int(fee.fee_amount_paise or 0))
        elif code == "INTEREST_WAIVER":
            entry_id = str(params.get("entry_id") or "").strip()
            if not entry_id:
                raise ValidationFailed(
                    "an interest waiver must name its EMI interest entry_id; list the "
                    "waivable transactions first", code="PARENT_TRANSACTION_REQUIRED")
            entry = self.session.scalar(select(LedgerEntry).where(
                LedgerEntry.entry_id == entry_id, LedgerEntry.account_id == account_id,
                LedgerEntry.ledger_code.in_(("EMI_INTEREST_RECEIVABLE", "EMI_INTEREST")),
                LedgerEntry.entry_direction == "D"))
            if entry is None:
                raise NotFound(f"EMI interest entry_id {entry_id!r} is not on this account",
                               code="INVALID_PARENT_TRANSACTION")

    # -- prepare: everything short of creating -------------------------------------
    def _prepare(self, *, account_id: str, code: str,
                 parameters: dict[str, Any] | None, requested_amount_paise: int | None,
                 fee_policy_code: str | None, fee_charge_id: str | None,
                 reason: str | None) -> dict[str, Any]:
        code = code.upper()
        if code not in BY_CODE:
            raise NotFound("unknown request type", code="UNKNOWN_CATALOGUE_CODE",
                           details={"code": code})
        params = dict(parameters or {})
        if reason:
            params.setdefault("reason", reason[:1000])
        if fee_charge_id:
            params.setdefault("fee_charge_id", fee_charge_id)
        if fee_policy_code and code == "FEE_WAIVER":      # a fee type: meaningless for other codes
            params.setdefault("fee_policy_code", fee_policy_code.upper())
        if requested_amount_paise and requested_amount_paise > 0 and code in AMOUNT_PARAM:
            params.setdefault(AMOUNT_PARAM[code], int(requested_amount_paise))

        self._check_parent(account_id, code, params)
        amount = requested_amount_paise if requested_amount_paise and requested_amount_paise > 0 \
            else params.get(AMOUNT_PARAM.get(code, ""))

        rule = policy_rule(code)
        evaluation = None
        workflow = team = None
        if rule != "NEVER":
            evaluation = ServiceRequestPolicyService(self.session).evaluate(
                account_id, code,
                fee_policy_code=params.get("fee_policy_code"),
                fee_charge_id=params.get("fee_charge_id"),
                requested_amount_paise=int(amount) if amount else None)
            if evaluation.get("reason_code") == "POLICY_NOT_CONFIGURED" and rule == "IF_CONFIGURED":
                evaluation = None              # no policy: the catalogue workflow applies
        if evaluation is not None:
            if not evaluation["permitted"]:
                raise PolicyDenied(evaluation["summary"],
                                   code=evaluation.get("reason_code") or "SR_POLICY_DENIED",
                                   details={"evaluation": evaluation})
            workflow, team = evaluation["workflow_type"], evaluation["approval_team"]
            params["_policy_evaluation"] = {
                "policy_code": (evaluation.get("policy") or {}).get("policy_code"),
                "decision": evaluation["decision"],
                "approval_team": team,
                "matched_slab": evaluation.get("matched_slab"),
            }

        # last, so a policy refusal is reported before a missing field: the request's own
        # checks (which card, which bill, which scope)
        ServiceRequestService(self.session).validate(account_id, code, params)
        return {"code": code, "params": params, "evaluation": evaluation,
                "workflow": workflow, "team": team, "amount_paise": int(amount or 0)}

    def preflight(self, **kwargs: Any) -> dict[str, Any]:
        """Check a request without creating it: the code exists, a waiver names a real
        parent, and the program policy allows it. Raises the same errors ``create`` would.
        The voice harness runs this *before* asking the caller to confirm, so nobody is
        asked to agree to something that cannot happen."""
        kwargs.pop("actor", None)
        prepared = self._prepare(**{k: kwargs.get(k) for k in (
            "account_id", "code", "parameters", "requested_amount_paise", "fee_policy_code",
            "fee_charge_id", "reason")})
        return {"evaluation": prepared["evaluation"], "amount_paise": prepared["amount_paise"],
                "workflow": prepared["workflow"], "team": prepared["team"]}

    # -- create ------------------------------------------------------------------
    def create(self, *, account_id: str, code: str, actor: str,
               parameters: dict[str, Any] | None = None,
               requested_amount_paise: int | None = None,
               fee_policy_code: str | None = None, fee_charge_id: str | None = None,
               reason: str | None = None, subject: str | None = None,
               description: str | None = None) -> dict[str, Any]:
        """Evaluate and create. Raises ``PolicyDenied`` (with the evaluation) when the
        program policy refuses; never creates a request in that case."""
        prepared = self._prepare(
            account_id=account_id, code=code, parameters=parameters,
            requested_amount_paise=requested_amount_paise, fee_policy_code=fee_policy_code,
            fee_charge_id=fee_charge_id, reason=reason)
        sr = ServiceRequestService(self.session).create(
            account_id=account_id, catalogue_code=prepared["code"], actor=actor, subject=subject,
            description=(description or reason or "")[:1000] or None,
            parameters=prepared["params"], channel="VOICE",
            override_workflow=prepared["workflow"], override_team_code=prepared["team"])
        return {"service_request": sr, "evaluation": prepared["evaluation"],
                "amount_paise": prepared["amount_paise"]}
