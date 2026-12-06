"""Starting states for the waiver specialist: spend this cycle, fees on the account."""
from __future__ import annotations

from cms.models import Account
from cms.services.fees import FeeService
from cms.services.ledger import LedgerService, Line


def _spend(session, world, *, count: int = 3, amount_paise: int = 200_000) -> None:
    """Settled spend this cycle: enough activity for the waiver gating criteria."""
    account = session.get(Account, world.account_id)
    ledger = LedgerService(session)
    for i in range(count):
        ledger.post_voucher(
            account=account, event_type="PURCHASE_SETTLEMENT",
            lines=[Line("PRINCIPAL", "D", amount_paise, component="PURCHASE"),
                   Line("MERCHANT_PAYABLE", "C", amount_paise, component="PURCHASE")],
            narrative=f"Eval spend #{i + 1}")
    session.flush()


def _late_fee_only(session, world) -> None:
    fee = FeeService(session).charge_amount(world.account_id, fee_code="LATE_PAYMENT_CHARGE",
                                            fee_amount_paise=10_000)
    world.ids["fee_charge_id"] = fee.fee_charge_id


def _late_fee(session, world) -> None:
    """A Rs 100 late payment charge on an account with healthy spend: eligible, auto-resolved."""
    _spend(session, world)
    _late_fee_only(session, world)


def _late_fee_big(session, world) -> None:
    """A Rs 750 late payment charge: above the auto limit, so it needs approval."""
    _spend(session, world)
    fee = FeeService(session).charge_amount(world.account_id, fee_code="LATE_PAYMENT_CHARGE",
                                            fee_amount_paise=75_000)
    world.ids["fee_charge_id"] = fee.fee_charge_id


def _late_and_annual_fee(session, world) -> None:
    """A late payment charge and an annual fee: 'which fee?' is a real question."""
    _late_fee(session, world)
    annual = FeeService(session).charge_amount(world.account_id, fee_code="ANNUAL_MEMBERSHIP_FEE",
                                               fee_amount_paise=50_000)
    world.ids["annual_fee_charge_id"] = annual.fee_charge_id


SETUPS = {"late_fee": _late_fee, "late_fee_no_spend": _late_fee_only, "late_fee_big": _late_fee_big,
          "late_and_annual_fee": _late_and_annual_fee}


def _emi_interest(session, world) -> None:
    """An EMI interest entry of Rs 250 on an account with healthy spend (a posted instalment's interest line)."""
    from cms.domain.chart import LedgerCode
    from cms.domain.enums import LedgerEvent

    _spend(session, world)
    account = session.get(Account, world.account_id)
    LedgerService(session).post_voucher(
        account=account, event_type=LedgerEvent.EMI_BOOKING.value,
        lines=[Line(LedgerCode.EMI_INTEREST_RECEIVABLE.value, "D", 25_000, component="INTEREST",
                    narrative="EMI 1 interest"),
               Line(LedgerCode.EMI_INTEREST.value, "C", 25_000, component="INTEREST",
                    narrative="EMI 1 interest")],
        narrative="Eval EMI interest")
    session.flush()
    from sqlalchemy import select

    from cms.models import LedgerEntry

    entry = session.scalars(select(LedgerEntry).where(
        LedgerEntry.account_id == world.account_id, LedgerEntry.ledger_code == "EMI_INTEREST_RECEIVABLE",
        LedgerEntry.entry_direction == "D")).first()
    world.ids["entry_id"] = entry.entry_id


SETUPS["emi_interest"] = _emi_interest
