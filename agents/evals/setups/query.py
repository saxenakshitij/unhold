"""Starting states for the query specialist: spend, a fee, a loan, an earlier request."""
from __future__ import annotations

from cms.models import Account
from cms.services.fees import FeeService
from cms.services.ledger import LedgerService, Line


def _spend(session, world, *, count: int = 3, amount_paise: int = 200_000) -> None:
    """Settled purchases this cycle (3 x Rs 2,000): something is owed and the limit is used."""
    account = session.get(Account, world.account_id)
    ledger = LedgerService(session)
    for i in range(count):
        ledger.post_voucher(
            account=account, event_type="PURCHASE_SETTLEMENT",
            lines=[Line("PRINCIPAL", "D", amount_paise, component="PURCHASE"),
                   Line("MERCHANT_PAYABLE", "C", amount_paise, component="PURCHASE")],
            narrative=f"Eval spend #{i + 1}")
    session.flush()


def _late_fee_on_account(session, world) -> None:
    """A Rs 100 late payment charge (GST on top), on an account with some spend."""
    _spend(session, world)
    fee = FeeService(session).charge_amount(world.account_id, fee_code="LATE_PAYMENT_CHARGE",
                                            fee_amount_paise=10_000)
    world.ids["fee_charge_id"] = fee.fee_charge_id


def _open_loan(session, world) -> None:
    """One purchase of Rs 12,000 converted to a 6-month EMI loan."""
    from cms.services.authorisations import AuthorisationService, SettlementService
    from cms.services.loans import LoanService

    auth = AuthorisationService(session).authorise(
        account_id=world.account_id, amount_paise=1_200_000, merchant_name="Eval Store")
    SettlementService(session).settle(auth.authorisation_id)
    entry = next(e for e in LedgerService(session).entries(world.account_id, ledger_code="PRINCIPAL")
                 if e.entry_direction == "D" and e.component == "PURCHASE")
    loans = LoanService(session)
    quote = loans.quote_conversion(world.account_id, entry_ids=[entry.entry_id], tenure_months=6)
    loan = loans.convert(world.account_id, quote_id=quote.quote_id, consent_ref="eval-setup")
    world.ids["loan_id"] = loan.loan_id


def _earlier_request(session, world) -> None:
    """A card replacement the caller raised earlier, still waiting for approval."""
    from cms.services.service_requests import ServiceRequestService

    request = ServiceRequestService(session).create(
        account_id=world.account_id, catalogue_code="CARD_REPLACEMENT", actor="eval",
        parameters={"card_id": world.card_id, "reason": "damaged card"})
    world.ids["service_request_id"] = request.service_request_id


SETUPS = {"query_spend": _spend, "query_late_fee": _late_fee_on_account, "query_open_loan": _open_loan,
          "query_earlier_request": _earlier_request}
