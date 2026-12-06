"""Starting states for the loan specialist: settled purchases, an EMI loan, an overdue account.

Purchases go through authorisation and settlement (not a bare ledger posting) so the account's used
limit moves with them; an EMI conversion needs that. Ids the cases and spec examples use are recorded
in ``world.ids`` (``entry_id``, ``entry_id_small``, ``loan_id``).
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import select

from cms.core.ids import new
from cms.models import Delinquency, LedgerEntry
from cms.services.authorisations import AuthorisationService, SettlementService
from cms.services.loans import LoanService

LAPTOP = ("Croma Laptop", 1_200_000)           # Rs 12,000
HEADPHONES = ("Boat Headphones", 300_000)      # Rs 3,000


def _purchase(session, world, merchant: str, amount_paise: int) -> str:
    auth = AuthorisationService(session).authorise(
        account_id=world.account_id, amount_paise=amount_paise, merchant_name=merchant)
    SettlementService(session).settle(auth.authorisation_id)
    session.flush()
    entry = session.scalars(select(LedgerEntry).where(
        LedgerEntry.account_id == world.account_id, LedgerEntry.ledger_code == "PRINCIPAL",
        LedgerEntry.entry_direction == "D", LedgerEntry.narrative == merchant)).first()
    return entry.entry_id


def _loan_purchases(session, world) -> None:
    """Two settled purchases (a Rs 12,000 laptop and Rs 3,000 headphones), neither an EMI yet."""
    world.ids["entry_id"] = _purchase(session, world, *LAPTOP)
    world.ids["entry_id_small"] = _purchase(session, world, *HEADPHONES)


def _loan_active(session, world) -> None:
    """The laptop already converted to a 6-month EMI loan (created today, so inside any cancellation
    period); the headphones are still an ordinary purchase."""
    _loan_purchases(session, world)
    service = LoanService(session)
    quote = service.quote_conversion(world.account_id, entry_ids=[world.ids["entry_id"]], tenure_months=6)
    loan = service.convert(world.account_id, quote_id=quote.quote_id, consent_ref="eval-setup")
    world.ids["loan_id"] = loan.loan_id


def _overdue(session, world) -> None:
    session.add(Delinquency(
        delinquency_id=new("delinquency"), account_id=world.account_id, dpd=45, bucket="BUCKET_30_59",
        overdue_amount_paise=500_000, delinquency_status="DELINQUENT", as_of=date.today()))
    session.flush()


def _loan_overdue(session, world) -> None:
    """Purchases on an account 45 days overdue: the EMI quote is refused."""
    _loan_purchases(session, world)
    _overdue(session, world)


def _ots_overdue(session, world) -> None:
    """Rs 15,000 outstanding, Rs 5,000 of it overdue (45 days): a settlement is possible."""
    _loan_purchases(session, world)
    _overdue(session, world)


def _ots_open(session, world) -> None:
    """The same overdue account with a settlement request already open (waiting for a team)."""
    from cms.services.voice_requests import VoiceRequestService

    _ots_overdue(session, world)
    VoiceRequestService(session).create(
        account_id=world.account_id, code="ONE_TIME_SETTLEMENT", actor="eval-setup",
        parameters={"settlement_amount_paise": 800_000}, requested_amount_paise=700_000,
        reason="financial hardship")


SETUPS = {"loan_purchases": _loan_purchases, "loan_active": _loan_active, "loan_overdue": _loan_overdue,
          "ots_overdue": _ots_overdue, "ots_open": _ots_open}
