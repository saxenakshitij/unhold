"""Starting states for the servicing specialist: an address changed lately, a surplus with a saved
bank account, an account with something owed, a closed account, a freeze already in place."""
from __future__ import annotations

from sqlalchemy import select

from cms.core.ids import new
from cms.models import Account, BeneficiaryBankAccount, Customer
from cms.services.blockcodes import BlockCodeService
from cms.services.billing import BillingService
from cms.services.ledger import LedgerService, Line
from cms.services.service_requests import ServiceRequestService


def _owes(session, world, *, amount_paise: int = 300_000) -> None:
    """Money still owed on the account: closing it is not possible."""
    account = session.get(Account, world.account_id)
    LedgerService(session).post_voucher(
        account=account, event_type="PURCHASE_SETTLEMENT",
        lines=[Line("PRINCIPAL", "D", amount_paise, component="PURCHASE"),
               Line("MERCHANT_PAYABLE", "C", amount_paise, component="PURCHASE")],
        narrative="Eval spend")
    session.flush()


def _surplus_only(session, world, *, amount_paise: int = 250_000) -> None:
    """An overpayment: money the bank holds for the customer."""
    BillingService(session).receive_repayment(world.account_id, amount_paise=amount_paise, channel="PG")
    session.flush()


def _beneficiary(session, world) -> None:
    account = session.get(Account, world.account_id)
    customer = session.get(Customer, account.customer_id)
    ben = BeneficiaryBankAccount(
        beneficiary_id=new("beneficiary"), relationship_id=customer.relationship_id,
        customer_id=customer.customer_id, account_holder_name=world.persona.name,
        bank_name="HDFC Bank", account_number_masked="XXXXXXXX4521", account_number_last4="4521",
        ifsc_code="HDFC0000240", account_type="SAVINGS", status="ACTIVE")
    session.add(ben)
    session.flush()
    world.ids["beneficiary_id"] = ben.beneficiary_id


def _surplus(session, world) -> None:
    """A Rs 2,500 surplus and one saved bank account (HDFC Bank, ending 4521)."""
    _surplus_only(session, world)
    _beneficiary(session, world)


def _closed(session, world) -> None:
    """The account is closed and nothing is owed: a no-objection certificate can be issued."""
    account = session.get(Account, world.account_id)
    account.account_status = "USER_CLOSED"
    account.account_lifecycle = "CLOSED"
    session.flush()


def _frozen(session, world) -> None:
    """A temporary freeze the customer asked for earlier."""
    BlockCodeService(session).apply(account_id=world.account_id, alias="ACCOUNT_TEMP_BLOCK",
                                    reason="eval setup", actor="eval", event="CRM_STP")


def _address_changed_lately(session, world) -> None:
    """An address change completed today: the cooling-off period has not passed."""
    ServiceRequestService(session).create(
        account_id=world.account_id, catalogue_code="ADDRESS_CHANGE", actor="eval", channel="VOICE",
        parameters={"line1": "7 Old Street", "city": "Pune", "state": "Maharashtra", "pincode": "411001"})
    session.flush()


def _statement(session, world) -> None:
    """One issued statement (spend, then the cycle's statement run)."""
    from sqlalchemy import select as _select

    from cms.models import Bill

    _owes(session, world, amount_paise=120_000)
    bill = BillingService(session).run_statement(world.account_id)
    session.flush()
    world.ids["bill_id"] = bill.bill_id or session.scalar(
        _select(Bill.bill_id).where(Bill.account_id == world.account_id))


SETUPS = {"owes_money": _owes, "surplus": _surplus, "surplus_no_bank": _surplus_only,
          "account_closed": _closed, "account_frozen": _frozen,
          "address_changed_lately": _address_changed_lately, "statement": _statement}
