"""Numeric identifiers.

Every record gets a number from one global counter. The internal key stays a
prefixed string because foreign keys, URLs and fixtures depend on it being
opaque; the number is what people read, quote and search.

Numbers are assigned in ``before_flush``, before the unit of work compiles its
INSERTs, so the value is part of the statement. They are handed out through the
session's own transaction: a rollback returns the number, which is why the counter
is updated in the same transaction rather than in a separate one.
"""
from __future__ import annotations

from sqlalchemy import event, text
from sqlalchemy.orm import Session

from cms.models import (Account, Authorisation, BeneficiaryBankAccount, Bill,
                        BillingCycle, Client, UpiHandle,
                        Customer, CustomerRelationship, Dispute, FeeCharge,
                        LedgerEntry, LedgerVoucher, Loan, LoanInstallment, Policy,
                        Program, ServiceRequest, Settlement)

#: model -> attribute that receives the number
ASSIGNED = {
    Client: "client_number",
    CustomerRelationship: "relationship_number",
    Program: "program_number",
    Policy: "policy_number",
    Customer: "customer_number",
    Account: "account_number",
    Bill: "bill_reference",
    Loan: "loan_number",
    LoanInstallment: "emi_number",
    BillingCycle: "cycle_reference",
    ServiceRequest: "request_number",
    Dispute: "dispute_number",
    FeeCharge: "charge_number",
    Authorisation: "authorisation_number",
    Settlement: "settlement_number",
    LedgerVoucher: "voucher_number",
    LedgerEntry: "transaction_number",
    UpiHandle: "upi_handle_number",
    BeneficiaryBankAccount: "beneficiary_number",
}

#: Global 14-digit starting value (within 12-20 digit requirement & JS safe integer range)
SEQUENCE_START = 10_000_000_000_001


def next_number(session: Session) -> int:
    return int(session.execute(
        text(f"INSERT INTO number_sequence (kind, last_value) VALUES ('global', {SEQUENCE_START}) "
             "ON CONFLICT(kind) DO UPDATE SET last_value = number_sequence.last_value + 1 "
             "RETURNING last_value")
    ).scalar_one())


@event.listens_for(Session, "before_flush")
def _assign_numbers(session: Session, flush_context, instances) -> None:
    for obj in list(session.new):
        attribute = ASSIGNED.get(type(obj))
        if attribute is None or getattr(obj, attribute, None) is not None:
            continue
        setattr(obj, attribute, next_number(session))
