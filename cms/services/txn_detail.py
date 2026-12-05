"""One posting, with everything needed to explain it: the balanced voucher it
belongs to, the merchant settlement and authorisation behind it, the bill it
landed on, and a resolved link to whatever raised it.

Assembled server-side so the console (and agents) get it in one read, rather
than chaining four or five requests and guessing how each source id maps to a
screen.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from cms.core.errors import NotFound
from cms.models import (
    Authorisation,
    Bill,
    LedgerEntry,
    LedgerVoucher,
    LoanForeclosure,
    LoanInstallment,
    Settlement,
)
from cms.services.ledger import LedgerService


@dataclass(frozen=True)
class TransactionDetail:
    entry: LedgerEntry
    voucher: LedgerVoucher
    legs: list[LedgerEntry]
    settlement: Settlement | None
    authorisation: Authorisation | None
    bill: Bill | None
    source: dict[str, Any] | None


def _source(session: Session, source_type: str | None, source_id: str | None) -> dict[str, Any] | None:
    """Where the voucher came from, as a screen the console can open.

    Loan vouchers carry the instalment or foreclosure id, not the loan id, so
    those resolve to their loan here.
    """
    if not source_type:
        return None
    out: dict[str, Any] = {"type": source_type, "id": source_id, "kind": None, "target_id": None}
    if not source_id:
        return out
    if source_type == "SETTLEMENT":
        out.update(kind="settlement", target_id=source_id)
    elif source_type == "BILL":
        out.update(kind="bill", target_id=source_id)
    elif source_type in ("LOAN", "LOAN_CANCELLATION"):
        out.update(kind="loan", target_id=source_id)
    elif source_type == "LOAN_INSTALLMENT":
        row = session.get(LoanInstallment, source_id)
        if row:
            out.update(kind="loan", target_id=row.loan_id)
    elif source_type == "LOAN_FORECLOSURE":
        row = session.get(LoanForeclosure, source_id)
        if row:
            out.update(kind="loan", target_id=row.loan_id)
    return out


def transaction_detail(session: Session, account_id: str, entry_id: str) -> TransactionDetail:
    entry = session.get(LedgerEntry, entry_id)
    # An entry on another account is reported exactly like a missing one.
    if not entry or entry.account_id != account_id:
        raise NotFound("transaction not found", details={"entry_id": entry_id})

    ledger = LedgerService(session)
    voucher = ledger.voucher(entry.voucher_id)
    legs = ledger.entries_of(voucher.voucher_id)

    # Purchases and refunds both tag their voucher with the settlement id.
    settlement = None
    if voucher.source_type == "SETTLEMENT" and voucher.source_id:
        settlement = session.get(Settlement, voucher.source_id)
    auth = session.get(Authorisation, settlement.authorisation_id) \
        if settlement is not None and settlement.authorisation_id else None
    bill = session.get(Bill, entry.bill_id) if entry.bill_id else None

    return TransactionDetail(
        entry=entry, voucher=voucher, legs=legs, settlement=settlement,
        authorisation=auth, bill=bill,
        source=_source(session, voucher.source_type, voucher.source_id))
