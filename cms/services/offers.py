"""Pre-approved offers: credit limit increase, EMI conversion and personal loan.

An offer can only be generated under the program's OFFER policy for its type.
The policy's eligibility checks are the same ones service requests use, so
"who qualifies" reads the same everywhere; the policy also sets how the offer
is sized and how long it stays open. Generated offers can then be sent to an
outbound campaign (OFFER_INTIMATION), and an accepted offer is booked through
the normal request path, so it leaves the same audit trail as any other change.

Customers with an active bereavement or vulnerability signal are never offered
credit.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cms.core import clock
from cms.core.errors import ApiError, Conflict, NotFound, PolicyDenied, ValidationFailed
from cms.core.ids import new
from cms.domain.enums import PolicyCategory
from cms.models import (
    Account,
    AccountLimits,
    Customer,
    LedgerEntry,
    Loan,
    Offer,
    OutboundCampaignTask,
    Program,
)
from cms.services.policy import PolicyEngine
from cms.services.signals import SignalService

OFFER_TYPES: dict[str, dict[str, str]] = {
    "CREDIT_LIMIT_INCREASE": {"policy_code": "OFFER_CREDIT_LIMIT_INCREASE",
                              "label": "Credit limit increase", "sr_code": "LIMIT_INCREASE"},
    "EMI_CONVERSION": {"policy_code": "OFFER_EMI_CONVERSION",
                       "label": "EMI conversion", "sr_code": "LOAN_CONVERSION"},
    "PERSONAL_LOAN": {"policy_code": "OFFER_PERSONAL_LOAN",
                      "label": "Personal loan", "sr_code": "PERSONAL_LOAN"},
}
OPEN_OFFER_STATUSES = ("GENERATED", "QUEUED")
SIZE_SKIPS = {
    "NO_LIMIT": "No credit limit",
    "INCREASE_TOO_SMALL": "Increase below the policy minimum",
    "NO_ELIGIBLE_PURCHASE": "No recent purchase large enough",
    "NO_LOAN_PROGRAM": "Loan program not available",
    "AMOUNT_TOO_SMALL": "Loan amount below the policy minimum",
}
MAX_BATCH = 5000


def _round_down(value: int, step: int) -> int:
    return value - value % step if step > 0 else value


def validate_offer_rules(rules: dict[str, Any]) -> None:
    """Policy validator for the OFFER category."""
    otype = str(rules.get("offer_type") or "").upper()
    if otype not in OFFER_TYPES:
        raise ValidationFailed("offer policy needs offer_type " + ", ".join(OFFER_TYPES),
                               code="BAD_OFFER_POLICY")
    if int(rules.get("validity_days") or 0) < 1:
        raise ValidationFailed("offer policy needs validity_days of at least 1",
                               code="BAD_OFFER_POLICY")
    gating = rules.get("gating_criteria")
    if gating is not None and not isinstance(gating, dict):
        raise ValidationFailed("gating_criteria must be an object", code="BAD_OFFER_POLICY")
    if otype == "CREDIT_LIMIT_INCREASE":
        pct = float(rules.get("increase_pct") or 0)
        if not 0 < pct <= 200:
            raise ValidationFailed("increase_pct must be between 1 and 200",
                                   code="BAD_OFFER_POLICY")
    if otype == "EMI_CONVERSION":
        tenures = rules.get("tenure_months")
        if (not isinstance(tenures, list) or not tenures
                or not all(isinstance(t, int) and 1 <= t <= 120 for t in tenures)):
            raise ValidationFailed("EMI offer needs a tenure_months list of whole months",
                                   code="BAD_OFFER_POLICY")
        if int(rules.get("min_txn_amount_paise") or 0) < 100:
            raise ValidationFailed("EMI offer needs min_txn_amount_paise",
                                   code="BAD_OFFER_POLICY")
    if otype == "PERSONAL_LOAN":
        if not rules.get("target_program_code"):
            raise ValidationFailed("personal loan offer needs target_program_code",
                                   code="BAD_OFFER_POLICY")
        lo, hi = int(rules.get("min_amount_paise") or 0), int(rules.get("max_amount_paise") or 0)
        if lo < 100 or hi < lo:
            raise ValidationFailed("personal loan offer needs min_amount_paise <= max_amount_paise",
                                   code="BAD_OFFER_POLICY")
        if int(rules.get("tenure_months") or 0) < 1:
            raise ValidationFailed("personal loan offer needs tenure_months",
                                   code="BAD_OFFER_POLICY")


class OfferService:
    def __init__(self, session: Session):
        self.session = session
        self.policies = PolicyEngine(session)

    # -- policy ---------------------------------------------------------------
    def policy(self, program_id: str, offer_type: str):
        meta = OFFER_TYPES.get(offer_type)
        if not meta:
            raise ValidationFailed("unknown offer type", code="BAD_OFFER_TYPE",
                                   details={"allowed": list(OFFER_TYPES)})
        return self.policies.optional(program_id, meta["policy_code"],
                                      category=PolicyCategory.OFFER.value)

    def types(self, program_id: str | None = None) -> list[dict[str, Any]]:
        """Which offer types each active program has a policy for."""
        stmt = select(Program).where(Program.status == "ACTIVE")
        if program_id:
            stmt = stmt.where(Program.program_id == program_id)
        out = []
        for prog in self.session.scalars(stmt.order_by(Program.program_name)):
            for otype, meta in OFFER_TYPES.items():
                pol = self.policy(prog.program_id, otype)
                if not pol:
                    continue
                rules = pol.rules or {}
                out.append({"program_id": prog.program_id, "program_name": prog.program_name,
                            "offer_type": otype, "label": meta["label"],
                            "policy_code": pol.policy_code,
                            "policy_version": pol.policy_version,
                            "validity_days": int(rules.get("validity_days") or 0),
                            "gating_criteria": rules.get("gating_criteria") or {},
                            "agent_instructions": rules.get("agent_instructions")})
        return out

    # -- generate -------------------------------------------------------------
    def generate(self, program_id: str, offer_type: str, *, actor: str,
                 account_ids: list[str] | None = None,
                 as_of: date | None = None) -> dict[str, Any]:
        from cms.services.sr_policy import ServiceRequestPolicyService

        offer_type = str(offer_type or "").upper()
        program = self.session.get(Program, program_id)
        if not program:
            raise NotFound("program not found", details={"program_id": program_id})
        pol = self.policy(program_id, offer_type)
        if not pol:
            raise PolicyDenied(
                f"{program.program_name} has no {OFFER_TYPES[offer_type]['label'].lower()} "
                "offer policy, so these offers cannot be generated",
                code="OFFER_POLICY_MISSING",
                details={"program_id": program_id, "offer_type": offer_type,
                         "policy_code": OFFER_TYPES[offer_type]["policy_code"]})
        rules = pol.rules or {}
        today = as_of or clock.today()
        self.expire_stale(as_of=today)

        stmt = select(Account).where(Account.program_id == program_id,
                                     Account.account_status == "ACTIVE")
        if account_ids:
            stmt = stmt.where(Account.account_id.in_(account_ids))
        accounts = list(self.session.scalars(stmt.limit(MAX_BATCH)))
        held = SignalService(self.session).customers_with_active_signal(
            a.customer_id for a in accounts)
        open_ids = set(self.session.scalars(select(Offer.account_id).where(
            Offer.program_id == program_id, Offer.offer_type == offer_type,
            Offer.status.in_(OPEN_OFFER_STATUSES))))
        sr_policy = ServiceRequestPolicyService(self.session)
        gating = rules.get("gating_criteria") or {}
        sr_code = OFFER_TYPES[offer_type]["sr_code"]
        batch_id = new("offer_batch")
        created: list[Offer] = []
        skipped: dict[str, int] = {}

        def skip(reason: str) -> None:
            skipped[reason] = skipped.get(reason, 0) + 1

        for account in accounts:
            if account.customer_id in held:
                skip("Customer needs care")
                continue
            if account.account_id in open_ids:
                skip("Already has an open offer")
                continue
            if gating:
                facts = sr_policy.account_facts(account, as_of=today)
                checks, failures = sr_policy.gating_checks(account, sr_code, gating, facts)
                if failures:
                    first = next((c for c in checks if not c["passed"]), None)
                    skip(f"Not eligible: {first['label']}" if first else "Not eligible")
                    continue
            sized = self._size(offer_type, account, rules, today)
            if isinstance(sized, str):
                skip(SIZE_SKIPS.get(sized, sized))
                continue
            offer = Offer(
                offer_id=new("offer"), program_id=program_id, account_id=account.account_id,
                customer_id=account.customer_id, offer_type=offer_type,
                policy_code=pol.policy_code, policy_version=pol.policy_version,
                batch_id=batch_id, status="GENERATED",
                valid_until=today + timedelta(days=int(rules.get("validity_days") or 30)),
                generated_by=actor, **sized)
            self.session.add(offer)
            created.append(offer)
        self.session.flush()
        from cms.services.ledger import record_operation

        record_operation(self.session, "OFFER_GENERATE", actor=actor, account_id=None,
                         payload={"program_id": program_id, "offer_type": offer_type,
                                  "policy_code": pol.policy_code},
                         result={"batch_id": batch_id, "created": len(created),
                                 "skipped": skipped})
        return {"batch_id": batch_id, "offer_type": offer_type, "program_id": program_id,
                "policy_code": pol.policy_code, "created": len(created),
                "considered": len(accounts), "skipped": skipped,
                "offers": self.serialize_many(created)}

    def _size(self, offer_type: str, account: Account, rules: dict,
              today: date) -> dict[str, Any] | str:
        limits = self.session.scalar(select(AccountLimits).where(
            AccountLimits.account_id == account.account_id))
        limit = int(limits.account_allocated_limit or 0) if limits else 0
        if offer_type == "CREDIT_LIMIT_INCREASE":
            if limit <= 0:
                return "NO_LIMIT"
            raw = int(limit * float(rules.get("increase_pct") or 0) / 100)
            raw = min(raw, int(rules.get("max_increase_paise") or raw))
            inc = _round_down(raw, int(rules.get("round_to_paise") or 100000))
            if inc < int(rules.get("min_increase_paise") or 1):
                return "INCREASE_TOO_SMALL"
            return {"amount_paise": inc, "current_limit_paise": limit,
                    "terms": {"new_limit_paise": limit + inc,
                              "increase_pct": rules.get("increase_pct")}}
        if offer_type == "EMI_CONVERSION":
            entry = self._best_emi_candidate(account.account_id, rules, today)
            if not entry:
                return "NO_ELIGIBLE_PURCHASE"
            tenures = [int(t) for t in rules.get("tenure_months") or [6]]
            default = int(rules.get("default_tenure_months") or tenures[0])
            rate = self._loan_rate(account.program_id, default)
            return {"amount_paise": int(entry.transaction_amount_paise),
                    "tenure_months": default, "rate_pct_annual": rate,
                    "reference_type": "LEDGER_ENTRY", "reference_id": entry.entry_id,
                    "terms": {"tenure_options": tenures,
                              "merchant": entry.merchant_name or entry.narrative,
                              "transaction_date": entry.value_date.isoformat()
                              if entry.value_date else None}}
        if offer_type == "PERSONAL_LOAN":
            target = self._target_program(account, rules)
            if not target:
                return "NO_LOAN_PROGRAM"
            pct = float(rules.get("amount_pct_of_limit") or 100)
            amount = int(limit * pct / 100) if limit else int(rules["max_amount_paise"])
            amount = min(amount, int(rules["max_amount_paise"]))
            amount = _round_down(amount, int(rules.get("round_to_paise") or 1000000))
            if amount < int(rules["min_amount_paise"]):
                return "AMOUNT_TOO_SMALL"
            tenure = int(rules["tenure_months"])
            return {"amount_paise": amount, "tenure_months": tenure,
                    "rate_pct_annual": self._loan_rate(target.program_id, tenure),
                    "current_limit_paise": limit or None,
                    "terms": {"target_program_id": target.program_id,
                              "target_program_name": target.program_name}}
        return "UNKNOWN_TYPE"

    def _best_emi_candidate(self, account_id: str, rules: dict, today: date):
        converted: set[str] = set()
        for ids in self.session.scalars(select(Loan.source_entry_ids).where(
                Loan.account_id == account_id, Loan.source_entry_ids.is_not(None))):
            converted.update(ids or [])
        oldest = today - timedelta(days=int(rules.get("max_txn_age_days") or 30))
        rows = self.session.scalars(select(LedgerEntry).where(
            LedgerEntry.account_id == account_id, LedgerEntry.ledger_code == "PRINCIPAL",
            LedgerEntry.entry_direction == "D", LedgerEntry.component == "PURCHASE",
            LedgerEntry.reversal_of.is_(None), LedgerEntry.is_billed.is_(False),
            LedgerEntry.transaction_amount_paise >= int(rules.get("min_txn_amount_paise") or 0),
            LedgerEntry.value_date >= oldest)
            .order_by(LedgerEntry.transaction_amount_paise.desc()))
        return next((e for e in rows if e.entry_id not in converted), None)

    def _loan_rate(self, program_id: str, tenure: int) -> float | None:
        from cms.services.loans import LoanService

        loans = LoanService(self.session)
        pol = self.policies.loan_policy(program_id)
        if not pol:
            return None
        try:
            return round(loans.rate_for(pol, tenure, program_id) / 100, 2)
        except ApiError:  # tenure not on the loan policy's rate card
            return None

    def _target_program(self, account: Account, rules: dict) -> Program | None:
        source = self.session.get(Program, account.program_id)
        return self.session.scalar(select(Program).where(
            Program.client_id == source.client_id,
            Program.programme_code == str(rules.get("target_program_code")),
            Program.status == "ACTIVE")) if source else None

    # -- campaign -------------------------------------------------------------
    def queue_calls(self, *, actor: str, offer_ids: list[str] | None = None,
                    batch_id: str | None = None, program_id: str | None = None,
                    offer_type: str | None = None,
                    as_of: date | None = None) -> dict[str, Any]:
        """Queue an outbound OFFER_INTIMATION call for each generated offer."""
        stmt = select(Offer).where(Offer.status == "GENERATED")
        if offer_ids:
            stmt = stmt.where(Offer.offer_id.in_(offer_ids))
        if batch_id:
            stmt = stmt.where(Offer.batch_id == batch_id)
        if program_id:
            stmt = stmt.where(Offer.program_id == program_id)
        if offer_type:
            stmt = stmt.where(Offer.offer_type == offer_type.upper())
        if not (offer_ids or batch_id or program_id or offer_type):
            raise ValidationFailed("Choose the offers to call about", code="NO_OFFERS_SELECTED")
        today = as_of or clock.today()
        offers = [o for o in self.session.scalars(stmt.limit(MAX_BATCH))
                  if o.valid_until >= today]
        held = SignalService(self.session).customers_with_active_signal(
            o.customer_id for o in offers)
        queued, skipped = [], 0
        for offer in offers:
            if offer.customer_id in held:
                skipped += 1
                continue
            task = OutboundCampaignTask(
                task_id=new("campaign_task"), program_id=offer.program_id,
                account_id=offer.account_id, customer_id=offer.customer_id,
                campaign_type="OFFER_INTIMATION", policy_code=offer.policy_code,
                trigger_reason=self.headline(offer)[:240],
                amount_due_paise=offer.amount_paise, status="QUEUED", scheduled_for=today,
                reference_type="OFFER", reference_id=offer.offer_id)
            self.session.add(task)
            offer.status = "QUEUED"
            offer.task_id = task.task_id
            queued.append(task)
        self.session.flush()
        from cms.services.ledger import record_operation

        record_operation(self.session, "OFFER_CAMPAIGN", actor=actor, account_id=None,
                         payload={"batch_id": batch_id, "program_id": program_id,
                                  "offer_type": offer_type, "offer_ids": offer_ids},
                         result={"queued": len(queued), "skipped_for_care": skipped})
        return {"queued": len(queued), "skipped_for_care": skipped,
                "task_ids": [t.task_id for t in queued]}

    # -- decisions ------------------------------------------------------------
    def _open(self, offer_id: str, as_of: date | None = None) -> Offer:
        offer = self.session.get(Offer, offer_id)
        if not offer:
            raise NotFound("offer not found", details={"offer_id": offer_id})
        if offer.status not in OPEN_OFFER_STATUSES:
            raise Conflict(f"This offer is already {offer.status.lower()}",
                           code="OFFER_CLOSED", details={"status": offer.status})
        if offer.valid_until < (as_of or clock.today()):
            offer.status = "EXPIRED"
            self.session.flush()
            raise Conflict("This offer has expired", code="OFFER_EXPIRED")
        return offer

    def accept(self, offer_id: str, *, actor: str, via: str = "CONSOLE",
               tenure_months: int | None = None,
               voice_session_id: str | None = None) -> dict[str, Any]:
        from cms.services.service_requests import ServiceRequestService

        offer = self._open(offer_id)
        if SignalService(self.session).active_for_account(offer.account_id):
            raise Conflict("The customer has an open care signal; offers are on hold",
                           code="CUSTOMER_NEEDS_CARE")
        srs = ServiceRequestService(self.session)
        result: dict[str, Any]
        channel = "VOICE" if via == "VOICE" else "BRANCH"
        if offer.offer_type == "CREDIT_LIMIT_INCREASE":
            # Add the increase to today's limit, not the one at generation time,
            # so a limit changed in between is never lowered by the offer.
            limits = self.session.scalar(select(AccountLimits).where(
                AccountLimits.account_id == offer.account_id))
            current = int(limits.account_allocated_limit or 0) if limits else 0
            new_limit = (current or int(offer.current_limit_paise or 0)) + int(offer.amount_paise)
            sr = srs.create(
                account_id=offer.account_id, catalogue_code="LIMIT_INCREASE", actor=actor,
                description=f"Pre-approved limit increase offer {offer.offer_id} accepted",
                parameters={"requested_limit_paise": new_limit,
                            "new_allocated_limit_paise": new_limit,
                            "offer_id": offer.offer_id},
                channel=channel, override_workflow="STP")
            result = {"service_request_id": sr.service_request_id,
                      "status": sr.service_request_status, "new_limit_paise": new_limit}
            offer.result_reference = sr.service_request_id
        elif offer.offer_type == "EMI_CONVERSION":
            options = [int(t) for t in (offer.terms or {}).get("tenure_options") or []]
            tenure = int(tenure_months or offer.tenure_months or 6)
            if options and tenure not in options:
                raise ValidationFailed("Pick one of the offered tenures",
                                       code="BAD_TENURE", details={"options": options})
            sr = srs.create(
                account_id=offer.account_id, catalogue_code="LOAN_CONVERSION", actor=actor,
                description=f"EMI conversion offer {offer.offer_id} accepted",
                parameters={"entry_ids": [offer.reference_id], "tenure_months": tenure,
                            "offer_id": offer.offer_id},
                channel=channel)
            offer.tenure_months = tenure
            result = {"service_request_id": sr.service_request_id,
                      "status": sr.service_request_status,
                      "loan_id": (sr.response_payload or {}).get("loan_id")}
            offer.result_reference = sr.service_request_id
        elif offer.offer_type == "PERSONAL_LOAN":
            result = self._book_personal_loan(offer, actor)
            offer.result_reference = result["loan_id"]
        else:  # pragma: no cover - guarded by the validator
            raise Conflict("unknown offer type", code="BAD_OFFER_TYPE")
        offer.status = "ACCEPTED"
        offer.decided_at = datetime.now(timezone.utc)
        offer.decided_via = via
        self._close_task(offer, "OFFER_ACCEPTED", "Customer accepted the offer",
                         voice_session_id, result.get("service_request_id"))
        self._record(offer, "OFFER_ACCEPT", actor, result)
        return {"offer": self.serialize(offer), "result": result}

    def _book_personal_loan(self, offer: Offer, actor: str) -> dict[str, Any]:
        from cms.services.accounts import AccountService
        from cms.services.customers import CustomerService
        from cms.services.loans import LoanService

        target_id = (offer.terms or {}).get("target_program_id")
        target = self.session.get(Program, target_id) if target_id else None
        source = self.session.get(Customer, offer.customer_id)
        if not target or not source:
            raise Conflict("The loan program for this offer is no longer available",
                           code="NO_LOAN_PROGRAM")
        customer = self.session.scalar(select(Customer).where(
            Customer.relationship_id == source.relationship_id,
            Customer.program_id == target.program_id))
        if not customer:
            customer = CustomerService(self.session).open_customer(
                relationship_id=source.relationship_id, program_id=target.program_id,
                first_name=source.customer_first_name, last_name=source.customer_last_name or "",
                mobile=source.customer_mobile_number, email=source.customer_email_id,
                title=source.customer_title, gender=source.customer_gender,
                dob=source.customer_dob)
        account = self.session.scalar(select(Account).where(
            Account.customer_id == customer.customer_id, Account.account_status == "ACTIVE")
            .order_by(Account.created_at.desc()).limit(1))
        if not account:
            account = AccountService(self.session).create(
                customer_id=customer.customer_id, program_id=target.program_id,
                allocated_limit_paise=int(offer.amount_paise))
        loan = LoanService(self.session).disburse(
            account.account_id, principal_paise=int(offer.amount_paise),
            tenure_months=int(offer.tenure_months or 12))
        return {"loan_id": loan.loan_id, "loan_account_id": account.account_id,
                "emi_paise": loan.emi_amount_paise, "principal_paise": loan.principal_paise}

    def decline(self, offer_id: str, *, actor: str, reason: str = "", via: str = "CONSOLE",
                voice_session_id: str | None = None) -> dict[str, Any]:
        offer = self._open(offer_id)
        offer.status = "DECLINED"
        offer.decided_at = datetime.now(timezone.utc)
        offer.decided_via = via
        offer.decline_reason = (reason or "Not interested")[:200]
        self._close_task(offer, "DECLINED", offer.decline_reason, voice_session_id, None)
        self._record(offer, "OFFER_DECLINE", actor, {"reason": offer.decline_reason})
        return {"offer": self.serialize(offer)}

    def _close_task(self, offer: Offer, status: str, summary: str,
                    voice_session_id: str | None, sr_id: str | None) -> None:
        if not offer.task_id:
            return
        task = self.session.get(OutboundCampaignTask, offer.task_id)
        if task and task.status in ("QUEUED", "IN_PROGRESS", "NO_ANSWER"):
            task.status = status
            task.outcome_summary = summary[:400]
            task.voice_session_id = voice_session_id or task.voice_session_id
            task.service_request_id = sr_id or task.service_request_id

    def _record(self, offer: Offer, op: str, actor: str, result: dict) -> None:
        from cms.services.ledger import record_operation

        record_operation(self.session, op, actor=actor, account_id=offer.account_id,
                         payload={"offer_id": offer.offer_id, "offer_type": offer.offer_type},
                         result=result)
        self.session.flush()

    def expire_stale(self, *, as_of: date | None = None) -> int:
        today = as_of or clock.today()
        stale = list(self.session.scalars(select(Offer).where(
            Offer.status.in_(OPEN_OFFER_STATUSES), Offer.valid_until < today)))
        for offer in stale:
            offer.status = "EXPIRED"
            self._close_task(offer, "EXPIRED", "Offer expired before the call", None, None)
        if stale:
            self.session.flush()
        return len(stale)

    # -- read -----------------------------------------------------------------
    def list(self, *, program_id: str | None = None, offer_type: str | None = None,
             status: str | None = None, account_id: str | None = None,
             batch_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        stmt = select(Offer)
        if program_id:
            stmt = stmt.where(Offer.program_id == program_id)
        if offer_type:
            stmt = stmt.where(Offer.offer_type == offer_type.upper())
        if status:
            stmt = stmt.where(Offer.status == status.upper())
        if account_id:
            stmt = stmt.where(Offer.account_id == account_id)
        if batch_id:
            stmt = stmt.where(Offer.batch_id == batch_id)
        rows = list(self.session.scalars(stmt.order_by(Offer.created_at.desc())
                                         .limit(min(max(limit, 1), 500))))
        return self.serialize_many(rows)

    def get(self, offer_id: str) -> dict[str, Any]:
        offer = self.session.get(Offer, offer_id)
        if not offer:
            raise NotFound("offer not found", details={"offer_id": offer_id})
        return self.serialize_many([offer])[0]

    def summary(self) -> dict[str, Any]:
        out: dict[str, dict[str, Any]] = {}
        for otype, status, n, amount in self.session.execute(
                select(Offer.offer_type, Offer.status, func.count(),
                       func.coalesce(func.sum(Offer.amount_paise), 0))
                .group_by(Offer.offer_type, Offer.status)):
            row = out.setdefault(otype, {"label": OFFER_TYPES.get(otype, {}).get("label", otype),
                                         "by_status": {}, "accepted_amount_paise": 0})
            row["by_status"][status] = int(n)
            if status == "ACCEPTED":
                row["accepted_amount_paise"] = int(amount or 0)
        return {"by_type": out}

    def headline(self, offer: Offer) -> str:
        inr = f"INR {offer.amount_paise / 100:,.0f}"
        if offer.offer_type == "CREDIT_LIMIT_INCREASE":
            new_limit = int(offer.current_limit_paise or 0) + int(offer.amount_paise)
            return f"Pre-approved limit increase of {inr} to INR {new_limit / 100:,.0f}"
        if offer.offer_type == "EMI_CONVERSION":
            merchant = (offer.terms or {}).get("merchant") or "a recent purchase"
            return f"Convert {inr} at {merchant} to {offer.tenure_months} monthly EMIs"
        return f"Pre-approved personal loan of {inr} over {offer.tenure_months} months"

    def serialize_many(self, rows: list[Offer]) -> list[dict[str, Any]]:
        if not rows:
            return []
        customers = {c.customer_id: c for c in self.session.scalars(
            select(Customer).where(Customer.customer_id.in_({r.customer_id for r in rows})))}
        programs = {p.program_id: p for p in self.session.scalars(
            select(Program).where(Program.program_id.in_({r.program_id for r in rows})))}
        numbers = dict(self.session.execute(
            select(Account.account_id, Account.account_number).where(
                Account.account_id.in_({r.account_id for r in rows}))).all())
        return [self.serialize(r, customer=customers.get(r.customer_id),
                               program=programs.get(r.program_id),
                               account_number=numbers.get(r.account_id)) for r in rows]

    def serialize(self, o: Offer, *, customer: Customer | None = None,
                  program: Program | None = None,
                  account_number: int | None = None) -> dict[str, Any]:
        cust = customer or self.session.get(Customer, o.customer_id)
        prog = program or self.session.get(Program, o.program_id)
        return {
            "offer_id": o.offer_id, "offer_type": o.offer_type,
            "label": OFFER_TYPES.get(o.offer_type, {}).get("label", o.offer_type),
            "headline": self.headline(o), "status": o.status,
            "program_id": o.program_id, "program_name": prog.program_name if prog else None,
            "account_id": o.account_id, "account_number": account_number,
            "customer_id": o.customer_id,
            "customer_name": cust.customer_full_name if cust else None,
            "policy_code": o.policy_code, "policy_version": o.policy_version,
            "batch_id": o.batch_id, "amount_paise": o.amount_paise,
            "current_limit_paise": o.current_limit_paise, "tenure_months": o.tenure_months,
            "rate_pct_annual": o.rate_pct_annual, "reference_type": o.reference_type,
            "reference_id": o.reference_id, "terms": o.terms or {},
            "valid_until": o.valid_until.isoformat(), "task_id": o.task_id,
            "generated_by": o.generated_by,
            "created_at": o.created_at.isoformat() if o.created_at else None,
            "decided_at": o.decided_at.isoformat() if o.decided_at else None,
            "decided_via": o.decided_via, "result_reference": o.result_reference,
            "decline_reason": o.decline_reason,
        }
