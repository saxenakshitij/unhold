"""Risk and onboarding outbound campaigns: fraud alerts and card activation.

Both are driven by program CAMPAIGN policies, like the other outbound queues.

* ``CAMPAIGN_FRAUD_ALERT`` screens each authorisation as it happens (and again
  in the batch, in case the real-time screen was skipped) for spend that is out
  of character: a large amount that is also a big multiple of the customer's
  usual spend, or a big share of their limit. A hit queues a call asking the
  customer to confirm the transaction. Screening never blocks or fails the
  authorisation itself.
* ``CAMPAIGN_CARD_ACTIVATION`` calls customers whose card was issued some days
  ago and is still not activated.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cms.core import clock
from cms.core.errors import Conflict, NotFound
from cms.core.ids import new
from cms.domain.enums import PolicyCategory
from cms.models import (
    Account,
    AccountLimits,
    Authorisation,
    Card,
    OutboundCampaignTask,
    Program,
)
from cms.services.policy import PolicyEngine
from cms.services.signals import SignalService

logger = logging.getLogger(__name__)

FRAUD_POLICY = "CAMPAIGN_FRAUD_ALERT"
ACTIVATION_POLICY = "CAMPAIGN_CARD_ACTIVATION"
_OPEN = ("QUEUED", "IN_PROGRESS", "NO_ANSWER")


def _inr(paise: int) -> str:
    return f"INR {paise / 100:,.2f}"


class OutreachService:
    def __init__(self, session: Session):
        self.session = session
        self.policies = PolicyEngine(session)

    def _policy(self, program_id: str, code: str):
        return self.policies.optional(program_id, code, category=PolicyCategory.CAMPAIGN.value)

    def _programs(self, program_id: str | None) -> list[Program]:
        stmt = select(Program).where(Program.status == "ACTIVE")
        if program_id:
            stmt = stmt.where(Program.program_id == program_id)
        return list(self.session.scalars(stmt))

    # -- fraud alert ---------------------------------------------------------
    def assess(self, auth: Authorisation, rules: dict[str, Any]) -> str | None:
        """Why this authorisation looks out of character, or None."""
        amount = int(auth.authorisation_amount_paise or 0)
        min_amount = int(rules.get("min_amount_paise") or 0)
        if amount <= 0 or amount < min_amount:
            return None
        reasons = []
        multiple = float(rules.get("multiple_of_average") or 0)
        if multiple > 0:
            lookback = int(rules.get("lookback_days") or 90)
            since = (auth.authorised_at or datetime.now(timezone.utc)) - timedelta(days=lookback)
            count, avg = self.session.execute(
                select(func.count(), func.avg(Authorisation.authorisation_amount_paise)).where(
                    Authorisation.account_id == auth.account_id,
                    Authorisation.authorisation_id != auth.authorisation_id,
                    Authorisation.authorisation_status != "DECLINED",
                    Authorisation.authorised_at >= since)).one()
            if int(count or 0) >= int(rules.get("min_history_txns") or 3) and avg:
                if amount >= multiple * float(avg):
                    reasons.append(f"{amount / float(avg):.1f}x the usual spend of "
                                   f"{_inr(int(avg))}")
            elif rules.get("flag_without_history", True):
                reasons.append("large spend with little history on the account")
        pct = float(rules.get("pct_of_limit") or 0)
        if pct > 0:
            limit = self.session.scalar(select(AccountLimits.account_allocated_limit).where(
                AccountLimits.account_id == auth.account_id)) or 0
            if limit and amount * 100 >= pct * limit:
                reasons.append(f"{amount * 100 / limit:.0f}% of the credit limit")
        mccs = {str(m) for m in (rules.get("high_risk_mccs") or [])}
        if mccs and auth.merchant_category_code in mccs:
            reasons.append(f"high-risk merchant category {auth.merchant_category_code}")
        return "; ".join(reasons) or None

    def screen(self, auth: Authorisation, *,
               as_of: date | None = None) -> OutboundCampaignTask | None:
        """Queue a fraud-alert call for this authorisation if it is out of character."""
        account = self.session.get(Account, auth.account_id)
        if not account:
            return None
        pol = self._policy(account.program_id, FRAUD_POLICY)
        if not pol:
            return None
        if self.session.scalar(select(OutboundCampaignTask.task_id).where(
                OutboundCampaignTask.reference_type == "AUTHORISATION",
                OutboundCampaignTask.reference_id == auth.authorisation_id)):
            return None
        why = self.assess(auth, pol.rules or {})
        if not why:
            return None
        merchant = auth.merchant_name or auth.transaction_channel or "a merchant"
        task = OutboundCampaignTask(
            task_id=new("campaign_task"), program_id=account.program_id,
            account_id=account.account_id, customer_id=account.customer_id,
            campaign_type="FRAUD_ALERT", policy_code=pol.policy_code,
            trigger_reason=f"{_inr(auth.authorisation_amount_paise)} at {merchant}: {why}"[:240],
            amount_due_paise=int(auth.authorisation_amount_paise or 0), status="QUEUED",
            scheduled_for=as_of or clock.today(),
            reference_type="AUTHORISATION", reference_id=auth.authorisation_id)
        self.session.add(task)
        self.session.flush()
        return task

    def screen_safely(self, auth: Authorisation) -> None:
        """Real-time hook: a screening fault must never fail the authorisation.

        Everything up to the decision is a read, and any fault there is caught
        and logged (the batch scan screens the authorisation again later).
        """
        try:
            self.screen(auth)
        except Exception:
            logger.exception("fraud screening failed for %s", auth.authorisation_id)

    def run_fraud_scan(self, *, as_of: date | None = None,
                       program_id: str | None = None) -> list[OutboundCampaignTask]:
        created = []
        for prog in self._programs(program_id):
            pol = self._policy(prog.program_id, FRAUD_POLICY)
            if not pol:
                continue
            hours = int((pol.rules or {}).get("scan_window_hours") or 24)
            since = datetime.now(timezone.utc) - timedelta(hours=hours)
            screened = select(OutboundCampaignTask.reference_id).where(
                OutboundCampaignTask.reference_type == "AUTHORISATION")
            for auth in self.session.scalars(select(Authorisation).where(
                    Authorisation.program_id == prog.program_id,
                    Authorisation.authorisation_status != "DECLINED",
                    Authorisation.authorised_at >= since,
                    Authorisation.authorisation_id.not_in(screened))):
                task = self.screen(auth, as_of=as_of)
                if task:
                    created.append(task)
        return created

    # -- card activation -----------------------------------------------------
    def run_card_activation(self, *, as_of: date | None = None,
                            program_id: str | None = None) -> list[OutboundCampaignTask]:
        today = as_of or clock.today()
        created = []
        held = SignalService(self.session)
        for prog in self._programs(program_id):
            pol = self._policy(prog.program_id, ACTIVATION_POLICY)
            if not pol:
                continue
            rules = pol.rules or {}
            min_days = int(rules.get("min_days_since_issue") or 3)
            max_days = int(rules.get("max_days_since_issue") or 60)
            max_attempts = int(rules.get("max_attempts") or 3)
            newest = datetime.combine(today - timedelta(days=min_days), datetime.max.time(),
                                      tzinfo=timezone.utc)
            oldest = datetime.combine(today - timedelta(days=max_days), datetime.min.time(),
                                      tzinfo=timezone.utc)
            rows = list(self.session.execute(
                select(Card, Account).join(Account, Account.account_id == Card.account_id).where(
                    Card.program_id == prog.program_id, Card.card_status == "ISSUED",
                    Card.card_activation_date.is_(None), Account.account_status == "ACTIVE",
                    Card.created_at <= newest, Card.created_at >= oldest)))
            skip = held.customers_with_active_signal(a.customer_id for _, a in rows)
            for card, acc in rows:
                if acc.customer_id in skip:
                    continue
                tasks = list(self.session.scalars(select(OutboundCampaignTask).where(
                    OutboundCampaignTask.reference_type == "CARD",
                    OutboundCampaignTask.reference_id == card.card_id)))
                if any(t.status in ("QUEUED", "IN_PROGRESS", "CARD_ACTIVATED", "DECLINED")
                       for t in tasks):
                    continue
                if sum(1 for t in tasks if t.status == "NO_ANSWER") >= max_attempts:
                    continue
                created_at = card.created_at
                if created_at and created_at.tzinfo is None:
                    created_at = created_at.replace(tzinfo=timezone.utc)
                age = (today - created_at.date()).days if created_at else min_days
                task = OutboundCampaignTask(
                    task_id=new("campaign_task"), program_id=prog.program_id,
                    account_id=acc.account_id, customer_id=acc.customer_id,
                    campaign_type="CARD_ACTIVATION", policy_code=pol.policy_code,
                    trigger_reason=(f"{card.card_network} card ending {card.card_last_four_digits}"
                                    f" issued {age} days ago, not activated"),
                    status="QUEUED", scheduled_for=today,
                    reference_type="CARD", reference_id=card.card_id)
                self.session.add(task)
                created.append(task)
        self.session.flush()
        return created

    # -- call results --------------------------------------------------------
    def _open_task(self, task_id: str, campaign_type: str) -> OutboundCampaignTask:
        task = self.session.get(OutboundCampaignTask, task_id)
        if not task or task.campaign_type != campaign_type:
            raise NotFound("outbound task not found", details={"task_id": task_id})
        if task.status not in _OPEN:
            raise Conflict("This call is already closed", code="TASK_CLOSED",
                           details={"status": task.status})
        return task

    def confirm_genuine(self, task_id: str, *, actor: str,
                        voice_session_id: str | None = None) -> OutboundCampaignTask:
        task = self._open_task(task_id, "FRAUD_ALERT")
        task.status = "CONFIRMED_GENUINE"
        task.outcome_summary = "Customer confirmed the transaction"
        task.voice_session_id = voice_session_id or task.voice_session_id
        self._record(task, "FRAUD_ALERT_GENUINE", actor)
        return task

    def report_fraud(self, task_id: str, *, actor: str, note: str = "",
                     voice_session_id: str | None = None) -> dict[str, Any]:
        """Block the card for good and open a fraud complaint on the transaction."""
        from cms.services.service_requests import ServiceRequestService

        task = self._open_task(task_id, "FRAUD_ALERT")
        auth = self.session.get(Authorisation, task.reference_id)
        srs = ServiceRequestService(self.session)
        block = None
        if auth and auth.card_id:
            card = self.session.get(Card, auth.card_id)
            if card and card.card_status not in ("PERM_BLOCKED", "EXPIRED"):
                block = srs.create(
                    account_id=task.account_id, catalogue_code="CARD_BLOCK", actor=actor,
                    description="Customer did not recognise a transaction on a fraud-alert call",
                    parameters={"card_id": card.card_id, "mode": "FRAUD",
                                "reason": "Fraud reported by customer"},
                    channel="VOICE")
        complaint = srs.create(
            account_id=task.account_id, catalogue_code="FRAUD", actor=actor,
            description=(note or "Customer did not make this transaction")[:1000],
            parameters={"authorisation_id": task.reference_id,
                        "amount_paise": task.amount_due_paise, "task_id": task_id},
            channel="VOICE")
        task.status = "FRAUD_REPORTED"
        task.service_request_id = complaint.service_request_id
        task.outcome_summary = ("Customer reported fraud; card blocked" if block
                                else "Customer reported fraud")
        task.voice_session_id = voice_session_id or task.voice_session_id
        self._record(task, "FRAUD_ALERT_REPORTED", actor)
        return {"task_id": task.task_id, "status": task.status,
                "complaint_id": complaint.service_request_id,
                "card_block_request_id": block.service_request_id if block else None}

    def activate_card(self, task_id: str, *, actor: str,
                      voice_session_id: str | None = None) -> dict[str, Any]:
        from cms.services.service_requests import ServiceRequestService

        task = self._open_task(task_id, "CARD_ACTIVATION")
        card = self.session.get(Card, task.reference_id)
        if not card or card.account_id != task.account_id:
            raise NotFound("card not found on this account")
        sr = ServiceRequestService(self.session).create(
            account_id=task.account_id, catalogue_code="CARD_ACTIVATION", actor=actor,
            description="Activated on an outbound activation call",
            parameters={"card_id": card.card_id}, channel="VOICE")
        task.status = "CARD_ACTIVATED"
        task.service_request_id = sr.service_request_id
        task.outcome_summary = f"Card ending {card.card_last_four_digits} activated"
        task.voice_session_id = voice_session_id or task.voice_session_id
        self._record(task, "CARD_ACTIVATION_CALL", actor)
        return {"task_id": task.task_id, "status": task.status,
                "service_request_id": sr.service_request_id,
                "card_status": card.card_status, "last_four": card.card_last_four_digits}

    def _record(self, task: OutboundCampaignTask, op: str, actor: str) -> None:
        from cms.services.ledger import record_operation

        record_operation(self.session, op, actor=actor, account_id=task.account_id,
                         payload={"task_id": task.task_id, "reference_id": task.reference_id},
                         result={"status": task.status})
        self.session.flush()
