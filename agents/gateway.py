"""CmsGateway abstraction decoupling Google ADK agent tools from raw SQLAlchemy ORM.

Provides a clean interface so tools can run either in-process (default, zero HTTP
hop on localhost/tests) or over HTTP against a remote Unstop Core CMS deployment.

**One transaction per write.** ``run_once`` opens a unit of work and makes it ambient:
every gateway call inside it (the business change, its voice action, the idempotency
``operation`` row) uses the same database session and commits together. A failure -
or a tool result of ``ok: false`` - rolls all of it back. Outside ``run_once`` each
call keeps its own short session, as before.
"""
from __future__ import annotations

import contextvars
from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Any, Callable, Iterator, Protocol

from sqlalchemy.orm import Session

from cms.core.db import session_scope
from cms.core.ids import new
from cms.models import VoiceAction, VoiceSession
from cms.services.accounts import AccountService
from cms.services.campaigns import CampaignService
from cms.services.queries import QueryService
from cms.services.service_requests import ServiceRequestService
from cms.services.sr_policy import ServiceRequestPolicyService


class CmsGateway(Protocol):
    def get_account_view(self, account_id: str) -> dict[str, Any]: ...
    def answer_query(self, account_id: str, query_code: str, params: dict, asked_by: str) -> dict[str, Any]: ...
    def list_waivable_transactions(self, account_id: str, *, fee_type: str | None = None) -> dict[str, Any]: ...
    def evaluate_sr_policy(
        self, account_id: str, sr_code: str, *, fee_policy_code: str | None,
        fee_charge_id: str | None, requested_amount_paise: int | None
    ) -> dict[str, Any]: ...
    def create_service_request(
        self, *, account_id: str, catalogue_code: str, actor: str, description: str,
        parameters: dict, channel: str, override_workflow: str | None,
        override_team_code: str | None
    ) -> dict[str, Any]: ...
    def record_ptp(
        self, task_id: str, *, ptp_date: date, ptp_amount_paise: int,
        summary: str, voice_session_id: str | None
    ) -> dict[str, Any]: ...
    def record_voice_action(
        self, session_id: str | None, *, action_type: str, reference_type: str | None,
        reference_id: str | None, description: str, amount_paise: int = 0
    ) -> None: ...
    def mark_session_escalated(self, session_id: str | None, reason: str,
                               target_team: str | None = None) -> None: ...
    def task_account(self, task_id: str) -> str | None: ...
    def capture_beneficiary(self, task_id: str, *, account_holder_name: str, bank_name: str,
                            account_number: str, ifsc_code: str, account_type: str,
                            actor: str, voice_session_id: str | None) -> dict[str, Any]: ...
    def submit_dispute_form(self, task_id: str, *, reason_code: str, description: str,
                            card_in_possession: bool | None, merchant_contacted: bool | None,
                            merchant_contact_date: date | None, actor: str,
                            voice_session_id: str | None) -> dict[str, Any]: ...
    def create_voice_request(self, **kwargs: Any) -> dict[str, Any]: ...
    def preflight_voice_request(self, **kwargs: Any) -> dict[str, Any]: ...
    def list_cards(self, account_id: str) -> list[dict[str, Any]]: ...
    def verify_caller(self, session_id: str, account_id: str, *, dob: str | None = None,
                      card_last4: str | None = None, mobile_last4: str | None = None,
                      father_name: str | None = None, agent_code: str = "coordinator") -> dict[str, Any]: ...
    def is_verified(self, session_id: str, account_id: str) -> bool: ...
    def run_once(self, *, operation_type: str, key: str, payload: dict[str, Any],
                 actor: str, account_id: str | None,
                 fn: Callable[[], dict[str, Any]]) -> dict[str, Any]: ...


#: The unit of work a ``run_once`` call opened, if any.
_AMBIENT: contextvars.ContextVar[Session | None] = contextvars.ContextVar(
    "gateway_ambient_session", default=None)
#: Voice actions written inside the current tool call (linked to its trace afterwards).
ACTIONS_WRITTEN: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar(
    "gateway_actions_written", default=None)


@contextmanager
def _uow() -> Iterator[Session]:
    """The ambient unit of work, or a short session of its own."""
    ambient = _AMBIENT.get()
    if ambient is not None:
        yield ambient
        return
    with session_scope() as session:
        yield session


class ToolFailed(Exception):
    """A write returned ``ok: false``: roll back, keep nothing, return the result."""

    def __init__(self, result: dict[str, Any]):
        super().__init__(result.get("error"))
        self.result = result


class InProcessCmsGateway:
    """Default gateway executing directly against CMS service classes inside session_scope()."""

    # -- one transaction per write --------------------------------------------
    def run_once(self, *, operation_type: str, key: str, payload: dict[str, Any],
                 actor: str, account_id: str | None,
                 fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """Run ``fn`` at most once for ``key``; the business change and the operation
        row commit together or not at all."""
        from cms.services.agent_idempotency import execute_once

        with session_scope() as session:
            token = _AMBIENT.set(session)
            try:
                def work(_op) -> dict[str, Any]:
                    result = fn()
                    if isinstance(result, dict) and result.get("ok") is False:
                        raise ToolFailed(result)
                    return result

                return execute_once(session, operation_type=operation_type, key=key,
                                    payload=payload, actor=actor, account_id=account_id,
                                    fn=work)
            except ToolFailed as failed:
                session.rollback()
                return failed.result
            finally:
                _AMBIENT.reset(token)

    def get_account_view(self, account_id: str) -> dict[str, Any]:
        with _uow() as session:
            return AccountService(session).view(account_id)

    def answer_query(self, account_id: str, query_code: str, params: dict, asked_by: str) -> dict[str, Any]:
        with _uow() as session:
            return QueryService(session).answer(account_id, query_code, params=params, asked_by=asked_by)

    def list_waivable_transactions(
        self, account_id: str, *, fee_type: str | None = None
    ) -> dict[str, Any]:
        from sqlalchemy import select
        from cms.models import FeeCharge, LedgerEntry

        with _uow() as session:
            fc_stmt = select(FeeCharge).where(FeeCharge.account_id == account_id)
            if fee_type:
                fc_stmt = fc_stmt.where(FeeCharge.fee_type == fee_type.upper())
            fees = list(session.scalars(fc_stmt.order_by(FeeCharge.created_at.desc())))

            emi_stmt = (
                select(LedgerEntry)
                .where(
                    LedgerEntry.account_id == account_id,
                    LedgerEntry.ledger_code.in_(("EMI_INTEREST_RECEIVABLE", "EMI_INTEREST")),
                    LedgerEntry.entry_direction == "D",
                )
                .order_by(LedgerEntry.created_at.desc())
                .limit(20)
            )
            emi_entries = list(session.scalars(emi_stmt))
            return {
                "account_id": account_id,
                "fee_charges": [
                    {
                        "fee_charge_id": f.fee_charge_id,
                        "voucher_id": f.voucher_id,
                        "fee_type": f.fee_type,
                        "fee_amount_paise": f.fee_amount_paise,
                        "gst_paise": f.gst_paise,
                        "total_paise": (f.fee_amount_paise or 0) + (f.gst_paise or 0),
                        "status": f.status,
                        "posted_at": f.created_at.isoformat() if f.created_at else None,
                    }
                    for f in fees
                ],
                "emi_interest_entries": [
                    {
                        "entry_id": e.entry_id,
                        "transaction_number": e.transaction_number,
                        "voucher_id": e.voucher_id,
                        "amount_paise": e.billing_amount_paise,
                        "narrative": e.narrative,
                        "transaction_date": e.transaction_date.isoformat() if e.transaction_date else None,
                    }
                    for e in emi_entries
                ],
            }

    def evaluate_sr_policy(
        self, account_id: str, sr_code: str, *, fee_policy_code: str | None = None,
        fee_charge_id: str | None = None, requested_amount_paise: int | None = None
    ) -> dict[str, Any]:
        # a fee type only means something for a fee waiver; models pass a policy code here
        # for other requests, which the engine then reads as "no policy configured"
        if sr_code != "FEE_WAIVER":
            fee_policy_code = None
        with _uow() as session:
            return ServiceRequestPolicyService(session).evaluate(
                account_id,
                sr_code,
                fee_policy_code=fee_policy_code,
                fee_charge_id=fee_charge_id,
                requested_amount_paise=requested_amount_paise,
            )

    def create_service_request(
        self, *, account_id: str, catalogue_code: str, actor: str, description: str,
        parameters: dict, channel: str = "VOICE", override_workflow: str | None = None,
        override_team_code: str | None = None
    ) -> dict[str, Any]:
        with _uow() as session:
            sr = ServiceRequestService(session).create(
                account_id=account_id,
                catalogue_code=catalogue_code,
                actor=actor,
                description=description,
                parameters=parameters,
                channel=channel,
                override_workflow=override_workflow,
                override_team_code=override_team_code,
            )
            return {
                "service_request_id": sr.service_request_id,
                "status": sr.service_request_status,
                "workflow_type": sr.workflow_type,
                "resolution": sr.resolution,
                "response_payload": sr.response_payload,
            }

    def record_ptp(
        self, task_id: str, *, ptp_date: date, ptp_amount_paise: int,
        summary: str, voice_session_id: str | None = None
    ) -> dict[str, Any]:
        with _uow() as session:
            task = CampaignService(session).record_outcome(
                task_id,
                status="PTP_CAPTURED",
                outcome_summary=summary,
                voice_session_id=voice_session_id,
                ptp_date=ptp_date,
                ptp_amount_paise=ptp_amount_paise,
            )
            return {"task_id": task.task_id, "status": task.status}

    def record_voice_action(
        self, session_id: str | None, *, action_type: str, reference_type: str | None,
        reference_id: str | None, description: str, amount_paise: int = 0
    ) -> None:
        if not session_id:
            return
        with _uow() as session:
            if not session.get(VoiceSession, session_id):
                return
            action_id = new("voice_action")
            written = ACTIONS_WRITTEN.get()
            if written is not None:
                written.append(action_id)
            session.add(
                VoiceAction(
                    voice_action_id=action_id,
                    session_id=session_id,
                    action_type=action_type,
                    reference_type=reference_type,
                    reference_id=reference_id,
                    description=description[:240],
                    amount_paise=int(amount_paise or 0),
                    acted_at=datetime.now(timezone.utc),
                )
            )

    def task_account(self, task_id: str) -> str | None:
        from cms.models import OutboundCampaignTask

        with _uow() as session:
            task = session.get(OutboundCampaignTask, task_id)
            return task.account_id if task else None

    def capture_beneficiary(self, task_id: str, *, account_holder_name: str, bank_name: str,
                            account_number: str, ifsc_code: str, account_type: str,
                            actor: str, voice_session_id: str | None) -> dict[str, Any]:
        from cms.services.surplus import SurplusRefundService

        with _uow() as session:
            return SurplusRefundService(session).capture_from_call(
                task_id, account_holder_name=account_holder_name, bank_name=bank_name,
                account_number=account_number, ifsc_code=ifsc_code,
                account_type=account_type, actor=actor, voice_session_id=voice_session_id)

    def submit_dispute_form(self, task_id: str, *, reason_code: str, description: str,
                            card_in_possession: bool | None, merchant_contacted: bool | None,
                            merchant_contact_date: date | None, actor: str,
                            voice_session_id: str | None) -> dict[str, Any]:
        from cms.models import OutboundCampaignTask
        from cms.services.disputes import DisputeService
        from cms.services.ledger import record_operation

        with _uow() as session:
            task = session.get(OutboundCampaignTask, task_id)
            if not task or task.reference_type != "DISPUTE":
                from cms.core.errors import NotFound
                raise NotFound("dispute form task not found", details={"task_id": task_id})
            form = DisputeService(session).submit_form(
                task.reference_id, reason_code=reason_code, description=description,
                card_in_possession=card_in_possession, merchant_contacted=merchant_contacted,
                merchant_contact_date=merchant_contact_date, submitted_by=actor,
                submitted_via="VOICE", voice_session_id=voice_session_id, task_id=task_id)
            record_operation(session, "DISPUTE_FORM_SUBMIT", actor=actor,
                             account_id=task.account_id,
                             payload={"dispute_id": task.reference_id, "task_id": task_id,
                                      "reason_code": form.reason_code},
                             result={"dispute_form_id": form.dispute_form_id})
            return {"dispute_id": task.reference_id, "dispute_form_id": form.dispute_form_id,
                    "reason_code": form.reason_code, "task_status": task.status}

    def mark_session_escalated(self, session_id: str | None, reason: str,
                               target_team: str | None = None) -> None:
        if not session_id:
            return
        with _uow() as session:
            vs = session.get(VoiceSession, session_id)
            if vs:
                vs.escalated = True
                vs.outcome = "ESCALATED"
                vs.state = "ESCALATED"
                where = f" to {target_team}" if target_team else ""
                vs.summary = f"Escalated{where}: {reason}"[:400]

    # -- W3 additions ---------------------------------------------------------
    def create_voice_request(self, **kwargs: Any) -> dict[str, Any]:
        from cms.services.voice_requests import VoiceRequestService

        with _uow() as session:
            created = VoiceRequestService(session).create(**kwargs)
            sr = created["service_request"]
            return {
                "service_request_id": sr.service_request_id,
                "status": sr.service_request_status,
                "workflow_type": sr.workflow_type,
                "resolution": sr.resolution,
                "response_payload": sr.response_payload,
                "evaluation": created["evaluation"],
                "amount_paise": created["amount_paise"],
            }

    def preflight_voice_request(self, **kwargs: Any) -> dict[str, Any]:
        from cms.services.voice_requests import VoiceRequestService

        with _uow() as session:
            return VoiceRequestService(session).preflight(**kwargs)

    def list_cards(self, account_id: str) -> list[dict[str, Any]]:
        from sqlalchemy import select
        from cms.models import Card

        with _uow() as session:
            cards = session.scalars(select(Card).where(Card.account_id == account_id)
                                    .order_by(Card.created_at))
            return [{"card_id": c.card_id, "last4": c.card_last_four_digits,
                     "network": c.card_network, "category": c.card_category,
                     "variant": c.card_variant, "status": c.card_status,
                     "holder_name": c.card_customer_name,
                     "expiry": c.card_expiry_date.strftime("%m/%y")
                     if c.card_expiry_date else None} for c in cards]

    def verify_caller(self, session_id: str, account_id: str, *, dob: str | None = None,
                      card_last4: str | None = None, mobile_last4: str | None = None,
                      father_name: str | None = None, agent_code: str = "coordinator") -> dict[str, Any]:
        from cms.services.verification import VerificationService

        with _uow() as session:
            return VerificationService(session).attempt(
                session_id, account_id, dob=dob or None, card_last4=card_last4 or None,
                mobile_last4=mobile_last4 or None, father_name=father_name or None,
                agent_code=agent_code)

    def is_verified(self, session_id: str, account_id: str) -> bool:
        from cms.services.verification import VerificationService

        with _uow() as session:
            return VerificationService(session).is_verified(session_id, account_id)


DEFAULT_GATEWAY: CmsGateway = InProcessCmsGateway()
