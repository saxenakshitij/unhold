"""Starting states for the complaint specialist: card purchases, a pending hold, a wrong fee, a block code.

Each setup records the ids a spec example or an eval case needs in ``world.ids``
(``entry_id``, ``authorisation_id``, ``fee_charge_id``, ``applied_block_code_id``)."""
from __future__ import annotations

from sqlalchemy import select

from cms.models import LedgerEntry
from cms.services.authorisations import AuthorisationService, SettlementService
from cms.services.fees import FeeService


def _settled_purchase(session, world, *, amount_paise: int, merchant: str, suffix: str = "") -> None:
    """An authorised card purchase that has settled: a debit on the ledger tied to its authorisation
    (the shape a chargeback needs)."""
    auth = AuthorisationService(session).authorise(
        account_id=world.account_id, amount_paise=amount_paise, channel="POS",
        card_id=world.card_id, merchant_name=merchant)
    settlement = SettlementService(session).settle(auth.authorisation_id)
    session.flush()
    entry = session.scalars(select(LedgerEntry).where(
        LedgerEntry.voucher_id == settlement.voucher_id, LedgerEntry.entry_direction == "D",
        LedgerEntry.ledger_code == "PRINCIPAL")).first()
    world.ids[f"entry_id{suffix}"] = entry.entry_id
    world.ids[f"settled_authorisation_id{suffix}"] = auth.authorisation_id


def _purchase(session, world) -> None:
    """One Rs 4,999 purchase at XYZ Electronics, settled."""
    _settled_purchase(session, world, amount_paise=499_900, merchant="XYZ Electronics")


def _charged_twice(session, world) -> None:
    """The same Rs 1,299 purchase at Fresh Mart settled twice (entry_id and entry_id_2)."""
    _settled_purchase(session, world, amount_paise=129_900, merchant="Fresh Mart")
    _settled_purchase(session, world, amount_paise=129_900, merchant="Fresh Mart", suffix="_2")


def _pending_hold(session, world) -> None:
    """A Rs 2,500 authorisation at Blue Sky Travels that has not settled: a hold on the limit."""
    auth = AuthorisationService(session).authorise(
        account_id=world.account_id, amount_paise=250_000, channel="ECOM",
        card_id=world.card_id, merchant_name="Blue Sky Travels")
    session.flush()
    world.ids["authorisation_id"] = auth.authorisation_id


def _wrong_fee(session, world) -> None:
    """A Rs 500 annual membership fee on the account (a charge the caller may say is wrong)."""
    fee = FeeService(session).charge_amount(world.account_id, fee_code="ANNUAL_MEMBERSHIP_FEE",
                                            fee_amount_paise=50_000)
    world.ids["fee_charge_id"] = fee.fee_charge_id


def _account_block(session, world) -> None:
    """A temporary account-level restriction the caller did not ask for (a delinquency block code)."""
    from cms.services.blockcodes import BlockCodeService

    applied = BlockCodeService(session).apply(
        account_id=world.account_id, alias="ACCOUNT_DELINQUENT_B30", reason="eval setup",
        actor="eval", event="BACKOFFICE")
    session.flush()
    world.ids["applied_block_code_id"] = applied.applied_block_code_id


SETUPS = {"purchase": _purchase, "charged_twice": _charged_twice, "pending_hold": _pending_hold,
          "wrong_fee": _wrong_fee, "account_block": _account_block}
