"""The chart of accounts.

Eleven ledger codes, fixed at build time. Each carries its accounting class and
normal side, so a sub-ledger can present "debits, credits, balance" without
guessing which way the balance runs.

Two of these are system accounts and are not exposed as customer-facing
categories:

* ``MERCHANT_PAYABLE`` - the counterparty on a settled purchase. Without it a
  settlement would only debit the receivable and the books would not balance.
* ``BANK_CLEARING`` - cash received. A repayment debits this and credits the
  customer's credit balance (``REPAYMENT``); allocation then moves that credit
  balance into the receivable.

Receivable codes (``PRINCIPAL``, ``CASH_PRINCIPAL``, ``EMI_PRINCIPAL``) are the
ones a statement bills and the ones that make up "outstanding".
"""
from __future__ import annotations

from dataclasses import dataclass

from cms.domain.enums import LedgerClass, LedgerCode


@dataclass(frozen=True)
class LedgerAccountDef:
    code: LedgerCode
    name: str
    account_class: LedgerClass
    normal_side: str          # D or C
    receivable: bool = False
    system: bool = False
    description: str = ""


CHART: tuple[LedgerAccountDef, ...] = (
    LedgerAccountDef(
        LedgerCode.PRINCIPAL, "Purchase principal receivable", LedgerClass.ASSET, "D",
        receivable=True,
        description="Settled retail purchases owed by the customer. "
                    "Strictly purchases — excludes fees, charges, EMI interest, and GST."),
    LedgerAccountDef(
        LedgerCode.CASH_PRINCIPAL, "Cash advance principal receivable", LedgerClass.ASSET,
        "D", receivable=True,
        description="Principal drawn as cash. Kept apart from revolving spend because "
                    "it carries its own limit, rate and repayment priority."),
    LedgerAccountDef(
        LedgerCode.EMI_PRINCIPAL, "EMI principal (unmatured)", LedgerClass.ASSET, "D",
        receivable=True,
        description="Deferred loan principal booked at conversion or disbursement."),
    LedgerAccountDef(
        LedgerCode.EMI_DUE_PRINCIPAL, "EMI principal receivable", LedgerClass.ASSET, "D",
        receivable=True,
        description="Matured EMI instalment principal billed to the customer."),
    LedgerAccountDef(
        LedgerCode.FEE_RECEIVABLE, "Fee receivable", LedgerClass.ASSET, "D",
        receivable=True,
        description="Customer receivable for joining, annual, replacement, and loan fees."),
    LedgerAccountDef(
        LedgerCode.CHARGE_RECEIVABLE, "Charge receivable", LedgerClass.ASSET, "D",
        receivable=True,
        description="Customer receivable for late payment, financial, and FX markup charges."),
    LedgerAccountDef(
        LedgerCode.EMI_INTEREST_RECEIVABLE, "EMI interest receivable", LedgerClass.ASSET, "D",
        receivable=True,
        description="Customer receivable for EMI finance charges."),
    LedgerAccountDef(
        LedgerCode.GST_RECEIVABLE, "GST receivable", LedgerClass.ASSET, "D",
        receivable=True,
        description="Customer receivable for GST on fees, charges, and EMI interest."),
    LedgerAccountDef(
        LedgerCode.REPAYMENT, "Customer credit balance", LedgerClass.LIABILITY, "C",
        description="Money received from the customer and not yet allocated. "
                    "Bank liability until applied."),
    LedgerAccountDef(
        LedgerCode.SURPLUS, "Customer surplus", LedgerClass.LIABILITY, "C",
        description="Refundable excess: overpayments beyond the outstanding "
                    "balance and refunds that leave the customer in credit."),
    LedgerAccountDef(
        LedgerCode.REWARDS_LIABILITY, "Rewards points liability", LedgerClass.LIABILITY, "C",
        receivable=False, system=False,
        description="Bank liability for reward points earned or adjusted onto the "
                    "customer's account; extinguished on redemption or refund reversal."),
    LedgerAccountDef(
        LedgerCode.REWARDS_EXPENSE, "Rewards program expense", LedgerClass.EXPENSE, "D",
        receivable=False, system=True,
        description="System account: bank's loyalty expense counterparty for rewards "
                    "liability accrual and adjustments."),
    LedgerAccountDef(
        LedgerCode.FEE, "Fee income", LedgerClass.INCOME, "C",
        description="Joining, annual, replacement, processing and other fees."),
    LedgerAccountDef(
        LedgerCode.CHARGE, "Charge income", LedgerClass.INCOME, "C",
        description="Late payment charge, financial charge, foreign currency markup."),
    LedgerAccountDef(
        LedgerCode.EMI_INTEREST, "EMI interest income", LedgerClass.INCOME, "C",
        description="Finance charge on instalment plans."),
    LedgerAccountDef(
        LedgerCode.GST_CGST, "GST - central", LedgerClass.LIABILITY, "C",
        description="Central GST payable on fees and interest."),
    LedgerAccountDef(
        LedgerCode.GST_SGST, "GST - state", LedgerClass.LIABILITY, "C",
        description="State GST payable on fees and interest."),
    LedgerAccountDef(
        LedgerCode.GST_IGST, "GST - integrated", LedgerClass.LIABILITY, "C",
        description="Integrated GST for inter-state supply."),
    LedgerAccountDef(
        LedgerCode.MERCHANT_PAYABLE, "Merchant payable", LedgerClass.LIABILITY, "C",
        receivable=False, system=True,
        description="System account: counterparty on a settled purchase."),
    LedgerAccountDef(
        LedgerCode.BANK_CLEARING, "Bank clearing", LedgerClass.ASSET, "D",
        receivable=False, system=True,
        description="System account: cash received into the bank."),
)

BY_CODE: dict[str, LedgerAccountDef] = {d.code.value: d for d in CHART}

#: Codes that a statement bills and that make up outstanding.
RECEIVABLE_CODES: tuple[str, ...] = tuple(
    d.code.value for d in CHART if d.receivable)

#: Codes that customers and operators see as "their" sub-ledgers.
CUSTOMER_CODES: tuple[str, ...] = tuple(
    d.code.value for d in CHART if not d.system)

GST_CODES = ("GST_CGST", "GST_SGST", "GST_IGST")

#: The main ledger: every book where the customer's own position moves (what
#: they owe, and surplus they hold). Unmatured EMI principal stays out until an
#: instalment falls due.
MAIN_LEDGER_CODES: tuple[str, ...] = (
    "PRINCIPAL", "CASH_PRINCIPAL", "EMI_DUE_PRINCIPAL",
    "FEE_RECEIVABLE", "CHARGE_RECEIVABLE", "EMI_INTEREST_RECEIVABLE",
    "GST_RECEIVABLE", "SURPLUS",
)


def normal_side(code: str) -> str:
    return BY_CODE[code].normal_side


def signed_balance(code: str, debit_total: int, credit_total: int) -> int:
    """Positive means the balance runs in the account's normal direction."""
    if normal_side(code) == "D":
        return debit_total - credit_total
    return credit_total - debit_total
