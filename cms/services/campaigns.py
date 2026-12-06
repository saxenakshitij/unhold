"""Outbound Campaign Selector & Queue Service.

Reads program-scoped CAMPAIGN policies (CAMPAIGN_PRE_DUE_REMINDER and
CAMPAIGN_COLLECTIONS_OTS) and builds deduplicated OutboundCampaignTask queues
for:
1. Pre-Due Payment Reminders (N days before Bill.payment_due_date)
2. Delinquency Bucket Collections & One-Time Settlement (OTS) outreach
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from cms.core import clock
from cms.core.errors import NotFound
from cms.core.ids import new
from cms.domain.enums import PolicyCategory
from cms.models import (Account, Bill, BucketBalance, Customer, Delinquency, Dispute,
                        DisputeForm, LedgerEntry, OutboundCampaignTask, Program,
                        ServiceRequest)
from cms.services.policy import PolicyEngine


class CampaignService:
    def __init__(self, session: Session):
        self.session = session
        self.policies = PolicyEngine(session)

    def _programs(self, program_id: str | None = None) -> list[Program]:
        stmt = select(Program).where(Program.status == "ACTIVE")
        if program_id:
            stmt = stmt.where(Program.program_id == program_id)
        return list(self.session.scalars(stmt))

    def _care_held(self, customer_ids) -> set[str]:
        """Customers with an open bereavement/vulnerability signal: not called to sell or collect."""
        from cms.services.signals import SignalService

        return SignalService(self.session).customers_with_active_signal(customer_ids)

    def _already_queued(self, account_id: str, campaign_type: str, for_date: date) -> bool:
        existing = self.session.scalar(
            select(OutboundCampaignTask).where(
                OutboundCampaignTask.account_id == account_id,
                OutboundCampaignTask.campaign_type == campaign_type,
                OutboundCampaignTask.scheduled_for == for_date,
                OutboundCampaignTask.status.in_(["QUEUED", "IN_PROGRESS"]),
            )
        )
        return existing is not None

    def run_pre_due_campaign(
        self,
        *,
        as_of: date | None = None,
        program_id: str | None = None,
        include_within_window: bool = False,
    ) -> list[OutboundCampaignTask]:
        today = as_of or clock.today()
        created: list[OutboundCampaignTask] = []

        for prog in self._programs(program_id):
            pol = self.policies.optional(
                prog.program_id,
                "CAMPAIGN_PRE_DUE_REMINDER",
                category=PolicyCategory.CAMPAIGN.value,
            )
            if not pol:
                continue
            rules = pol.rules or {}
            days_before = [int(d) for d in (rules.get("days_before_due") or [5, 2, 0])]
            max_window = max(days_before) if days_before else 5
            min_unpaid = int(rules.get("min_unpaid_amount_paise") or 0)

            already_queued_ids = set(
                self.session.scalars(
                    select(OutboundCampaignTask.account_id).where(
                        OutboundCampaignTask.program_id == prog.program_id,
                        OutboundCampaignTask.campaign_type == "PRE_DUE_REMINDER",
                        OutboundCampaignTask.scheduled_for == today,
                        OutboundCampaignTask.status.in_(["QUEUED", "IN_PROGRESS"]),
                    )
                )
            )
            max_due = today + timedelta(days=max_window)
            rows = list(
                self.session.execute(
                    select(Bill, Account)
                    .join(Account, Bill.account_id == Account.account_id)
                    .where(
                        Account.program_id == prog.program_id,
                        Account.account_status == "ACTIVE",
                        Bill.bill_status.in_(["UNPAID", "MINIMUM_PAID", "GENERATED", "PARTIALLY_PAID"]),
                        Bill.payment_due_date >= today,
                        Bill.payment_due_date <= max_due,
                    )
                    .order_by(Bill.payment_due_date.asc())
                )
            )
            seen_accounts: set[str] = set(already_queued_ids)
            held = self._care_held(acc.customer_id for _, acc in rows)
            for bill, acc in rows:
                if acc.account_id in seen_accounts or acc.customer_id in held:
                    continue
                remaining = max(0, int(bill.total_amount_due_paise or 0) - int(bill.amount_paid_paise or 0))
                if remaining < min_unpaid or remaining <= 0:
                    continue
                delta = (bill.payment_due_date - today).days
                matched = (0 <= delta <= max_window) if include_within_window else (delta in days_before)
                if not matched:
                    continue
                task = OutboundCampaignTask(
                    task_id=new("campaign_task"),
                    program_id=prog.program_id,
                    account_id=acc.account_id,
                    customer_id=acc.customer_id,
                    campaign_type="PRE_DUE_REMINDER",
                    policy_code=pol.policy_code,
                    trigger_reason=(
                        f"Payment due in {delta} day(s) on {bill.payment_due_date.isoformat()} "
                        f"(Unpaid INR {remaining / 100:,.2f})"
                    ),
                    delinquency_bucket="CURRENT",
                    dpd=0,
                    due_date=bill.payment_due_date,
                    amount_due_paise=remaining,
                    ots_eligible=False,
                    status="QUEUED",
                    scheduled_for=today,
                )
                self.session.add(task)
                created.append(task)
                seen_accounts.add(acc.account_id)
        self.session.flush()
        return created

    def run_collections_campaign(
        self,
        *,
        as_of: date | None = None,
        program_id: str | None = None,
    ) -> list[OutboundCampaignTask]:
        today = as_of or clock.today()
        created: list[OutboundCampaignTask] = []

        for prog in self._programs(program_id):
            pol = self.policies.optional(
                prog.program_id,
                "CAMPAIGN_COLLECTIONS_OTS",
                category=PolicyCategory.CAMPAIGN.value,
            )
            if not pol:
                continue
            rules = pol.rules or {}
            target_buckets = set(rules.get("target_buckets") or [])
            ots_buckets = set(rules.get("ots_eligible_buckets") or [])
            ots_min_dpd = int(rules.get("ots_min_dpd") or 60)
            min_overdue = int(rules.get("min_overdue_paise") or 0)

            already_queued_ids = set(
                self.session.scalars(
                    select(OutboundCampaignTask.account_id).where(
                        OutboundCampaignTask.program_id == prog.program_id,
                        OutboundCampaignTask.campaign_type == "COLLECTIONS_OTS",
                        OutboundCampaignTask.scheduled_for == today,
                        OutboundCampaignTask.status.in_(["QUEUED", "IN_PROGRESS"]),
                    )
                )
            )
            stmt = (
                select(Delinquency, Account)
                .join(Account, Delinquency.account_id == Account.account_id)
                .where(
                    Account.program_id == prog.program_id,
                    Delinquency.dpd > 0,
                )
            )
            if target_buckets:
                stmt = stmt.where(Delinquency.bucket.in_(target_buckets))
            rows = list(self.session.execute(stmt))
            acc_ids = [acc.account_id for _, acc in rows if acc.account_id not in already_queued_ids]
            bucket_totals: dict[str, int] = {}
            if acc_ids:
                for aid, tot in self.session.execute(
                    select(BucketBalance.account_id, func.coalesce(func.sum(BucketBalance.total_paise), 0))
                    .where(BucketBalance.account_id.in_(acc_ids))
                    .group_by(BucketBalance.account_id)
                ):
                    bucket_totals[aid] = int(tot or 0)
            held = self._care_held(acc.customer_id for _, acc in rows)
            for delinq, acc in rows:
                if acc.account_id in already_queued_ids or acc.customer_id in held:
                    continue
                overdue = max(int(delinq.overdue_amount_paise or 0), bucket_totals.get(acc.account_id, 0))
                if overdue < min_overdue or overdue <= 0:
                    continue
                ots_eligible = (delinq.bucket in ots_buckets) or (int(delinq.dpd) >= ots_min_dpd)
                task = OutboundCampaignTask(
                    task_id=new("campaign_task"),
                    program_id=prog.program_id,
                    account_id=acc.account_id,
                    customer_id=acc.customer_id,
                    campaign_type="COLLECTIONS_OTS",
                    policy_code=pol.policy_code,
                    trigger_reason=(
                        f"Delinquent in {delinq.bucket} ({delinq.dpd} DPD, "
                        f"overdue INR {overdue / 100:,.2f})"
                        + (" · OTS Eligible" if ots_eligible else "")
                    ),
                    delinquency_bucket=delinq.bucket,
                    dpd=int(delinq.dpd),
                    due_date=delinq.oldest_due_date,
                    amount_due_paise=overdue,
                    ots_eligible=ots_eligible,
                    status="QUEUED",
                    scheduled_for=today,
                )
                self.session.add(task)
                created.append(task)
        self.session.flush()
        return created

    # -- surplus refund ----------------------------------------------------
    def surplus_age(self, account_id: str, as_of: date | None = None) -> tuple[int, int]:
        """(surplus balance, days since the balance last rose above zero)."""
        today = as_of or clock.today()
        rows = list(self.session.execute(
            select(LedgerEntry.value_date, LedgerEntry.entry_direction,
                   LedgerEntry.transaction_amount_paise)
            .where(LedgerEntry.account_id == account_id, LedgerEntry.ledger_code == "SURPLUS",
                   LedgerEntry.value_date <= today)
            .order_by(LedgerEntry.value_date, LedgerEntry.posted_at)))
        balance, since = 0, None
        for value_date, direction, amount in rows:
            before = balance
            balance += int(amount or 0) if direction == "C" else -int(amount or 0)
            if before <= 0 < balance:
                since = value_date
            elif balance <= 0:
                since = None
        if balance <= 0 or since is None:
            return max(balance, 0), 0
        return balance, (today - since).days

    def run_surplus_refund_campaign(self, *, as_of: date | None = None,
                                    program_id: str | None = None,
                                    account_ids: list[str] | None = None
                                    ) -> list[OutboundCampaignTask]:
        today = as_of or clock.today()
        created: list[OutboundCampaignTask] = []
        for prog in self._programs(program_id):
            pol = self.policies.optional(prog.program_id, "CAMPAIGN_SURPLUS_REFUND",
                                         category=PolicyCategory.CAMPAIGN.value)
            if not pol:
                continue
            rules = pol.rules or {}
            min_age = int(rules.get("min_surplus_age_days") or 7)
            min_amt = int(rules.get("min_surplus_paise") or 0)
            max_attempts = int(rules.get("max_attempts") or 3)
            # One grouped query finds the accounts in surplus; only those are aged.
            signed = case((LedgerEntry.entry_direction == "C", LedgerEntry.transaction_amount_paise),
                          else_=-LedgerEntry.transaction_amount_paise)
            in_surplus = (select(LedgerEntry.account_id)
                          .where(LedgerEntry.ledger_code == "SURPLUS",
                                 LedgerEntry.value_date <= today)
                          .group_by(LedgerEntry.account_id)
                          .having(func.sum(signed) >= max(min_amt, 1)))
            stmt = select(Account).where(Account.program_id == prog.program_id,
                                         Account.account_status == "ACTIVE",
                                         Account.account_id.in_(in_surplus))
            if account_ids is not None:
                stmt = stmt.where(Account.account_id.in_(account_ids))
            accounts = self.session.scalars(stmt)
            for acc in accounts:
                balance, age = self.surplus_age(acc.account_id, today)
                if balance < max(min_amt, 1) or age < min_age:
                    continue
                if self._open_reference_task(acc.account_id, "SURPLUS_REFUND", max_attempts):
                    continue
                open_withdrawal = self.session.scalar(select(ServiceRequest).where(
                    ServiceRequest.account_id == acc.account_id,
                    ServiceRequest.catalogue_code == "SURPLUS_WITHDRAWAL",
                    ServiceRequest.service_request_status.in_(
                        ["OPEN", "PENDING_APPROVAL", "IN_PROGRESS"])))
                if open_withdrawal:
                    continue
                task = OutboundCampaignTask(
                    task_id=new("campaign_task"), program_id=prog.program_id,
                    account_id=acc.account_id, customer_id=acc.customer_id,
                    campaign_type="SURPLUS_REFUND", policy_code=pol.policy_code,
                    trigger_reason=(f"Surplus INR {balance / 100:,.2f} unused for {age} days "
                                    f"(threshold {min_age})"),
                    amount_due_paise=balance, status="QUEUED", scheduled_for=today,
                    reference_type="SURPLUS", reference_id=acc.account_id)
                self.session.add(task)
                created.append(task)
        self.session.flush()
        return created

    # -- dispute form -------------------------------------------------------
    def queue_dispute_form(self, dispute: Dispute, *, as_of: date | None = None
                           ) -> OutboundCampaignTask | None:
        """Queue the form call for a newly opened dispute, if the program asks for one."""
        account = self.session.get(Account, dispute.account_id)
        if not account:
            return None
        pol = self.policies.optional(account.program_id, "CAMPAIGN_DISPUTE_FORM",
                                     category=PolicyCategory.CAMPAIGN.value)
        if not pol or dispute.dispute_status != "OPEN":
            return None
        if self.session.scalar(select(DisputeForm).where(
                DisputeForm.dispute_id == dispute.dispute_id)):
            return None
        existing = self.session.scalar(select(OutboundCampaignTask).where(
            OutboundCampaignTask.reference_type == "DISPUTE",
            OutboundCampaignTask.reference_id == dispute.dispute_id,
            OutboundCampaignTask.status.in_(["QUEUED", "IN_PROGRESS", "NO_ANSWER"])))
        if existing:
            return None
        task = OutboundCampaignTask(
            task_id=new("campaign_task"), program_id=account.program_id,
            account_id=account.account_id, customer_id=account.customer_id,
            campaign_type="DISPUTE_FORM", policy_code=pol.policy_code,
            trigger_reason=(f"Dispute #{dispute.dispute_number or dispute.dispute_id} for "
                            f"INR {dispute.amount_paise / 100:,.2f} needs its form"
                            + (f": {dispute.reason}" if dispute.reason else ""))[:240],
            amount_due_paise=dispute.amount_paise, status="QUEUED",
            scheduled_for=as_of or clock.today(),
            reference_type="DISPUTE", reference_id=dispute.dispute_id)
        self.session.add(task)
        self.session.flush()
        return task

    def run_dispute_form_campaign(self, *, as_of: date | None = None,
                                  program_id: str | None = None) -> list[OutboundCampaignTask]:
        stmt = select(Dispute).where(Dispute.dispute_status == "OPEN")
        if program_id:
            stmt = stmt.join(Account, Account.account_id == Dispute.account_id).where(
                Account.program_id == program_id)
        created = []
        for dispute in self.session.scalars(stmt):
            task = self.queue_dispute_form(dispute, as_of=as_of)
            if task:
                created.append(task)
        return created

    def _open_reference_task(self, account_id: str, campaign_type: str,
                             max_attempts: int) -> bool:
        rows = list(self.session.scalars(select(OutboundCampaignTask).where(
            OutboundCampaignTask.account_id == account_id,
            OutboundCampaignTask.campaign_type == campaign_type)))
        if any(r.status in ("QUEUED", "IN_PROGRESS") for r in rows):
            return True
        if any(r.status in ("BANK_DETAILS_CAPTURED", "DECLINED") for r in rows):
            return True
        return sum(1 for r in rows if r.status == "NO_ANSWER") >= max_attempts

    def run_all(
        self,
        *,
        as_of: date | None = None,
        program_id: str | None = None,
        include_within_window: bool = False,
    ) -> dict[str, Any]:
        pre_due = self.run_pre_due_campaign(
            as_of=as_of, program_id=program_id, include_within_window=include_within_window
        )
        collections = self.run_collections_campaign(as_of=as_of, program_id=program_id)
        surplus = self.run_surplus_refund_campaign(as_of=as_of, program_id=program_id)
        disputes = self.run_dispute_form_campaign(as_of=as_of, program_id=program_id)
        from cms.services.offers import OfferService
        from cms.services.outreach import OutreachService

        outreach = OutreachService(self.session)
        fraud = outreach.run_fraud_scan(as_of=as_of, program_id=program_id)
        activation = outreach.run_card_activation(as_of=as_of, program_id=program_id)
        offers = OfferService(self.session).expire_stale(as_of=as_of)
        everything = pre_due + collections + surplus + disputes + fraud + activation
        return {
            "pre_due_created": len(pre_due),
            "collections_created": len(collections),
            "surplus_refund_created": len(surplus),
            "dispute_form_created": len(disputes),
            "fraud_alert_created": len(fraud),
            "card_activation_created": len(activation),
            "offers_expired": offers,
            "tasks": [self.serialize(t) for t in everything],
        }

    def list_tasks(
        self,
        *,
        campaign_type: str | None = None,
        status: str | None = None,
        account_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        stmt = select(OutboundCampaignTask)
        if campaign_type:
            stmt = stmt.where(OutboundCampaignTask.campaign_type == campaign_type.upper())
        if status:
            stmt = stmt.where(OutboundCampaignTask.status == status.upper())
        if account_id:
            stmt = stmt.where(OutboundCampaignTask.account_id == account_id)
        rows = list(
            self.session.scalars(
                stmt.order_by(OutboundCampaignTask.created_at.desc()).limit(limit)
            )
        )
        return self.serialize_many(rows)

    def serialize_many(self, rows: list[OutboundCampaignTask]) -> list[dict[str, Any]]:
        if not rows:
            return []
        cust_ids = {r.customer_id for r in rows}
        prog_ids = {r.program_id for r in rows}
        customers = {
            c.customer_id: c
            for c in self.session.scalars(select(Customer).where(Customer.customer_id.in_(cust_ids)))
        }
        programs = {
            p.program_id: p
            for p in self.session.scalars(select(Program).where(Program.program_id.in_(prog_ids)))
        }
        return [
            self.serialize(r, customer=customers.get(r.customer_id), program=programs.get(r.program_id))
            for r in rows
        ]

    def record_outcome(
        self,
        task_id: str,
        *,
        status: str,
        outcome_summary: str,
        voice_session_id: str | None = None,
        ptp_date: date | None = None,
        ptp_amount_paise: int | None = None,
        service_request_id: str | None = None,
    ) -> OutboundCampaignTask:
        task = self.session.get(OutboundCampaignTask, task_id)
        if not task:
            raise NotFound("outbound campaign task not found", details={"task_id": task_id})
        task.status = status.upper()
        task.outcome_summary = outcome_summary
        if voice_session_id:
            task.voice_session_id = voice_session_id
        if ptp_date:
            task.ptp_date = ptp_date
        if ptp_amount_paise is not None:
            task.ptp_amount_paise = int(ptp_amount_paise)
        if service_request_id:
            task.service_request_id = service_request_id
        self.session.flush()
        return task

    def serialize(
        self,
        t: OutboundCampaignTask,
        *,
        customer: Customer | None = None,
        program: Program | None = None,
    ) -> dict[str, Any]:
        cust = customer or self.session.get(Customer, t.customer_id)
        prog = program or self.session.get(Program, t.program_id)
        return {
            "task_id": t.task_id,
            "program_id": t.program_id,
            "program_name": prog.program_name if prog else t.program_id,
            "account_id": t.account_id,
            "customer_id": t.customer_id,
            "customer_name": cust.customer_full_name if cust else t.customer_id,
            "customer_mobile": cust.customer_mobile_number if cust else None,
            "campaign_type": t.campaign_type,
            "policy_code": t.policy_code,
            "trigger_reason": t.trigger_reason,
            "delinquency_bucket": t.delinquency_bucket,
            "dpd": t.dpd,
            "due_date": t.due_date.isoformat() if t.due_date else None,
            "amount_due_paise": t.amount_due_paise,
            "ots_eligible": t.ots_eligible,
            "status": t.status,
            "voice_session_id": t.voice_session_id,
            "ptp_date": t.ptp_date.isoformat() if t.ptp_date else None,
            "ptp_amount_paise": t.ptp_amount_paise,
            "service_request_id": t.service_request_id,
            "outcome_summary": t.outcome_summary,
            "scheduled_for": t.scheduled_for.isoformat() if t.scheduled_for else None,
            "reference_type": t.reference_type,
            "reference_id": t.reference_id,
            "attempts": t.attempts or 0,
            "created_at": t.created_at.isoformat() if t.created_at else None,
        }
