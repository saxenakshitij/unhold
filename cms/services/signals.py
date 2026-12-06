"""Bereavement, vulnerability and hardship signals.

A signal belongs to the person, so it covers every product they hold under the
same customer relationship (each product has its own customer record). It
changes how they are treated until a person closes it: voice
agents stop selling and collecting and hand the call over, and outbound sales,
collection and activation campaigns leave the customer alone. Fraud alerts and
protective card blocks still go ahead, because they protect the customer.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.core.errors import Conflict, NotFound
from cms.core.ids import new
from cms.models import Account, Customer, CustomerSignal

SIGNAL_TYPES = ("BEREAVEMENT", "VULNERABILITY", "SELF_HARM", "HARDSHIP",
                "THIRD_PARTY_PRESSURE")
SIGNAL_LABELS = {
    "BEREAVEMENT": "Bereavement",
    "VULNERABILITY": "Vulnerable customer",
    "SELF_HARM": "Risk of self-harm",
    "HARDSHIP": "Financial hardship",
    "THIRD_PARTY_PRESSURE": "Possible third-party pressure",
}
_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}

#: Campaigns that must not call a customer with an active signal.
CARE_SUPPRESSED_CAMPAIGNS = frozenset({
    "PRE_DUE_REMINDER", "COLLECTIONS_OTS", "OFFER_INTIMATION", "CARD_ACTIVATION"})


class SignalService:
    def __init__(self, session: Session):
        self.session = session

    def _same_person(self, customer_id: str) -> list[str]:
        """Customer records of every product held under this customer's relationship."""
        rel = select(Customer.relationship_id).where(
            Customer.customer_id == customer_id).scalar_subquery()
        ids = list(self.session.scalars(select(Customer.customer_id).where(
            Customer.relationship_id == rel)))
        return ids or [customer_id]

    def raise_signal(self, account_id: str, signal_type: str, *, severity: str = "MEDIUM",
                     evidence: str | None = None, source: str = "AGENT",
                     actor: str = "system",
                     voice_session_id: str | None = None) -> CustomerSignal:
        if signal_type not in SIGNAL_TYPES:
            raise Conflict("unknown signal type", code="BAD_SIGNAL_TYPE",
                           details={"allowed": list(SIGNAL_TYPES)})
        account = self.session.get(Account, account_id)
        if not account:
            raise NotFound("account not found", details={"account_id": account_id})
        severity = severity if severity in _RANK else "MEDIUM"
        existing = self.session.scalar(select(CustomerSignal).where(
            CustomerSignal.customer_id.in_(self._same_person(account.customer_id)),
            CustomerSignal.signal_type == signal_type,
            CustomerSignal.status == "ACTIVE"))
        if existing:  # one open signal per type; keep the worst severity
            if _RANK[severity] > _RANK.get(existing.severity, 1):
                existing.severity = severity
            if evidence and not existing.evidence:
                existing.evidence = evidence[:240]
            self.session.flush()
            return existing
        signal = CustomerSignal(
            signal_id=new("signal"), account_id=account_id,
            customer_id=account.customer_id, signal_type=signal_type, severity=severity,
            source=source, evidence=(evidence or None) and evidence[:240],
            voice_session_id=voice_session_id, raised_by=actor)
        self.session.add(signal)
        self.session.flush()
        return signal

    def resolve(self, signal_id: str, note: str, actor: str) -> CustomerSignal:
        signal = self.session.get(CustomerSignal, signal_id)
        if not signal:
            raise NotFound("signal not found", details={"signal_id": signal_id})
        if signal.status != "ACTIVE":
            raise Conflict("This signal is already closed", code="SIGNAL_CLOSED")
        signal.status = "RESOLVED"
        signal.resolved_by = actor
        signal.resolved_at = datetime.now(timezone.utc)
        signal.resolution_note = note[:240]
        self.session.flush()
        return signal

    def list_for_account(self, account_id: str, *,
                         include_resolved: bool = False) -> list[CustomerSignal]:
        account = self.session.get(Account, account_id)
        if not account:
            raise NotFound("account not found", details={"account_id": account_id})
        stmt = select(CustomerSignal).where(
            CustomerSignal.customer_id.in_(self._same_person(account.customer_id)))
        if not include_resolved:
            stmt = stmt.where(CustomerSignal.status == "ACTIVE")
        return list(self.session.scalars(stmt.order_by(CustomerSignal.created_at.desc())))

    def active_for_account(self, account_id: str) -> list[CustomerSignal]:
        account = self.session.get(Account, account_id)
        if not account:
            return []
        return list(self.session.scalars(select(CustomerSignal).where(
            CustomerSignal.customer_id.in_(self._same_person(account.customer_id)),
            CustomerSignal.status == "ACTIVE")))

    def customers_with_active_signal(self, customer_ids) -> set[str]:
        ids = list({c for c in customer_ids if c})
        if not ids:
            return set()
        flagged_rel = (select(Customer.relationship_id)
                       .join(CustomerSignal, CustomerSignal.customer_id == Customer.customer_id)
                       .where(CustomerSignal.status == "ACTIVE"))
        return set(self.session.scalars(select(Customer.customer_id).where(
            Customer.customer_id.in_(ids), Customer.relationship_id.in_(flagged_rel))))

    @staticmethod
    def serialize(signal: CustomerSignal) -> dict:
        return {
            "signal_id": signal.signal_id, "account_id": signal.account_id,
            "customer_id": signal.customer_id, "signal_type": signal.signal_type,
            "label": SIGNAL_LABELS.get(signal.signal_type, signal.signal_type),
            "severity": signal.severity, "source": signal.source,
            "evidence": signal.evidence, "voice_session_id": signal.voice_session_id,
            "status": signal.status, "raised_by": signal.raised_by,
            "raised_at": signal.created_at.isoformat() if signal.created_at else None,
            "resolved_by": signal.resolved_by,
            "resolved_at": signal.resolved_at.isoformat() if signal.resolved_at else None,
            "resolution_note": signal.resolution_note,
        }
