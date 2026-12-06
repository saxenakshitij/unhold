"""The ledger engine.

One **voucher** is one financial event. Its **entries** are the balanced debit and
credit lines that make up the event; every one of them lands in the single common
ledger (``ledger_entry``). Per-code totals live in ``ledger_account``, one row per
account per code, which is what makes each sub-ledger a real book rather than a
filter.

Three rules are enforced here and nowhere else:

1. **A voucher must balance.** Sum of debits equals sum of credits, in paise.
2. **Nothing posts twice.** A voucher is created once per operation; the operation
   log carries the idempotency key.
3. **Only a settlement posts.** Authorisations never reach this service - the
   authorisation service holds credit and stops there.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Iterable

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from cms.core import clock
from cms.core.errors import Conflict, IllegalState, NotFound
from cms.core.ids import new
from cms.domain.chart import (BY_CODE, CHART, CUSTOMER_CODES, GST_CODES,
                              MAIN_LEDGER_CODES, RECEIVABLE_CODES, signed_balance)
from cms.domain.enums import LedgerCode, LedgerEvent
from cms.models import (Account, LedgerAccount, LedgerEntry, LedgerVoucher,
                        Operation)
from cms.services.cycles import CycleService


#: Ledger code -> the transaction type a statement groups by.
TRANSACTION_TYPE = {
    "PRINCIPAL": "PRINCIPAL",
    "CASH_PRINCIPAL": "CASH_PRINCIPAL",
    "EMI_PRINCIPAL": "EMI_PRINCIPAL",
    "EMI_DUE_PRINCIPAL": "EMI_PRINCIPAL",
    "FEE_RECEIVABLE": "FEE",
    "CHARGE_RECEIVABLE": "CHARGE",
    "EMI_INTEREST_RECEIVABLE": "EMI_INTEREST",
    "GST_RECEIVABLE": "GST",
    "EMI_INTEREST": "EMI_INTEREST",
    "FEE": "FEE",
    "CHARGE": "CHARGE",
    "GST_CGST": "GST",
    "GST_SGST": "GST",
    "GST_IGST": "GST",
    "REPAYMENT": "REPAYMENT",
    "SURPLUS": "SURPLUS",
    "REWARDS_LIABILITY": "REWARD",
    "REWARDS_EXPENSE": "REWARD",
    "MERCHANT_PAYABLE": "PAYABLE",
    "BANK_CLEARING": "CLEARING",
}

#: Short business code per event, refined by component.
EVENT_CODE = {
    "PURCHASE_SETTLEMENT": "PURCHASE",
    "SETTLEMENT_REFUND": "REFUND",
    "FEE_CHARGE": "FEE",
    "CHARGE_POSTING": "CHARGE",
    "EMI_BOOKING": "EMI",
    "REPAYMENT_RECEIPT": "REPAYMENT_RECEIPT",
    "REPAYMENT_ALLOCATION": "REPAYMENT_ALLOCATION",
    "WAIVER": "WAIVER",
    "SURPLUS_TRANSFER": "SURPLUS_TRANSFER",
    "SURPLUS_PAYOUT": "SURPLUS_PAYOUT",
    "FORECLOSURE": "FORECLOSURE",
    "REVERSAL": "REVERSAL",
    "ADJUSTMENT": "ADJUSTMENT",
}


_SUFFIX = {"PURCHASE": "PURCHASE", "FEE": "FEE", "CHARGE": "CHARGE", "EMI": "EMI",
           "INTEREST": "INTEREST", "TAX": "GST", "ADJUSTMENT": "ADJUSTMENT",
           "REWARD": "REWARD"}

_WHOLE_EVENT_CODES = {"REPAYMENT_RECEIPT", "REPAYMENT_ALLOCATION", "WAIVER",
                      "SURPLUS_TRANSFER", "SURPLUS_PAYOUT", "REVERSAL",
                      "SETTLEMENT_REFUND"}


def transaction_code(event_type: str, component: str | None, ledger_code: str) -> str:
    """Short business code, e.g. FEE, FEE_GST, EMI_INTEREST, PURCHASE."""
    base = EVENT_CODE.get(event_type, event_type[:28])
    if event_type in _WHOLE_EVENT_CODES:
        return base
    if event_type == "EMI_BOOKING" and component == "ADJUSTMENT":
        return "EMI_CONV"
    suffix = _SUFFIX.get(component or "")
    if suffix and suffix != base:
        return f"{base}_{suffix}"
    return base


def due_of(ledger_code: str, direction: str, amount_paise: int) -> int:
    """Signed contribution to the customer's outstanding balance.

    Only the receivable ledgers carry a due amount; income, tax and system
    accounts do not, because the receivable counterpart already counts.
    Its sum over all entries is the total outstanding.
    """
    if ledger_code not in RECEIVABLE_CODES:
        return 0
    return amount_paise if direction == "D" else -amount_paise


def fingerprint(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


@dataclass
class Line:
    ledger_code: str
    direction: str          # D / C
    amount_paise: int
    component: str | None = None
    narrative: str | None = None


@dataclass
class Balance:
    total_outstanding_paise: int
    billed_outstanding_paise: int
    unbilled_outstanding_paise: int
    authorised_paise: int
    unallocated_repayment_paise: int
    surplus_paise: int

    def to_dict(self) -> dict[str, int]:
        return {
            "total_outstanding_paise": self.total_outstanding_paise,
            "billed_outstanding_paise": self.billed_outstanding_paise,
            "unbilled_outstanding_paise": self.unbilled_outstanding_paise,
            "authorised_paise": self.authorised_paise,
            "unallocated_repayment_paise": self.unallocated_repayment_paise,
            "surplus_paise": self.surplus_paise,
        }


def _jsonable(value: Any) -> Any:
    """The payload as plain JSON, so the audit trail can store it verbatim."""
    import json

    try:
        return json.loads(json.dumps(value, default=str))
    except (TypeError, ValueError):
        return {"unserialisable": str(value)[:500]}


def record_operation(session: Session, operation_type: str, *, actor: str | None,
                     account_id: str | None, payload: dict[str, Any],
                     result: dict[str, Any] | None = None) -> Operation:
    """Log a mutation that does not go through the idempotent wrapper, so the
    audit trail is complete regardless of which endpoint made the change."""
    op = Operation(operation_id=new("operation"), operation_type=operation_type,
                   idempotency_key=None, request_hash=fingerprint(payload),
                   status="COMPLETED", actor=actor, account_id=account_id,
                   payload=_jsonable(payload), result=_jsonable(result or {}))
    session.add(op)
    session.flush()
    return op


class OperationService:
    """Idempotency + read-back for every mutation."""

    def __init__(self, session: Session):
        self.session = session

    def begin(self, operation_type: str, key: str | None, payload: dict[str, Any],
              actor: str | None = None,
              account_id: str | None = None) -> tuple[Operation, dict | None]:
        digest = fingerprint(payload)
        if key:
            existing = self.session.scalar(
                select(Operation).where(Operation.idempotency_key == key))
            if existing:
                if existing.request_hash != digest or existing.operation_type != operation_type:
                    raise Conflict("idempotency key reused with a different payload",
                                   code="IDEMPOTENCY_KEY_MISMATCH",
                                   details={"operation_id": existing.operation_id})
                if existing.status == "IN_PROGRESS" or existing.result is None:
                    raise Conflict("operation with this idempotency key is already in progress",
                                   code="OPERATION_IN_PROGRESS",
                                   details={"operation_id": existing.operation_id})
                return existing, existing.result
        op = Operation(operation_id=new("operation"), operation_type=operation_type,
                       idempotency_key=key, request_hash=digest,
                       status="IN_PROGRESS", actor=actor, account_id=account_id,
                       payload=_jsonable(payload))
        self.session.add(op)
        self.session.flush()
        return op, None

    def complete(self, op: Operation, result: dict[str, Any]) -> dict[str, Any]:
        op.status = "COMPLETED"
        op.result = result
        return result

    def get(self, operation_id: str) -> Operation:
        op = self.session.get(Operation, operation_id)
        if not op:
            raise NotFound("operation not found", details={"operation_id": operation_id})
        return op


class LedgerService:
    def __init__(self, session: Session):
        self.session = session
        from cms.services.limits import LimitsService

        self.limits = LimitsService(session)

    # -- posting -----------------------------------------------------------
    def post_voucher(self, *, account: Account, event_type: str,
                     lines: Iterable[Line], narrative: str,
                     source_type: str | None = None, source_id: str | None = None,
                     operation_id: str | None = None, value_date: date | None = None,
                     bill_id: str | None = None) -> LedgerVoucher:
        raw_lines = list(lines)
        for line in raw_lines:
            if line.amount_paise < 0:
                raise Conflict("line amount cannot be negative",
                               code="INVALID_AMOUNT",
                               details={"ledger_code": line.ledger_code,
                                        "amount_paise": line.amount_paise})
        lines = [l for l in raw_lines if l.amount_paise > 0]
        if not lines:
            raise Conflict("a voucher needs at least one non-zero line",
                           code="EMPTY_VOUCHER")

        for line in lines:
            if line.ledger_code not in BY_CODE:
                raise Conflict(f"unknown ledger code {line.ledger_code!r}",
                               code="UNKNOWN_LEDGER_CODE")
            if line.direction not in ("D", "C"):
                raise Conflict("direction must be D or C", code="BAD_DIRECTION")

        debit = sum(l.amount_paise for l in lines if l.direction == "D")
        credit = sum(l.amount_paise for l in lines if l.direction == "C")
        if debit != credit:
            raise Conflict(
                "voucher does not balance",
                code="UNBALANCED_VOUCHER",
                details={"debit_paise": debit, "credit_paise": credit,
                         "difference_paise": debit - credit})

        effective_date = value_date or clock.today()
        # A program with no statement calendar must still be able to record money
        # (a repayment can never be refused). The posting simply carries no cycle,
        # and the statement refuses until the calendar is configured.
        try:
            cycle = CycleService(self.session).current(account, on=effective_date)
        except (NotFound, Conflict):
            # no calendar configured, or every published date is spent
            cycle = None
        voucher = LedgerVoucher(
            voucher_id=new("voucher"), client_id=account.client_id,
            account_id=account.account_id, program_id=account.program_id,
            event_type=event_type, source_type=source_type, source_id=source_id,
            value_date=effective_date, currency=account.currency,
            narrative=narrative, bill_id=bill_id,
            total_debit_paise=debit, total_credit_paise=credit,
            operation_id=operation_id)
        self.session.add(voucher)
        self.session.flush()

        for line in lines:
            due = due_of(line.ledger_code, line.direction, line.amount_paise)
            self.session.add(LedgerEntry(
                entry_id=new("entry"), voucher_id=voucher.voucher_id,
                client_id=account.client_id, account_id=account.account_id,
                program_id=account.program_id, ledger_code=line.ledger_code,
                transaction_type=TRANSACTION_TYPE[line.ledger_code],
                transaction_code=transaction_code(event_type, line.component,
                                                  line.ledger_code),
                entry_direction=line.direction,
                transaction_currency=account.currency,
                transaction_amount_paise=line.amount_paise,
                billing_currency=account.currency,
                billing_amount_paise=line.amount_paise,
                due_amount_paise=due,
                component=line.component,
                transaction_date=voucher.value_date,
                value_date=voucher.value_date,
                posted_at=datetime.now(timezone.utc),
                billing_cycle_id=(cycle.billing_cycle_id
                                  if cycle is not None
                                  and line.ledger_code not in ("MERCHANT_PAYABLE",
                                                               "BANK_CLEARING")
                                  else None),
                billing_cycle_number=(cycle.cycle_reference
                                      if cycle is not None
                                      and line.ledger_code not in ("MERCHANT_PAYABLE",
                                                                   "BANK_CLEARING")
                                      else None),
                narrative=line.narrative or narrative, bill_id=bill_id))
            self._apply_to_book(account.account_id, line)

        self.session.flush()
        return voucher

    def _apply_to_book(self, account_id: str, line: Line) -> None:
        book = self.session.scalar(
            select(LedgerAccount).where(LedgerAccount.account_id == account_id,
                                        LedgerAccount.ledger_code == line.ledger_code))
        if not book:
            book = LedgerAccount(ledger_account_id=new("ledger_account"),
                                 account_id=account_id, ledger_code=line.ledger_code,
                                 debit_total_paise=0, credit_total_paise=0,
                                 entry_count=0)
            self.session.add(book)
        if line.direction == "D":
            book.debit_total_paise += line.amount_paise
        else:
            book.credit_total_paise += line.amount_paise
        book.entry_count += 1
        self.session.flush()

    def reverse_voucher(self, voucher_id: str, *, reason: str,
                        operation_id: str | None = None) -> LedgerVoucher:
        original = self.session.get(LedgerVoucher, voucher_id)
        if not original:
            raise NotFound("voucher not found", details={"voucher_id": voucher_id})
        already = self.session.scalar(
            select(LedgerVoucher).where(LedgerVoucher.source_type == "REVERSAL",
                                        LedgerVoucher.source_id == voucher_id))
        if already:
            raise IllegalState("voucher already reversed",
                               details={"voucher_id": voucher_id,
                                        "reversal_voucher_id": already.voucher_id})

        account = self.session.get(Account, original.account_id)
        entries = self.entries_of(voucher_id)
        mirror = [Line(e.ledger_code, "C" if e.entry_direction == "D" else "D",
                       e.transaction_amount_paise, e.component, f"reversal of {voucher_id}")
                  for e in entries]
        contra = self.post_voucher(
            account=account, event_type=LedgerEvent.REVERSAL, lines=mirror,
            narrative=f"reversal of {voucher_id}: {reason}",
            source_type="REVERSAL", source_id=voucher_id,
            operation_id=operation_id)
        original.narrative = f"{original.narrative or ''} [reversed]".strip()
        return contra

    # -- reads -------------------------------------------------------------
    def entries_of(self, voucher_id: str) -> list[LedgerEntry]:
        return list(self.session.scalars(
            select(LedgerEntry).where(LedgerEntry.voucher_id == voucher_id)
            .order_by(LedgerEntry.created_at)))

    def voucher(self, voucher_id: str) -> LedgerVoucher:
        v = self.session.get(LedgerVoucher, voucher_id)
        if not v:
            raise NotFound("voucher not found", details={"voucher_id": voucher_id})
        return v

    def vouchers(self, account_id: str, *, limit: int = 100) -> list[LedgerVoucher]:
        return list(self.session.scalars(
            select(LedgerVoucher).where(LedgerVoucher.account_id == account_id)
            .order_by(LedgerVoucher.posted_at.desc()).limit(limit)))

    def _entries_query(self, account_id: str, *, q: str | None = None,
                       billed: bool | None = None, from_date=None, to_date=None,
                       merchant: str | None = None,
                       ledger_code: str | None = None,
                       component: str | None = None,
                       direction: str | None = None,
                       customer_only: bool = False):
        stmt = select(LedgerEntry).where(LedgerEntry.account_id == account_id)
        if customer_only:
            stmt = stmt.where(LedgerEntry.ledger_code.in_(self.MAIN_LEDGER_CODES))
        if direction in ("D", "C"):
            stmt = stmt.where(LedgerEntry.entry_direction == direction)
        if ledger_code:
            if ledger_code == "GST":
                stmt = stmt.where(LedgerEntry.ledger_code.in_(GST_CODES))
            else:
                stmt = stmt.where(LedgerEntry.ledger_code == ledger_code)
        if component:
            stmt = stmt.where(LedgerEntry.component == component)
        if billed is not None:
            stmt = stmt.where(LedgerEntry.is_billed == billed)
        if from_date:
            stmt = stmt.where(LedgerEntry.value_date >= from_date)
        if to_date:
            stmt = stmt.where(LedgerEntry.value_date <= to_date)
        if merchant:
            stmt = stmt.where(LedgerEntry.merchant_name.ilike(f"%{merchant}%"))
        if q:
            like = f"%{q}%"
            stmt = stmt.where(or_(LedgerEntry.transaction_code.ilike(like),
                                  LedgerEntry.transaction_type.ilike(like),
                                  LedgerEntry.narrative.ilike(like),
                                  LedgerEntry.merchant_name.ilike(like)))
        return stmt

    def count_entries(self, account_id: str, **kwargs) -> int:
        stmt = self._entries_query(account_id, **kwargs)
        return int(self.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)

    def entries(self, account_id: str, *, q: str | None = None,
                billed: bool | None = None, from_date=None, to_date=None,
                merchant: str | None = None,
                ledger_code: str | None = None,
                component: str | None = None,
                direction: str | None = None,
                customer_only: bool = False,
                limit: int = 200,
                offset: int = 0) -> list[LedgerEntry]:
        stmt = self._entries_query(
            account_id, q=q, billed=billed, from_date=from_date, to_date=to_date,
            merchant=merchant, ledger_code=ledger_code, component=component,
            direction=direction, customer_only=customer_only,
        )
        return list(self.session.scalars(
            stmt.order_by(LedgerEntry.posted_at.desc(), LedgerEntry.entry_id.desc())
            .limit(limit).offset(offset)))

    def books(self, account_id: str, *, include_system: bool = True) -> list[dict[str, Any]]:
        """Every sub-ledger for the account, including codes with no movement.

        System accounts (merchant payable, bank clearing) are included because the
        books must show where the other side of every entry went.
        """
        rows = {b.ledger_code: b for b in self.session.scalars(
            select(LedgerAccount).where(LedgerAccount.account_id == account_id))}
        codes = [d.code.value for d in CHART] if include_system else list(CUSTOMER_CODES)
        out = []
        for code in codes:
            book = rows.get(code)
            definition = BY_CODE[code]
            debit = book.debit_total_paise if book else 0
            credit = book.credit_total_paise if book else 0
            out.append({
                "ledger_code": code,
                "ledger_name": definition.name,
                "account_class": definition.account_class.value,
                "normal_side": definition.normal_side,
                "debit_total_paise": debit,
                "credit_total_paise": credit,
                "balance_paise": signed_balance(code, debit, credit),
                "entry_count": book.entry_count if book else 0,
                "system": definition.system,
            })
        return out

    def code_balance(self, account_id: str, code: str) -> int:
        book = self.session.scalar(
            select(LedgerAccount).where(LedgerAccount.account_id == account_id,
                                        LedgerAccount.ledger_code == code))
        if not book:
            return 0
        return signed_balance(code, book.debit_total_paise, book.credit_total_paise)

    def receivable_balance(self, account_id: str) -> int:
        """Sum of due amounts - i.e. what the customer owes. Negative means the
        customer is in credit, which should have been moved to SURPLUS."""
        return int(self.session.scalar(
            select(func.coalesce(func.sum(LedgerEntry.due_amount_paise), 0))
            .where(LedgerEntry.account_id == account_id)) or 0)

    def surplus(self, account_id: str) -> int:
        return self.code_balance(account_id, "SURPLUS")

    def move_excess_to_surplus(self, *, account: Account, reason: str,
                               operation_id: str | None = None) -> int:
        """Sweep any credit balance out of the receivable into SURPLUS.

        Checks each receivable book individually so a credit on CASH_PRINCIPAL
        or EMI_PRINCIPAL sweeps from that exact book rather than distorting
        PRINCIPAL.
        """
        excess = -self.receivable_balance(account.account_id)
        if excess <= 0:
            return 0
        lines: list[Line] = []
        remaining = excess
        for code in RECEIVABLE_CODES:
            if remaining <= 0:
                break
            bal = self.code_balance(account.account_id, code)
            if bal < 0:
                take = min(remaining, -bal)
                lines.append(Line(code, "D", take, component="SURPLUS"))
                remaining -= take
        if remaining > 0:
            lines.append(Line(LedgerCode.PRINCIPAL.value, "D", remaining,
                              component="SURPLUS"))
        lines.append(Line(LedgerCode.SURPLUS.value, "C", excess, component="SURPLUS"))
        self.post_voucher(
            account=account, event_type=LedgerEvent.SURPLUS_TRANSFER.value,
            lines=lines,
            narrative=f"surplus recognised: {reason}",
            source_type="SURPLUS", source_id=None, operation_id=operation_id)
        self.limits.sync_surplus(account.account_id, self.surplus(account.account_id))
        return excess

    def payout_surplus(self, *, account: Account, amount_paise: int, reason: str,
                       operation_id: str | None = None):
        available = self.surplus(account.account_id)
        if amount_paise <= 0:
            raise Conflict("payout amount must be positive", code="INVALID_AMOUNT")
        if amount_paise > available:
            raise Conflict("payout exceeds the surplus balance",
                           code="SURPLUS_EXCEEDED",
                           details={"surplus_paise": available,
                                    "requested_paise": amount_paise})
        voucher = self.post_voucher(
            account=account, event_type=LedgerEvent.SURPLUS_PAYOUT.value,
            lines=[
                Line(LedgerCode.SURPLUS.value, "D", amount_paise, component="SURPLUS"),
                Line(LedgerCode.BANK_CLEARING.value, "C", amount_paise,
                     component="SURPLUS"),
            ],
            narrative=f"surplus refunded to customer: {reason}",
            source_type="SURPLUS", source_id=None, operation_id=operation_id)
        self.limits.sync_surplus(account.account_id, self.surplus(account.account_id))
        return voucher

    def balance(self, account_id: str) -> Balance:
        outstanding = max(0, self.receivable_balance(account_id))

        raw_billed = int(self.session.scalar(
            select(func.coalesce(func.sum(LedgerEntry.due_amount_paise), 0))
            .where(LedgerEntry.account_id == account_id,
                   LedgerEntry.is_billed.is_(True))) or 0)
        billed = max(0, min(outstanding, raw_billed))

        from cms.models import Authorisation

        authorised = self.session.scalar(
            select(func.coalesce(func.sum(Authorisation.authorisation_amount_paise), 0))
            .where(Authorisation.account_id == account_id,
                   Authorisation.authorisation_status == "AUTHORISED")) or 0

        return Balance(
            total_outstanding_paise=outstanding,
            billed_outstanding_paise=billed,
            unbilled_outstanding_paise=max(0, outstanding - billed),
            authorised_paise=int(authorised),
            unallocated_repayment_paise=self.code_balance(account_id, "REPAYMENT"),
            surplus_paise=self.surplus(account_id),
        )

    # -- billing -----------------------------------------------------------
    def unbilled_receivable_entries(self, account_id: str) -> list[LedgerEntry]:
        return list(self.session.scalars(
            select(LedgerEntry).where(
                LedgerEntry.account_id == account_id,
                LedgerEntry.ledger_code.in_(RECEIVABLE_CODES),
                LedgerEntry.is_billed.is_(False))
            .order_by(LedgerEntry.posted_at)))

    def mark_billed(self, account_id: str, bill_id: str) -> list[LedgerEntry]:
        from cms.models import Bill

        bill = self.session.get(Bill, bill_id)
        entries = self.unbilled_receivable_entries(account_id)
        for entry in entries:
            entry.is_billed = True
            entry.bill_id = bill_id
            entry.bill_number = bill.bill_reference if bill else None
        self.session.flush()
        return entries

    def set_billed(self, voucher_id: str, bill_id: str,
                   codes: tuple[str, ...] = RECEIVABLE_CODES) -> None:
        """Attach a voucher's receivable lines to a statement.

        `is_billed` is a statement-attachment flag, not an amount: the entry's
        value never changes. A payment allocation uses this so the credit reduces
        *billed* outstanding rather than making unbilled outstanding negative.
        """
        from cms.models import Bill

        bill = self.session.get(Bill, bill_id)
        entries = list(self.session.scalars(
            select(LedgerEntry).where(LedgerEntry.voucher_id == voucher_id,
                                      LedgerEntry.ledger_code.in_(codes))))
        for entry in entries:
            entry.is_billed = True
            entry.bill_id = bill_id
            entry.bill_number = bill.bill_reference if bill else None
        self.session.flush()

    def unbilled_total(self, account_id: str) -> int:
        return sum(e.due_amount_paise for e in self.unbilled_receivable_entries(account_id))

    # -- consolidated 8-ledger view ----------------------------------------
    MAIN_LEDGER_CODES: tuple[str, ...] = MAIN_LEDGER_CODES  # defined once, in the chart

    CONSOLIDATED_GROUPS: tuple[tuple[str, str, str, str, tuple[str, ...], str], ...] = (
        ("MAIN", "Main Ledger", "ASSET", "D",
         MAIN_LEDGER_CODES,
         "All posted customer receivable and surplus entries (excludes unmatured EMI principal until posted; repayments appear strictly as Credits)."),
        ("RETAIL", "Retail Ledger", "ASSET", "D", ("PRINCIPAL",),
         "Settled retail purchases owed by the customer."),
        ("CASH", "Cash Ledger", "ASSET", "D", ("CASH_PRINCIPAL",),
         "Cash advance principal drawn by the customer."),
        ("EMI_PRINCIPAL", "EMI Principal Ledger", "ASSET", "D",
         ("EMI_PRINCIPAL", "EMI_DUE_PRINCIPAL"),
         "EMI / loan principal (unmatured and matured instalments)."),
        ("FEES_CHARGES", "Fees & Charges", "ASSET", "D",
         ("FEE_RECEIVABLE", "CHARGE_RECEIVABLE", "EMI_INTEREST_RECEIVABLE"),
         "Combined fees, charges, and EMI interest receivable."),
        ("GST", "GST", "ASSET", "D", ("GST_RECEIVABLE",),
         "Combined GST receivable across fees, charges, and interest."),
        ("PAYMENTS", "Payments", "LIABILITY", "C", ("REPAYMENT",),
         "Repayments received and allocated to customer dues."),
        ("SURPLUS", "Surplus", "LIABILITY", "C", ("SURPLUS",),
         "Excess credit / overpayment balance held for the customer."),
    )

    def consolidated_books(self, account_id: str) -> list[dict[str, Any]]:
        rows = list(self.session.scalars(
            select(LedgerEntry).where(LedgerEntry.account_id == account_id)))
        by_code: dict[str, list[LedgerEntry]] = {}
        for r in rows:
            by_code.setdefault(r.ledger_code, []).append(r)

        out = []
        for gcode, label, aclass, normal, codes, desc in self.CONSOLIDATED_GROUPS:
            grp_entries = [e for c in codes for e in by_code.get(c, ())]
            dr = sum(e.transaction_amount_paise for e in grp_entries if e.entry_direction == "D")
            cr = sum(e.transaction_amount_paise for e in grp_entries if e.entry_direction == "C")
            bal = (dr - cr) if normal == "D" else (cr - dr)
            out.append({
                "group_code": gcode,
                "label": label,
                "account_class": aclass,
                "normal_side": normal,
                "ledger_codes": list(codes),
                "description": desc,
                "debit_total_paise": dr,
                "credit_total_paise": cr,
                "balance_paise": bal,
                "entry_count": len(grp_entries),
            })
        return out

    def consolidated_entries(self, account_id: str, group_code: str,
                             *, limit: int = 300) -> tuple[dict[str, Any], list[LedgerEntry]]:
        code_upper = group_code.upper()
        book = next((b for b in self.consolidated_books(account_id)
                     if b["group_code"] == code_upper), None)
        if not book:
            raise NotFound("ledger group not found", details={"group_code": group_code})
        entries = list(self.session.scalars(
            select(LedgerEntry).where(
                LedgerEntry.account_id == account_id,
                LedgerEntry.ledger_code.in_(book["ledger_codes"]))
            .order_by(LedgerEntry.posted_at.desc()).limit(limit)))
        return book, entries
