"""ORM models.

Hierarchy
---------
``Client`` (the bank) → ``CustomerRelationship`` → ``Customer`` (one per program
the relationship holds an account in).

``Product`` (CREDIT_CARD / CREDIT_LINE / PREPAID_CARD) → ``Program`` (a concrete
issuance, e.g. "Sapphiro Credit Card") → ``Account``.

Policies are atomic and **program-scoped**: a fee policy carries one fee's
definition, a waiver policy governs one waiver type, and the loan / foreclosure /
cancellation policies are optional.

Money
-----
Integer paise, ``*_paise`` suffix, never float.

Posting
-------
``Authorisation`` and ``Settlement`` are separate events and separate rows. An
authorisation moves no money: it creates a limit hold and nothing else. Only a
settlement creates a ``LedgerVoucher`` and its ``LedgerEntry`` lines.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import (BigInteger, Boolean, Date, Float, ForeignKey, Index, Integer, JSON, String,
                        Text, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from cms.core.db import Base
from cms.core.types import UTCDateTime

BigPaise = BigInteger


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, onupdate=utcnow, nullable=False)


# ---------------------------------------------------------------------------
# Institution hierarchy
# ---------------------------------------------------------------------------
class NumberSequence(Base):
    """One global counter. Every record gets the next number, so a number is
    unique across the whole system and unambiguous in search."""

    __tablename__ = "number_sequence"

    kind: Mapped[str] = mapped_column(String(24), primary_key=True)
    last_value: Mapped[int] = mapped_column(BigInteger, default=0)


class Client(Base, TimestampMixin):
    client_number: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    """One specific bank. Everything is scoped to a client."""

    __tablename__ = "client"

    client_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    client_code: Mapped[str] = mapped_column(String(24), unique=True, nullable=False)
    client_name: Mapped[str] = mapped_column(String(160), nullable=False)
    state_code: Mapped[str] = mapped_column(String(2), nullable=False)
    gst_mode: Mapped[str] = mapped_column(String(8), default="INTRA", nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="INR", nullable=False)
    timezone: Mapped[str] = mapped_column(String(48), default="Asia/Kolkata")
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE", nullable=False)


class CustomerRelationship(Base, TimestampMixin):
    relationship_number: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    """The customer as the bank knows them, independent of any product.

    One relationship may hold customers in several programs.
    """

    __tablename__ = "customer_relationship"

    relationship_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("client.client_id"), nullable=False,
                                           index=True)
    external_ref: Mapped[str | None] = mapped_column(String(64), index=True)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    primary_mobile: Mapped[str] = mapped_column(String(15), nullable=False)
    email: Mapped[str | None] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE", nullable=False)


class Product(Base, TimestampMixin):
    """The *type* of credit instrument."""

    __tablename__ = "product"

    product_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    product_code: Mapped[str] = mapped_column(String(24), unique=True, nullable=False)
    product_type: Mapped[str] = mapped_column(String(24), nullable=False)
    product_name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(String(240))
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE", nullable=False)


class Program(Base, TimestampMixin):
    program_number: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    """A concrete issuance of a product by a client, e.g. "Sapphiro Credit Card".

    Every policy hangs off a program; every account is opened against exactly one
    program.
    """

    __tablename__ = "program"
    __table_args__ = (UniqueConstraint("client_id", "programme_code"),)

    program_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("client.client_id"), nullable=False,
                                           index=True)
    product_id: Mapped[str] = mapped_column(ForeignKey("product.product_id"),
                                            nullable=False)
    programme_code: Mapped[str] = mapped_column(String(32), nullable=False)
    program_name: Mapped[str] = mapped_column(String(120), nullable=False)

    currency: Mapped[str] = mapped_column(String(3), default="INR", nullable=False)
    interest_free_days: Mapped[int] = mapped_column(Integer, default=20, nullable=False)
    grace_days: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    default_bill_type: Mapped[str] = mapped_column(String(32), nullable=False)
    gst_bp: Mapped[int] = mapped_column(Integer, default=1800, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE", nullable=False)
    created_by: Mapped[str] = mapped_column(String(80), default="seed")
    approved_by: Mapped[str | None] = mapped_column(String(80))


class Customer(Base, TimestampMixin):
    customer_number: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    """A customer record for one relationship in one program."""

    __tablename__ = "customer"
    __table_args__ = (UniqueConstraint("relationship_id", "program_id"),)

    customer_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    relationship_id: Mapped[str] = mapped_column(
        ForeignKey("customer_relationship.relationship_id"), nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("client.client_id"), nullable=False)
    program_id: Mapped[str] = mapped_column(ForeignKey("program.program_id"), nullable=False)

    customer_cif: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    customer_title: Mapped[str | None] = mapped_column(String(10))
    customer_first_name: Mapped[str] = mapped_column(String(80), nullable=False)
    customer_middle_name: Mapped[str | None] = mapped_column(String(80))
    customer_last_name: Mapped[str] = mapped_column(String(80), nullable=False)
    customer_full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    customer_dob: Mapped[date | None] = mapped_column(Date)
    customer_gender: Mapped[str | None] = mapped_column(String(12))
    customer_father_name: Mapped[str | None] = mapped_column(String(120))
    customer_mother_name: Mapped[str | None] = mapped_column(String(120))
    customer_occupation: Mapped[str | None] = mapped_column(String(80))
    customer_annual_income_paise: Mapped[int | None] = mapped_column(BigPaise)
    customer_mobile_number: Mapped[str] = mapped_column(String(15), nullable=False)
    customer_email_id: Mapped[str | None] = mapped_column(String(120))
    # Language the agents open calls and chats in (cms.domain.languages code).
    customer_preferred_language: Mapped[str | None] = mapped_column(String(16))
    customer_nationality: Mapped[str | None] = mapped_column(String(40), default="INDIAN")
    customer_kyc_status: Mapped[str] = mapped_column(String(20), default="ACTIVE",
                                                     nullable=False)
    customer_status: Mapped[str] = mapped_column(String(20), default="ACTIVE",
                                                 nullable=False)

    accounts: Mapped[list["Account"]] = relationship(back_populates="customer")


class CustomerAddress(Base, TimestampMixin):
    __tablename__ = "customer_address"
    __table_args__ = (UniqueConstraint("customer_id", "customer_address_type"),)

    customer_address_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customer.customer_id"),
                                             nullable=False)
    customer_address_type: Mapped[str] = mapped_column(String(20), nullable=False)
    customer_address_line1: Mapped[str] = mapped_column(String(200), nullable=False)
    customer_address_line2: Mapped[str | None] = mapped_column(String(200))
    customer_address_city: Mapped[str] = mapped_column(String(80), nullable=False)
    customer_address_state: Mapped[str] = mapped_column(String(80), nullable=False)
    customer_address_country: Mapped[str] = mapped_column(String(60), default="INDIA")
    customer_address_pincode: Mapped[str] = mapped_column(String(6), nullable=False)


class CustomerOvd(Base, TimestampMixin):
    __tablename__ = "customer_ovd"

    customer_ovd_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customer.customer_id"),
                                             nullable=False)
    customer_ovd_id_type: Mapped[str] = mapped_column(String(24), nullable=False)
    customer_ovd_id_number_masked: Mapped[str] = mapped_column(String(20), nullable=False)
    customer_ovd_valid_from: Mapped[date | None] = mapped_column(Date)
    customer_ovd_valid_till: Mapped[date | None] = mapped_column(Date)


class BeneficiaryBankAccount(Base, TimestampMixin):
    beneficiary_number: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    __tablename__ = "beneficiary_bank_account"

    beneficiary_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    relationship_id: Mapped[str] = mapped_column(
        ForeignKey("customer_relationship.relationship_id"), nullable=False, index=True)
    customer_id: Mapped[str] = mapped_column(
        ForeignKey("customer.customer_id"), nullable=False, index=True)
    account_holder_name: Mapped[str] = mapped_column(String(140), nullable=False)
    bank_name: Mapped[str] = mapped_column(String(120), nullable=False)
    account_number_masked: Mapped[str] = mapped_column(String(32), nullable=False)
    account_number_last4: Mapped[str] = mapped_column(String(4), nullable=False)
    ifsc_code: Mapped[str] = mapped_column(String(16), nullable=False)
    account_type: Mapped[str] = mapped_column(String(16), default="SAVINGS", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE", nullable=False)


class CustomerConsent(Base, TimestampMixin):
    __tablename__ = "customer_consent"

    customer_consent_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customer.customer_id"),
                                             nullable=False)
    program_id: Mapped[str] = mapped_column(ForeignKey("program.program_id"),
                                            nullable=False)
    customer_consent_type: Mapped[str] = mapped_column(String(48), nullable=False)
    customer_consent_version: Mapped[int] = mapped_column(Integer, default=1)
    customer_consent_timestamp: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow)
    document_id: Mapped[str | None] = mapped_column(String(40))
    remarks: Mapped[str | None] = mapped_column(String(200))


# ---------------------------------------------------------------------------
# Policies: atomic, program-scoped, versioned
# ---------------------------------------------------------------------------
class Policy(Base, TimestampMixin):
    policy_number: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    __tablename__ = "policy"
    __table_args__ = (UniqueConstraint("program_id", "policy_code", "policy_version"),)

    policy_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    program_id: Mapped[str] = mapped_column(ForeignKey("program.program_id"),
                                            nullable=False, index=True)
    policy_category: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    policy_code: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    policy_name: Mapped[str] = mapped_column(String(120), nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    policy_status: Mapped[str] = mapped_column(String(16), default="DRAFT")
    rules: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_to: Mapped[date | None] = mapped_column(Date)
    description: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(80), default="system")
    approved_by: Mapped[str | None] = mapped_column(String(80))


# ---------------------------------------------------------------------------
# Account and instruments
# ---------------------------------------------------------------------------
class Account(Base, TimestampMixin):
    account_number: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    __tablename__ = "account"

    account_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customer.customer_id"),
                                             nullable=False, index=True)
    program_id: Mapped[str] = mapped_column(ForeignKey("program.program_id"),
                                            nullable=False)
    client_id: Mapped[str] = mapped_column(ForeignKey("client.client_id"), nullable=False)

    account_status: Mapped[str] = mapped_column(String(24), default="ACTIVE", nullable=False)
    account_lifecycle: Mapped[str] = mapped_column(String(20), default="ACTIVE",
                                                   nullable=False)
    account_sub_status: Mapped[str | None] = mapped_column(String(20))
    account_overlimit_opted: Mapped[bool] = mapped_column(Boolean, default=False)

    currency: Mapped[str] = mapped_column(String(3), default="INR")
    account_open_date: Mapped[date] = mapped_column(Date, default=date.today)
    interest_free_days: Mapped[int] = mapped_column(Integer, default=20)
    bill_type: Mapped[str] = mapped_column(String(32), default="STANDARD_MAD_TAD")

    last_statement_date: Mapped[date | None] = mapped_column(Date)
    next_statement_date: Mapped[date | None] = mapped_column(Date)
    last_payment_date: Mapped[date | None] = mapped_column(Date)
    last_payment_paise: Mapped[int | None] = mapped_column(BigPaise)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    closure_reason: Mapped[str | None] = mapped_column(String(120))

    customer: Mapped["Customer"] = relationship(back_populates="accounts")
    limits: Mapped["AccountLimits"] = relationship(
        back_populates="account", uselist=False, cascade="all, delete-orphan")


class AccountLimits(Base, TimestampMixin):
    """The credit position, in the ten parameters the desk works with.

    Stored: Total, Used, Cash Used, Cash Total (the sub-limit cap) and the four
    hold buckets. Derived: Open To Buy and Cash Open To Buy.

        Open To Buy      = Total - Used - (authorisation + dispute + surplus + EMI holds)
        Cash Open To Buy = cash total - cash used - cash authorisation hold,
                           capped by Open To Buy
    """

    __tablename__ = "account_limits"

    account_limit_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            unique=True, nullable=False)

    # -- Total / Used ------------------------------------------------------
    account_allocated_limit: Mapped[int] = mapped_column(BigPaise, default=0,
                                                         nullable=False)
    account_used_limit: Mapped[int] = mapped_column(BigPaise, default=0,
                                                    nullable=False)
    account_allocated_cash_limit: Mapped[int] = mapped_column(BigPaise, default=0,
                                                              nullable=False)
    account_used_cash_limit: Mapped[int] = mapped_column(BigPaise, default=0,
                                                         nullable=False)

    # -- holds -------------------------------------------------------------
    account_hold_authorisation: Mapped[int] = mapped_column(BigPaise, default=0,
                                                            nullable=False)
    account_hold_cash: Mapped[int] = mapped_column(BigPaise, default=0,
                                                   nullable=False)
    account_hold_dispute: Mapped[int] = mapped_column(BigPaise, default=0,
                                                      nullable=False)
    account_hold_surplus: Mapped[int] = mapped_column(BigPaise, default=0,
                                                      nullable=False)
    account_hold_emi: Mapped[int] = mapped_column(BigPaise, default=0,
                                                  nullable=False)

    # -- surplus -----------------------------------------------------------
    account_surplus: Mapped[int] = mapped_column(BigPaise, default=0, nullable=False)

    account: Mapped["Account"] = relationship(back_populates="limits")

    @property
    def total_holds(self) -> int:
        return (self.account_hold_authorisation + self.account_hold_dispute
                + self.account_hold_surplus + self.account_hold_emi)

    @property
    def open_to_buy(self) -> int:
        return max(0, self.account_allocated_limit - self.account_used_limit
                   - self.total_holds)

    @property
    def cash_open_to_buy(self) -> int:
        cash = (self.account_allocated_cash_limit - self.account_used_cash_limit
                - self.account_hold_cash)
        return max(0, min(cash, self.open_to_buy))


class AccountLimitAudit(Base, TimestampMixin):
    __tablename__ = "account_limit_audit"

    account_limit_audit_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(40), index=True, nullable=False)
    account_new_allocated_limit: Mapped[int] = mapped_column(BigPaise)
    account_old_allocated_limit: Mapped[int] = mapped_column(BigPaise)
    account_new_available_limit: Mapped[int] = mapped_column(BigPaise)
    account_old_available_limit: Mapped[int] = mapped_column(BigPaise)
    account_new_hold_limit: Mapped[int] = mapped_column(BigPaise)
    account_old_hold_limit: Mapped[int] = mapped_column(BigPaise)
    account_new_used_limit: Mapped[int] = mapped_column(BigPaise)
    account_old_used_limit: Mapped[int] = mapped_column(BigPaise)
    change_reason: Mapped[str | None] = mapped_column(String(200))
    changed_by: Mapped[str | None] = mapped_column(String(80))


class AccountFormFactor(Base, TimestampMixin):
    __tablename__ = "account_form_factors"

    account_form_factor_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    account_form_factor_type: Mapped[str] = mapped_column(String(12), nullable=False)
    account_form_factor_entity_id: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="ACTIVE")


class UpiHandle(Base, TimestampMixin):
    """A UPI handle the customer transacts with, optionally linked to a card."""

    __tablename__ = "upi_handle"
    __table_args__ = (UniqueConstraint("vpa"),)

    upi_handle_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    upi_handle_number: Mapped[int | None] = mapped_column(BigInteger, unique=True,
                                                          index=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    card_id: Mapped[str | None] = mapped_column(String(40))
    vpa: Mapped[str] = mapped_column(String(120), nullable=False)
    handle_status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    device_ref: Mapped[str | None] = mapped_column(String(64))


class Card(Base, TimestampMixin):
    __tablename__ = "card"

    card_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    program_id: Mapped[str] = mapped_column(String(40), nullable=False)
    card_network: Mapped[str] = mapped_column(String(16), nullable=False)
    card_category: Mapped[str] = mapped_column(String(28), nullable=False)
    card_status: Mapped[str] = mapped_column(String(20), default="ISSUED", nullable=False)
    card_last_four_digits: Mapped[str] = mapped_column(String(4), nullable=False)
    card_expiry_date: Mapped[date] = mapped_column(Date, nullable=False)
    card_customer_name: Mapped[str] = mapped_column(String(120), nullable=False)
    card_activation_date: Mapped[datetime | None] = mapped_column(UTCDateTime())
    kit_id: Mapped[str | None] = mapped_column(String(40))
    replaced_card_id: Mapped[str | None] = mapped_column(String(40))
    replacement_reason: Mapped[str | None] = mapped_column(String(120))
    upi_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    #: Position on the program's CARD_UPGRADE path (e.g. CLASSIC -> GOLD -> PLATINUM).
    card_variant: Mapped[str] = mapped_column(String(24), default="CLASSIC")

    domestic_atm: Mapped[bool] = mapped_column(Boolean, default=True)
    domestic_pos: Mapped[bool] = mapped_column(Boolean, default=True)
    domestic_ecom: Mapped[bool] = mapped_column(Boolean, default=True)
    domestic_contactless: Mapped[bool] = mapped_column(Boolean, default=True)
    international_atm: Mapped[bool] = mapped_column(Boolean, default=False)
    international_pos: Mapped[bool] = mapped_column(Boolean, default=False)
    international_ecom: Mapped[bool] = mapped_column(Boolean, default=False)
    international_contactless: Mapped[bool] = mapped_column(Boolean, default=False)


# ---------------------------------------------------------------------------
# Authorisation and settlement: two events, two entities
# ---------------------------------------------------------------------------
class Authorisation(Base, TimestampMixin):
    authorisation_number: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    """A spend request. Moves no money and posts no ledger entry.

    It may hold credit; the hold is released or converted by the settlement.
    """

    __tablename__ = "authorisation"
    __table_args__ = (Index("ix_auth_account_status", "account_id", "authorisation_status"),)

    authorisation_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    card_id: Mapped[str | None] = mapped_column(String(40))
    program_id: Mapped[str] = mapped_column(String(40), nullable=False)
    authorisation_amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    transaction_currency: Mapped[str] = mapped_column(String(3), default="INR")
    billing_currency: Mapped[str] = mapped_column(String(3), default="INR")
    billing_amount_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    due_amount_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    authorisation_status: Mapped[str] = mapped_column(
        String(12), default="AUTHORISED", nullable=False)
    transaction_channel: Mapped[str] = mapped_column(String(24), default="ECOM")
    merchant_name: Mapped[str | None] = mapped_column(String(120))
    merchant_category_code: Mapped[str | None] = mapped_column(String(8))
    external_ref: Mapped[str | None] = mapped_column(String(80), index=True)
    hold_id: Mapped[str | None] = mapped_column(String(40))
    authorised_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    response_code: Mapped[str | None] = mapped_column(String(8))


class Settlement(Base, TimestampMixin):
    settlement_number: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    """A settlement of an earlier authorisation. This is where money moves."""

    __tablename__ = "settlement"

    settlement_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    authorisation_id: Mapped[str] = mapped_column(
        ForeignKey("authorisation.authorisation_id"), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    program_id: Mapped[str] = mapped_column(String(40), nullable=False)
    settled_amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    transaction_currency: Mapped[str] = mapped_column(String(3), default="INR")
    billing_currency: Mapped[str] = mapped_column(String(3), default="INR")
    billing_amount_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    due_amount_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    settlement_type: Mapped[str] = mapped_column(String(10), default="PURCHASE",
                                                 nullable=False)
    refund_of_settlement_id: Mapped[str | None] = mapped_column(String(40), index=True)
    settlement_status: Mapped[str] = mapped_column(String(12), default="POSTED")
    voucher_id: Mapped[str | None] = mapped_column(String(40))
    batch_ref: Mapped[str | None] = mapped_column(String(80))
    settled_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    variance_paise: Mapped[int] = mapped_column(BigPaise, default=0)


class LimitHold(Base, TimestampMixin):
    __tablename__ = "limit_hold"

    hold_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    authorisation_id: Mapped[str | None] = mapped_column(String(40), index=True)
    hold_kind: Mapped[str] = mapped_column(String(20), default="AUTHORISATION")
    bucket: Mapped[str] = mapped_column(String(24), default="OVERALL")
    amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="ACTIVE")
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


# ---------------------------------------------------------------------------
# Ledger: one voucher, many balanced entries, typed sub-ledger balances
# ---------------------------------------------------------------------------
class LedgerVoucher(Base, TimestampMixin):
    voucher_number: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    __tablename__ = "ledger_voucher"

    voucher_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    program_id: Mapped[str] = mapped_column(String(40), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_type: Mapped[str | None] = mapped_column(String(24))
    source_id: Mapped[str | None] = mapped_column(String(40), index=True)
    value_date: Mapped[date] = mapped_column(Date, nullable=False)
    posted_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    narrative: Mapped[str | None] = mapped_column(String(240))
    bill_id: Mapped[str | None] = mapped_column(String(40), index=True)
    total_debit_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    total_credit_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    operation_id: Mapped[str | None] = mapped_column(String(40), index=True)


class LedgerEntry(Base, TimestampMixin):
    """The common ledger. Every principal, EMI principal, interest, fee, charge,
    GST and repayment posting lands here, exactly once."""

    __tablename__ = "ledger_entry"
    __table_args__ = (
        Index("ix_entry_account_code", "account_id", "ledger_code"),
        Index("ix_entry_account_billed", "account_id", "is_billed"),
    )

    entry_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    transaction_number: Mapped[int | None] = mapped_column(BigInteger, unique=True,
                                                           index=True)
    voucher_id: Mapped[str] = mapped_column(ForeignKey("ledger_voucher.voucher_id"),
                                            nullable=False, index=True)
    client_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    program_id: Mapped[str] = mapped_column(String(40), nullable=False)
    ledger_code: Mapped[str] = mapped_column(String(24), nullable=False)
    transaction_type: Mapped[str] = mapped_column(String(24), nullable=False)
    transaction_code: Mapped[str] = mapped_column(String(32), nullable=False)
    entry_direction: Mapped[str] = mapped_column(String(1), nullable=False)  # D / C

    # Currency and amounts. Transaction amounts are in the currency the event
    # happened in; billing amounts are what the statement bills, which differ once
    # a foreign-currency transaction is converted.
    transaction_currency: Mapped[str] = mapped_column(String(3), default="INR")
    transaction_amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    billing_currency: Mapped[str] = mapped_column(String(3), default="INR")
    billing_amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)

    #: Signed contribution to what the customer owes. Positive increases the
    #: outstanding balance, negative reduces it, and non-customer accounts
    #: (merchant payable, bank clearing) carry zero. The sum is the outstanding.
    due_amount_paise: Mapped[int] = mapped_column(BigPaise, default=0, nullable=False)

    component: Mapped[str | None] = mapped_column(String(24))
    transaction_date: Mapped[date] = mapped_column(Date, nullable=False)
    value_date: Mapped[date] = mapped_column(Date, nullable=False)
    posted_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    is_billed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    billing_cycle_id: Mapped[str | None] = mapped_column(String(40), index=True)
    billing_cycle_number: Mapped[int | None] = mapped_column(BigInteger, index=True)
    bill_id: Mapped[str | None] = mapped_column(String(40), index=True)
    bill_number: Mapped[int | None] = mapped_column(BigInteger, index=True)
    merchant_name: Mapped[str | None] = mapped_column(String(120))
    narrative: Mapped[str | None] = mapped_column(String(240))
    reversal_of: Mapped[str | None] = mapped_column(String(40))


class LedgerAccount(Base, TimestampMixin):
    """One sub-ledger per account per ledger code: its own debit/credit totals."""

    __tablename__ = "ledger_account"
    __table_args__ = (UniqueConstraint("account_id", "ledger_code"),)

    ledger_account_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    ledger_code: Mapped[str] = mapped_column(String(24), nullable=False)
    debit_total_paise: Mapped[int] = mapped_column(BigPaise, default=0, nullable=False)
    credit_total_paise: Mapped[int] = mapped_column(BigPaise, default=0, nullable=False)
    entry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


# ---------------------------------------------------------------------------
# Bills
# ---------------------------------------------------------------------------
class BillingCycle(Base, TimestampMixin):
    cycle_reference: Mapped[int | None] = mapped_column(BigInteger, unique=True,
                                                        index=True)
    """A statement period. Transactions are assigned to a cycle when they post;
    a statement bills exactly one cycle."""

    __tablename__ = "billing_cycle"
    __table_args__ = (UniqueConstraint("account_id", "period_start", "period_end"),)

    billing_cycle_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    program_id: Mapped[str] = mapped_column(String(40), nullable=False)
    cycle_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    cycle_status: Mapped[str] = mapped_column(String(10), default="OPEN")
    bill_id: Mapped[str | None] = mapped_column(String(40))


class Bill(Base, TimestampMixin):
    bill_reference: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    __tablename__ = "bill"

    bill_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    program_id: Mapped[str] = mapped_column(String(40), nullable=False)
    bill_type: Mapped[str] = mapped_column(String(32), nullable=False)
    bill_number: Mapped[int] = mapped_column(Integer, default=1)
    billing_cycle_id: Mapped[str | None] = mapped_column(String(40), index=True)
    statement_pdf_path: Mapped[str | None] = mapped_column(String(240))
    cycle_due_paise: Mapped[int] = mapped_column(BigPaise, default=0)

    billing_period_start: Mapped[date] = mapped_column(Date, nullable=False)
    billing_period_end: Mapped[date] = mapped_column(Date, nullable=False)
    statement_date: Mapped[date] = mapped_column(Date, nullable=False)
    payment_due_date: Mapped[date] = mapped_column(Date, nullable=False)

    previous_balance_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    purchases_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    principal_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    emi_principal_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    fees_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    interest_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    taxes_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    payments_credits_paise: Mapped[int] = mapped_column(BigPaise, default=0)

    total_amount_due_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    minimum_amount_due_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    amount_paid_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    past_due_paise: Mapped[int] = mapped_column(BigPaise, default=0)

    bill_status: Mapped[str] = mapped_column(String(32), default="GENERATED")
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)


class BillLine(Base, TimestampMixin):
    __tablename__ = "bill_line"

    bill_line_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    bill_id: Mapped[str] = mapped_column(ForeignKey("bill.bill_id"), nullable=False,
                                         index=True)
    entry_id: Mapped[str | None] = mapped_column(String(40))
    bill_component: Mapped[str] = mapped_column(String(24), nullable=False)
    description: Mapped[str] = mapped_column(String(240), nullable=False)
    amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)


# ---------------------------------------------------------------------------
# Fees and waivers
# ---------------------------------------------------------------------------
class FeeCharge(Base, TimestampMixin):
    charge_number: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    """One posted fee. The definition came from the program's fee policy."""

    __tablename__ = "fee_charge"

    fee_charge_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    policy_id: Mapped[str] = mapped_column(String(40), nullable=False)
    policy_code: Mapped[str] = mapped_column(String(48), nullable=False)
    fee_type: Mapped[str] = mapped_column(String(36), nullable=False)
    fee_class: Mapped[str] = mapped_column(String(8), nullable=False)
    base_amount_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    fee_amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    gst_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    cgst_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    sgst_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    igst_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    total_amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    voucher_id: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(16), default="POSTED")
    waived_amount_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    reference: Mapped[str | None] = mapped_column(String(120))
    billed_cycle: Mapped[date | None] = mapped_column(Date)


class Waiver(Base, TimestampMixin):
    """A logged waiver. Permitted only if the program carries a waiver policy for
    this type and that policy allows it."""

    __tablename__ = "waiver"

    waiver_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    waiver_type: Mapped[str] = mapped_column(String(16), nullable=False)
    target_type: Mapped[str] = mapped_column(String(20), nullable=False)
    target_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    policy_id: Mapped[str] = mapped_column(String(40), nullable=False)
    policy_code: Mapped[str] = mapped_column(String(48), nullable=False)
    waived_amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    gst_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    waiver_reason: Mapped[str] = mapped_column(String(200), nullable=False)
    approved_by: Mapped[str] = mapped_column(String(80), nullable=False)
    approval_ref: Mapped[str | None] = mapped_column(String(80))
    voucher_id: Mapped[str | None] = mapped_column(String(40))


# ---------------------------------------------------------------------------
# Loans
# ---------------------------------------------------------------------------
class Loan(Base, TimestampMixin):
    loan_number: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    __tablename__ = "loan"

    loan_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    program_id: Mapped[str] = mapped_column(String(40), nullable=False)
    loan_policy_id: Mapped[str] = mapped_column(String(40), nullable=False)
    loan_type: Mapped[str] = mapped_column(String(28), nullable=False)
    loan_origin: Mapped[str] = mapped_column(String(20), default="CARD_CONVERSION")
    day_count: Mapped[str] = mapped_column(String(16), default="ACTUAL_365")
    loan_status: Mapped[str] = mapped_column(String(16), default="OPEN")
    closure_type: Mapped[str | None] = mapped_column(String(20))

    principal_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    tenure_months: Mapped[int] = mapped_column(Integer, nullable=False)
    roi_bp: Mapped[int] = mapped_column(Integer, nullable=False)
    emi_amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    total_interest_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    total_payable_paise: Mapped[int] = mapped_column(BigPaise, default=0)

    outstanding_principal_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    first_emi_date: Mapped[date] = mapped_column(Date, nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    source_entry_ids: Mapped[list[str] | None] = mapped_column(JSON)


class LoanInstallment(Base, TimestampMixin):
    emi_number: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    __tablename__ = "loan_installment_schedule"
    __table_args__ = (UniqueConstraint("loan_id", "installment_no"),)

    installment_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    loan_id: Mapped[str] = mapped_column(ForeignKey("loan.loan_id"), nullable=False,
                                         index=True)
    installment_no: Mapped[int] = mapped_column(Integer, nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    principal_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    interest_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    gst_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    total_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    installment_status: Mapped[str] = mapped_column(String(12), default="SCHEDULED")
    paid_amount_paise: Mapped[int] = mapped_column(BigPaise, default=0)


class LoanForeclosure(Base, TimestampMixin):
    __tablename__ = "loan_foreclosure"

    loan_foreclosure_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    loan_id: Mapped[str] = mapped_column(ForeignKey("loan.loan_id"), nullable=False,
                                         index=True)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False)
    policy_id: Mapped[str] = mapped_column(String(40), nullable=False)
    principal_outstanding_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    interest_outstanding_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    foreclosure_fee_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    gst_on_fee_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    total_payable_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    valid_till: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="QUOTED")
    executed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    voucher_id: Mapped[str | None] = mapped_column(String(40))


class Quote(Base, TimestampMixin):
    __tablename__ = "quote"

    quote_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    quote_type: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="ACTIVE")
    consumed_by_operation_id: Mapped[str | None] = mapped_column(String(40))


class RepaymentApportionment(Base, TimestampMixin):
    """Exactly what one repayment paid off.

    One row per (bill, component) the money was applied to, naming the receivable
    ledger that was credited. The rows of a repayment sum to the amount allocated.
    """

    __tablename__ = "repayment_apportionment"
    __table_args__ = (Index("ix_apportion_account_time", "account_id", "applied_at"),)

    apportionment_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    repayment_voucher_id: Mapped[str] = mapped_column(String(40), nullable=False,
                                                      index=True)
    allocation_voucher_id: Mapped[str | None] = mapped_column(String(40))
    bill_id: Mapped[str | None] = mapped_column(String(40), index=True)
    billing_cycle_id: Mapped[str | None] = mapped_column(String(40))
    component: Mapped[str] = mapped_column(String(20), nullable=False)
    ledger_code: Mapped[str] = mapped_column(String(24), nullable=False)
    amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, default=0)
    strategy: Mapped[str] = mapped_column(String(24), default="PRIORITY_FIFO")
    applied_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


class Dispute(Base, TimestampMixin):
    dispute_number: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    """A chargeback. Its financial footprint on the limit is the hold:

    * an unpaid transaction holds against **Dispute Hold**;
    * an already-paid transaction holds against **Surplus Hold**, because the
      money has left Used and now sits as disputable surplus.

    A provisional credit releases the corresponding hold. Resolution decides
    whether the amount returns to Open To Buy, becomes Surplus, or goes back to
    Used.
    """

    __tablename__ = "dispute"

    dispute_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    entry_id: Mapped[str | None] = mapped_column(String(40), index=True)
    bill_id: Mapped[str | None] = mapped_column(String(40))
    amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    transaction_paid: Mapped[bool] = mapped_column(Boolean, default=False)

    #: How the chargeback amount splits between what was still owed and what the
    #: customer had already paid. The unpaid part holds against Dispute Hold, the
    #: paid part against Surplus Hold.
    unpaid_portion_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    paid_portion_paise: Mapped[int] = mapped_column(BigPaise, default=0)

    #: CHARGEBACK -> REPRESENTMENT -> PRE_ARBITRATION -> ARBITRATION
    stage: Mapped[str] = mapped_column(String(20), default="CHARGEBACK")
    dispute_status: Mapped[str] = mapped_column(String(20), default="OPEN")
    resolved_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    adjustment_voucher_id: Mapped[str | None] = mapped_column(String(40))
    provisional_credit_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    hold_kind: Mapped[str] = mapped_column(String(10), default="DISPUTE")
    reason: Mapped[str | None] = mapped_column(String(200))
    resolution_reason: Mapped[str | None] = mapped_column(String(200))
    opened_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class DisputeForm(Base, TimestampMixin):
    """The customer's dispute declaration, collected on an outbound call or by staff."""

    __tablename__ = "dispute_form"

    dispute_form_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    dispute_id: Mapped[str] = mapped_column(ForeignKey("dispute.dispute_id"),
                                            nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    reason_code: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), nullable=False)
    card_in_possession: Mapped[bool | None] = mapped_column(Boolean)
    merchant_contacted: Mapped[bool | None] = mapped_column(Boolean)
    merchant_contact_date: Mapped[date | None] = mapped_column(Date)
    expected_amount_paise: Mapped[int | None] = mapped_column(BigPaise)
    submitted_via: Mapped[str] = mapped_column(String(16), default="VOICE")
    submitted_by: Mapped[str] = mapped_column(String(64), nullable=False)
    voice_session_id: Mapped[str | None] = mapped_column(String(40))
    task_id: Mapped[str | None] = mapped_column(String(40))
    submitted_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


# ---------------------------------------------------------------------------
# Delinquency
# ---------------------------------------------------------------------------
class Delinquency(Base, TimestampMixin):
    __tablename__ = "current_account_delinquency"

    delinquency_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            unique=True, nullable=False)
    dpd: Mapped[int] = mapped_column(Integer, default=0)
    bucket: Mapped[str] = mapped_column(String(20), default="CURRENT")

    # Overdue split by what the money actually is. The five components sum to the
    # overdue amount; every rupee of it is classified.
    overdue_amount_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    overdue_principal_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    overdue_cash_principal_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    overdue_emi_principal_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    overdue_emi_interest_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    overdue_fee_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    overdue_charge_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    overdue_gst_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    oldest_due_date: Mapped[date | None] = mapped_column(Date)
    last_payment_date: Mapped[date | None] = mapped_column(Date)
    last_payment_amount_paise: Mapped[int | None] = mapped_column(BigPaise)
    delinquency_status: Mapped[str] = mapped_column(String(16), default="CURRENT")
    as_of: Mapped[date] = mapped_column(Date, default=date.today)


class BucketBalance(Base, TimestampMixin):
    """Outstanding in one DPD bucket, split by component.

    A bill is aged individually, so an account can hold balances in more than one
    bucket at once. One row per (account, bucket), refreshed on every ageing run.
    """

    __tablename__ = "bucket_balance"
    __table_args__ = (UniqueConstraint("account_id", "bucket"),)

    bucket_balance_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    bucket: Mapped[str] = mapped_column(String(20), nullable=False)
    principal_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    cash_principal_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    emi_principal_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    emi_interest_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    fee_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    charge_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    gst_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    total_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    bill_count: Mapped[int] = mapped_column(Integer, default=0)
    oldest_due_date: Mapped[date | None] = mapped_column(Date)
    max_dpd: Mapped[int] = mapped_column(Integer, default=0)
    as_of: Mapped[date] = mapped_column(Date, default=date.today)


class BucketBalanceAudit(Base, TimestampMixin):
    __tablename__ = "bucket_balance_audit"

    bucket_balance_audit_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    old_bucket: Mapped[str] = mapped_column(String(20), nullable=False)
    new_bucket: Mapped[str] = mapped_column(String(20), nullable=False)
    dpd: Mapped[int] = mapped_column(Integer, nullable=False)
    amount_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    event: Mapped[str] = mapped_column(String(48), nullable=False)


# ---------------------------------------------------------------------------
# Block codes
# ---------------------------------------------------------------------------
class BlockCode(Base, TimestampMixin):
    __tablename__ = "block_code"
    __table_args__ = (UniqueConstraint("program_id", "block_code_alias_name"),)

    block_code_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    program_id: Mapped[str] = mapped_column(ForeignKey("program.program_id"),
                                            nullable=False)
    block_code_alias_name: Mapped[str] = mapped_column(String(64), nullable=False)
    block_code_description: Mapped[str] = mapped_column(String(240), nullable=False)
    block_code_category: Mapped[str] = mapped_column(String(20), nullable=False)
    block_code_level: Mapped[str] = mapped_column(String(10), nullable=False)
    block_code_type: Mapped[str] = mapped_column(String(12), nullable=False)
    block_code_priority: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    block_code_function_matrix: Mapped[dict[str, bool]] = mapped_column(JSON,
                                                                        nullable=False)
    block_code_status: Mapped[str] = mapped_column(String(10), default="ACTIVE")


class AppliedBlockCode(Base, TimestampMixin):
    __tablename__ = "applied_block_code"
    __table_args__ = (Index("ix_applied_block_account_status", "account_id", "status"),)

    applied_block_code_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    block_code_id: Mapped[str] = mapped_column(ForeignKey("block_code.block_code_id"),
                                               nullable=False)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False)
    card_id: Mapped[str | None] = mapped_column(String(40))
    block_code_level: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(String(10), default="ACTIVE")
    entry_event: Mapped[str] = mapped_column(String(48), nullable=False)
    entry_timestamp: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    exit_event: Mapped[str | None] = mapped_column(String(48))
    exit_timestamp: Mapped[datetime | None] = mapped_column(UTCDateTime())
    applier_user_id: Mapped[str] = mapped_column(String(80), nullable=False)
    remover_user_id: Mapped[str | None] = mapped_column(String(80))
    reason: Mapped[str | None] = mapped_column(String(200))
    removal_reason: Mapped[str | None] = mapped_column(String(200))


class BlockCodeAudit(Base, TimestampMixin):
    __tablename__ = "block_code_audit"

    block_code_audit_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    applied_block_code_id: Mapped[str] = mapped_column(String(40), nullable=False,
                                                       index=True)
    block_code_id: Mapped[str] = mapped_column(String(40), nullable=False)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    card_id: Mapped[str | None] = mapped_column(String(40))
    action: Mapped[str] = mapped_column(String(12), nullable=False)
    event: Mapped[str] = mapped_column(String(48), nullable=False)
    actor: Mapped[str] = mapped_column(String(80), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(200))
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)


# ---------------------------------------------------------------------------
# End of day / start of day batch
# ---------------------------------------------------------------------------
class JobDefinition(Base, TimestampMixin):
    """The catalogue of jobs. Phase decides when in the day it runs."""

    __tablename__ = "job_definition"

    job_code: Mapped[str] = mapped_column(String(48), primary_key=True)
    job_name: Mapped[str] = mapped_column(String(120), nullable=False)
    job_phase: Mapped[str] = mapped_column(String(4), nullable=False)  # EOD / SOD
    description: Mapped[str | None] = mapped_column(String(240))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class JobSequence(Base, TimestampMixin):
    """The ordered job list for a (day type, phase).

    Sequence is unique within the list, so two jobs can never claim the same
    position.
    """

    __tablename__ = "job_sequence"
    __table_args__ = (
        UniqueConstraint("day_type", "sequence_no"),
        UniqueConstraint("day_type", "job_code"),
    )

    sequence_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    day_type: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    job_phase: Mapped[str] = mapped_column(String(4), nullable=False)
    job_code: Mapped[str] = mapped_column(ForeignKey("job_definition.job_code"),
                                          nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)


class DayRun(Base, TimestampMixin):
    """One business date's batch.

    EOD jobs run at the end of the business date; SOD jobs run the next morning
    and are refused until every EOD job has finished.
    """

    __tablename__ = "day_run"
    __table_args__ = (UniqueConstraint("business_date", "simulation_id"),)

    day_run_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    business_date: Mapped[date] = mapped_column(Date, nullable=False)
    simulation_id: Mapped[str] = mapped_column(String(40), default="", nullable=False, index=True)
    day_type: Mapped[str] = mapped_column(String(24), nullable=False)
    day_type_reason: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    day_run_status: Mapped[str] = mapped_column(String(20), default="EOD_PENDING")
    eod_started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    eod_completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    sod_started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    sod_completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    triggered_by: Mapped[str | None] = mapped_column(String(80))


class JobRun(Base, TimestampMixin):
    __tablename__ = "job_run"

    job_run_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    day_run_id: Mapped[str] = mapped_column(ForeignKey("day_run.day_run_id"),
                                            nullable=False, index=True)
    job_code: Mapped[str] = mapped_column(String(48), nullable=False)
    job_phase: Mapped[str] = mapped_column(String(4), nullable=False)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    job_run_status: Mapped[str] = mapped_column(String(12), default="PENDING")
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(String(240))


class BalanceSnapshot(Base, TimestampMixin):
    """End-of-day balance per account, with every sub-ledger balance frozen."""

    __tablename__ = "balance_snapshot"
    __table_args__ = (UniqueConstraint("account_id", "business_date"),)

    snapshot_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    business_date: Mapped[date] = mapped_column(Date, nullable=False)
    total_outstanding_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    billed_outstanding_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    unbilled_outstanding_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    surplus_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    authorised_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    books: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class FinancialCharge(Base, TimestampMixin):
    """One day's accrued finance charge, before it is billed."""

    __tablename__ = "financial_charge"
    __table_args__ = (UniqueConstraint("account_id", "accrual_date"),)

    financial_charge_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    accrual_date: Mapped[date] = mapped_column(Date, nullable=False)
    basis_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    rate_bp: Mapped[int] = mapped_column(Integer, nullable=False)
    amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    charge_state: Mapped[str] = mapped_column(String(12), default="ACCRUED")
    liquidated_on: Mapped[date | None] = mapped_column(Date)
    voucher_id: Mapped[str | None] = mapped_column(String(40))
    fee_charge_id: Mapped[str | None] = mapped_column(String(40))


class FinancialChargeEntry(Base, TimestampMixin):
    """Per-entry daily financial charge accrual snapshot with EOD unpaid due amount."""

    __tablename__ = "financial_charge_entry"
    __table_args__ = (UniqueConstraint("account_id", "entry_id", "accrual_date"),)

    entry_accrual_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    financial_charge_id: Mapped[str] = mapped_column(
        ForeignKey("financial_charge.financial_charge_id"),
        nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    entry_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    transaction_number: Mapped[int | None] = mapped_column(BigInteger)
    accrual_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    ledger_code: Mapped[str] = mapped_column(String(24), nullable=False)
    narrative: Mapped[str | None] = mapped_column(String(240))
    merchant_name: Mapped[str | None] = mapped_column(String(120))
    value_date: Mapped[date | None] = mapped_column(Date)
    original_amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    due_amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    rate_bp: Mapped[int] = mapped_column(Integer, nullable=False)
    tier: Mapped[str] = mapped_column(String(16), default="MAD_PAID")
    accrued_amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    charge_state: Mapped[str] = mapped_column(String(12), default="ACCRUED")


class AccountActivityLog(Base, TimestampMixin):
    """Chronological log of every API call or process executed on an account,
    tagged with its simulated business date and wall-clock timestamp."""

    __tablename__ = "account_activity_log"

    activity_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    simulation_id: Mapped[str | None] = mapped_column(String(40), index=True)
    simulation_date: Mapped[date | None] = mapped_column(Date, index=True)
    activity_kind: Mapped[str] = mapped_column(String(16), nullable=False)  # API | PROCESS
    action_name: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="COMPLETED", nullable=False)
    actor: Mapped[str | None] = mapped_column(String(80))
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    executed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)


class LatePaymentCharge(Base, TimestampMixin):
    """A late payment charge accrued on a missed due date, then liquidated."""

    __tablename__ = "late_payment_charge"
    __table_args__ = (UniqueConstraint("bill_id", "accrual_date"),)

    late_payment_charge_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    bill_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    accrual_date: Mapped[date] = mapped_column(Date, nullable=False)
    basis_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    amount_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    gst_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    charge_state: Mapped[str] = mapped_column(String(12), default="ACCRUED")
    liquidated_on: Mapped[date | None] = mapped_column(Date)
    voucher_id: Mapped[str | None] = mapped_column(String(40))
    fee_charge_id: Mapped[str | None] = mapped_column(String(40))


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------
class Operation(Base, TimestampMixin):
    __tablename__ = "operation"

    operation_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    operation_type: Mapped[str] = mapped_column(String(48), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(120), unique=True)
    request_hash: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="COMPLETED")
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    actor: Mapped[str | None] = mapped_column(String(80))
    account_id: Mapped[str | None] = mapped_column(String(40), index=True)
    #: The request body as received - the "what" of the audit trail.
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class VoiceAgent(Base, TimestampMixin):
    """A Unhold voice agent: the persona the customer speaks to."""

    __tablename__ = "voice_agent"

    voice_agent_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    agent_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    agent_name: Mapped[str] = mapped_column(String(80), nullable=False)
    persona: Mapped[str] = mapped_column(String(200), nullable=False)
    model: Mapped[str] = mapped_column(String(48), default="deepseek-voice")
    languages: Mapped[list | None] = mapped_column(JSON)
    handled_intents: Mapped[list | None] = mapped_column(JSON)
    agent_status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    #: coordinator | specialist | standalone. Behaviour (model, tools, owned codes,
    #: prompts) is not stored here: it lives in the ACTIVE ``agent_version.config``.
    kind: Mapped[str] = mapped_column(String(16), default="standalone", nullable=False)
    direction: Mapped[str] = mapped_column(String(10), default="inbound", nullable=False)


class VoiceSession(Base, TimestampMixin):
    """One call. The session is the unit the dashboard lists."""

    __tablename__ = "voice_session"

    voice_session_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("voice_agent.voice_agent_id"),
                                          nullable=False, index=True)
    customer_id: Mapped[str | None] = mapped_column(String(40), index=True)
    account_id: Mapped[str | None] = mapped_column(String(40), index=True)
    channel: Mapped[str] = mapped_column(String(16), default="VOICE")
    direction: Mapped[str] = mapped_column(String(16), default="INBOUND")
    campaign_code: Mapped[str | None] = mapped_column(String(48))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    duration_seconds: Mapped[int] = mapped_column(Integer, default=0)
    session_status: Mapped[str] = mapped_column(String(16), default="COMPLETED")
    intent: Mapped[str | None] = mapped_column(String(48))
    outcome: Mapped[str | None] = mapped_column(String(32))
    sentiment: Mapped[str | None] = mapped_column(String(16))
    summary: Mapped[str | None] = mapped_column(String(400))
    escalated: Mapped[bool] = mapped_column(Boolean, default=False)
    #: Lowest turn confidence seen in the call (0-100); None before any turn.
    confidence_pct: Mapped[int | None] = mapped_column(Integer)
    low_confidence_turns: Mapped[int] = mapped_column(Integer, default=0)
    #: Set when the caller showed a bereavement or vulnerability signal.
    care_flag: Mapped[str | None] = mapped_column(String(24))
    language: Mapped[str | None] = mapped_column(String(16))
    #: Agent-assessed overall mood of the call (POSITIVE, CALM, NEUTRAL, FRUSTRATED, DISTRESSED).
    overall_mood: Mapped[str | None] = mapped_column(String(24))
    #: Agent-assessed customer satisfaction score (1-5) and short rationale.
    agent_csat_score: Mapped[int | None] = mapped_column(Integer)
    agent_csat_rationale: Mapped[str | None] = mapped_column(String(400))
    #: Human QA evaluator rating (1-5), verdict (PASS | NEEDS_COACHING | FAIL), and coaching notes.
    human_eval_rating: Mapped[int | None] = mapped_column(Integer)
    human_eval_verdict: Mapped[str | None] = mapped_column(String(24))
    human_eval_notes: Mapped[str | None] = mapped_column(String(1000))
    human_evaluated_by: Mapped[str | None] = mapped_column(String(64))
    human_evaluated_at: Mapped[datetime | None] = mapped_column(UTCDateTime())

    # -- conversation state (voice harness) ---------------------------------
    state: Mapped[str | None] = mapped_column(String(24))
    active_agent: Mapped[str | None] = mapped_column(String(40))
    language: Mapped[str | None] = mapped_column(String(12))
    # -- caller verification: scoped to this session and this account -------
    verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    verified_account_id: Mapped[str | None] = mapped_column(String(40))
    verification_method: Mapped[str | None] = mapped_column(String(24))
    verification_attempts: Mapped[int] = mapped_column(Integer, default=0)
    verification_locked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    # -- working memory; every item carries source, observed_at, authoritative -
    pending_intents: Mapped[list | None] = mapped_column(JSON)
    parked_tasks: Mapped[list | None] = mapped_column(JSON)
    entities: Mapped[dict | None] = mapped_column(JSON)
    #: Rolling summary of turns older than the context window.
    context_summary: Mapped[str | None] = mapped_column(Text)
    #: The open task: {code, agent, status, summary, started_seq, turns, confirmation_id,
    #: uncertain: {intent_id, tool_call_id, idempotency_key, operation_id, ...}}.
    active_task: Mapped[dict | None] = mapped_column(JSON)
    # -- concurrency: the database, not process memory, serialises turns ---------
    #: Bumped on every committed turn; the final state write must match it.
    version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    turn_lease_owner: Mapped[str | None] = mapped_column(String(40))
    turn_lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime())
    # -- totals --------------------------------------------------------------
    turn_count: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd_micros: Mapped[int] = mapped_column(BigInteger, default=0)


class OutboundCampaignTask(Base, TimestampMixin):
    """Queued outbound call task generated by Pre-Due or Collections/OTS campaigns."""

    __tablename__ = "outbound_campaign_task"

    task_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    program_id: Mapped[str] = mapped_column(ForeignKey("program.program_id"), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"), nullable=False, index=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customer.customer_id"), nullable=False, index=True)
    campaign_type: Mapped[str] = mapped_column(String(32), nullable=False)  # PRE_DUE_REMINDER | COLLECTIONS_OTS
    policy_code: Mapped[str] = mapped_column(String(64), nullable=False)
    trigger_reason: Mapped[str] = mapped_column(String(240), nullable=False)
    delinquency_bucket: Mapped[str | None] = mapped_column(String(24))
    dpd: Mapped[int] = mapped_column(Integer, default=0)
    due_date: Mapped[date | None] = mapped_column(Date)
    amount_due_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    ots_eligible: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(24), default="QUEUED")  # QUEUED | IN_PROGRESS | COMPLETED | PTP_CAPTURED | OTS_LOGGED | NO_ANSWER
    voice_session_id: Mapped[str | None] = mapped_column(String(40))
    ptp_date: Mapped[date | None] = mapped_column(Date)
    ptp_amount_paise: Mapped[int | None] = mapped_column(BigPaise)
    service_request_id: Mapped[str | None] = mapped_column(String(40))
    outcome_summary: Mapped[str | None] = mapped_column(String(400))
    scheduled_for: Mapped[date] = mapped_column(Date, default=date.today)
    #: What the call is about when it is not an account-level campaign:
    #: DISPUTE (dispute form) or SURPLUS (beneficiary capture).
    reference_type: Mapped[str | None] = mapped_column(String(24))
    reference_id: Mapped[str | None] = mapped_column(String(40), index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)


class VoiceAction(Base, TimestampMixin):
    """What the agent actually did in a session: its footprint."""

    __tablename__ = "voice_action"

    voice_action_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("voice_session.voice_session_id"),
                                            nullable=False, index=True)
    action_type: Mapped[str] = mapped_column(String(32), nullable=False)
    reference_type: Mapped[str | None] = mapped_column(String(32))
    reference_id: Mapped[str | None] = mapped_column(String(40))
    description: Mapped[str | None] = mapped_column(String(240))
    amount_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    acted_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    #: The CMS operation this action produced, when it mutated anything.
    operation_id: Mapped[str | None] = mapped_column(String(40), index=True)
    #: The technical trace behind this business record. SET NULL: purging traces
    #: must never remove the footprint the dashboard shows.
    tool_call_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_tool_call.tool_call_id", ondelete="SET NULL"), index=True)
    #: How sure the agent was of the turn that produced this action.
    confidence_pct: Mapped[int | None] = mapped_column(Integer)
    #: Which specialist agent executed this delegated action (e.g. adk.query_specialist).
    specialist_agent_code: Mapped[str | None] = mapped_column(String(48))


class RecentAccountView(Base, TimestampMixin):
    """The last accounts this operator opened, so the console can offer them back.

    One row per (actor, account): reopening updates the timestamp rather than
    piling up duplicates. The list is trimmed to the most recent twenty per actor.
    """

    __tablename__ = "recent_account_view"
    __table_args__ = (UniqueConstraint("actor", "account_id"),)

    view_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    actor: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    viewed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow,
                                                index=True)


class ChannelLimit(Base, TimestampMixin):
    """Per-channel access and caps.

    A channel can be switched off entirely, or capped per transaction and per day.
    Changes are made through a service request, never by direct edit, so every
    change has a maker, a checker and an audit trail.
    """

    __tablename__ = "channel_limit"
    __table_args__ = (UniqueConstraint("account_id", "channel"),)

    channel_limit_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    per_transaction_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    daily_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    daily_used_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    usage_date: Mapped[date | None] = mapped_column(Date)


# ---------------------------------------------------------------------------
# Teams, users and the request catalogue
# ---------------------------------------------------------------------------
class Team(Base, TimestampMixin):
    """A user-defined group. Work is assigned to a team, not to a person, so any
    member can pick it up, approve it or reject it."""

    __tablename__ = "team"
    __table_args__ = (UniqueConstraint("client_id", "team_code"),)

    team_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("client.client_id"),
                                           nullable=False, index=True)
    team_code: Mapped[str] = mapped_column(String(32), nullable=False)
    team_name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(String(240))
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")


class User(Base, TimestampMixin):
    __tablename__ = "app_user"
    __table_args__ = (UniqueConstraint("client_id", "user_code"),)

    user_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("client.client_id"),
                                           nullable=False, index=True)
    user_code: Mapped[str] = mapped_column(String(32), nullable=False)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str | None] = mapped_column(String(160))
    role: Mapped[str] = mapped_column(String(32), default="AGENT")
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")


class TeamMember(Base, TimestampMixin):
    __tablename__ = "team_member"
    __table_args__ = (UniqueConstraint("team_id", "user_id"),)

    membership_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    team_id: Mapped[str] = mapped_column(ForeignKey("team.team_id"), nullable=False,
                                         index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("app_user.user_id"),
                                         nullable=False, index=True)
    role_in_team: Mapped[str] = mapped_column(String(32), default="MEMBER")


class RequestCatalogue(Base, TimestampMixin):
    """Every query, request and complaint the system can register.

    The catalogue carries the workflow type (STP / NSTP / CONDITIONAL), the team
    that owns the work and the SLA, so a new type is a row, not a code change.
    """

    __tablename__ = "request_catalogue"
    __table_args__ = (UniqueConstraint("client_id", "catalogue_code"),)

    catalogue_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("client.client_id"),
                                           nullable=False, index=True)
    catalogue_code: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    catalogue_category: Mapped[str] = mapped_column(String(12), nullable=False)
    catalogue_name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(String(240))
    workflow_type: Mapped[str] = mapped_column(String(12), default="STP")
    default_team_id: Mapped[str | None] = mapped_column(String(40))
    required_parameters: Mapped[list[str] | None] = mapped_column(JSON)
    sla_hours: Mapped[int] = mapped_column(Integer, default=48)
    status: Mapped[str] = mapped_column(String(12), default="ACTIVE")


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------
class Simulation(Base, TimestampMixin):
    """A sandbox book: accounts, transactions and loans driven forward day by day
    through the real EOD/SOD batch."""

    __tablename__ = "simulation"

    simulation_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("client.client_id"),
                                           nullable=False, index=True)
    simulation_name: Mapped[str] = mapped_column(String(120), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    current_date: Mapped[date] = mapped_column(Date, nullable=False)
    simulation_status: Mapped[str] = mapped_column(String(16), default="ACTIVE")
    created_by: Mapped[str | None] = mapped_column(String(80))


class SimulationAccount(Base, TimestampMixin):
    __tablename__ = "simulation_account"
    __table_args__ = (UniqueConstraint("simulation_id", "account_id"),)

    link_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    simulation_id: Mapped[str] = mapped_column(ForeignKey("simulation.simulation_id"),
                                               nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    program_id: Mapped[str] = mapped_column(String(40), nullable=False)


# ---------------------------------------------------------------------------
# CRM seam
# ---------------------------------------------------------------------------
class ServiceRequest(Base, TimestampMixin):
    request_number: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    __tablename__ = "service_request"

    service_request_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str | None] = mapped_column(String(40), index=True)
    customer_id: Mapped[str] = mapped_column(String(40), index=True, nullable=False)
    service_request_category: Mapped[str] = mapped_column(String(12), nullable=False)
    service_request_type: Mapped[str] = mapped_column(String(48), nullable=False)
    catalogue_code: Mapped[str | None] = mapped_column(String(48), index=True)
    workflow_type: Mapped[str] = mapped_column(String(12), default="NSTP")
    assigned_team_id: Mapped[str | None] = mapped_column(String(40), index=True)
    resolution: Mapped[str | None] = mapped_column(String(128))
    resolution_reason: Mapped[str | None] = mapped_column(Text)
    resolved_by: Mapped[str | None] = mapped_column(String(80))
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    response_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    subject: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    service_request_status: Mapped[str] = mapped_column(String(20), default="OPEN")
    priority: Mapped[str] = mapped_column(String(10), default="NORMAL")
    channel: Mapped[str] = mapped_column(String(20), default="CRM")
    assigned_to: Mapped[str | None] = mapped_column(String(80))
    created_by: Mapped[str] = mapped_column(String(80), default="crm.agent")
    sla_due_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    parameters: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    operation_id: Mapped[str | None] = mapped_column(String(40))
    #: 0 = not escalated; each escalation bumps priority one level and this count.
    escalation_level: Mapped[int] = mapped_column(Integer, default=0)
    escalated_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class ServiceRequestNote(Base):
    __tablename__ = "service_request_note"

    note_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    service_request_id: Mapped[str] = mapped_column(
        ForeignKey("service_request.service_request_id"), nullable=False, index=True)
    note: Mapped[str] = mapped_column(Text, nullable=False)
    author: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, nullable=False)


# ---------------------------------------------------------------------------
# Event Outbox (CMS -> Unhold at-least-once event stream)
# ---------------------------------------------------------------------------
class EventOutbox(Base, TimestampMixin):
    __tablename__ = "event_outbox"

    event_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    dedupe_key: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    account_id: Mapped[str | None] = mapped_column(String(40), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="PENDING", nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)


# ---------------------------------------------------------------------------
# One-Time Settlement (OTS)
# ---------------------------------------------------------------------------
class OtsCase(Base, TimestampMixin):
    __tablename__ = "ots_case"

    ots_case_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    total_outstanding_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    agreed_settlement_paise: Mapped[int] = mapped_column(BigPaise, nullable=False)
    waived_amount_paise: Mapped[int] = mapped_column(BigPaise, default=0, nullable=False)
    payment_due_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="PENDING_APPROVAL", nullable=False)
    approval_ref: Mapped[str | None] = mapped_column(String(80))
    approved_by: Mapped[str | None] = mapped_column(String(80))
    reason: Mapped[str | None] = mapped_column(String(240))
    voucher_id: Mapped[str | None] = mapped_column(String(40))


# ---------------------------------------------------------------------------
# Admin RBAC: module & feature-level user access management
# ---------------------------------------------------------------------------
class UserAccessPolicy(Base, TimestampMixin):
    __tablename__ = "user_access_policy"

    access_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_code: Mapped[str] = mapped_column(String(48), unique=True, nullable=False, index=True)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    role: Mapped[str] = mapped_column(String(32), default="AGENT", nullable=False)
    permissions: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class AccessRole(Base, TimestampMixin):
    __tablename__ = "access_role"

    role_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    role_code: Mapped[str] = mapped_column(String(48), unique=True, nullable=False, index=True)
    role_name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(String(240))
    permissions: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class AccessTeam(Base, TimestampMixin):
    __tablename__ = "access_team"

    access_team_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    team_code: Mapped[str] = mapped_column(String(48), unique=True, nullable=False, index=True)
    team_name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(String(240))
    role_id: Mapped[str | None] = mapped_column(ForeignKey("access_role.role_id"), nullable=True, index=True)


class AccessUser(Base, TimestampMixin):
    """Admin RBAC user. Mutually exclusive: either belongs to a team (inheriting
    the team's role) OR has a direct role assigned — never both."""

    __tablename__ = "access_user"

    access_user_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_code: Mapped[str] = mapped_column(String(48), unique=True, nullable=False, index=True)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str | None] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(16), default="ACTIVE", nullable=False)
    team_id: Mapped[str | None] = mapped_column(
        ForeignKey("access_team.access_team_id"), nullable=True, index=True)
    direct_role_id: Mapped[str | None] = mapped_column(
        ForeignKey("access_role.role_id"), nullable=True, index=True)


# ---------------------------------------------------------------------------
# Collections workbench
# ---------------------------------------------------------------------------
class CollectionAssignment(Base, TimestampMixin):
    """Who owns the collection effort on a delinquent account. One row per account."""

    __tablename__ = "collection_assignment"

    assignment_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            unique=True, nullable=False)
    assigned_to: Mapped[str | None] = mapped_column(String(80), index=True)
    queue: Mapped[str] = mapped_column(String(32), default="COLLECTIONS")
    assigned_by: Mapped[str] = mapped_column(String(80), nullable=False)
    next_action_date: Mapped[date | None] = mapped_column(Date)


class CollectionAction(Base, TimestampMixin):
    """One collector touch: a contact attempt, a promise to pay or a note.

    A promise to pay (PTP) is evaluated on read against repayments received after
    it was taken, so its status is never stale: KEPT once the promised amount has
    arrived, BROKEN once the date passes short of it, OPEN otherwise.
    """

    __tablename__ = "collection_action"

    action_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    action_type: Mapped[str] = mapped_column(String(20), nullable=False)  # CONTACT | PTP | NOTE | ASSIGNMENT | WRITE_OFF | OTS
    channel: Mapped[str | None] = mapped_column(String(16))   # CALL | SMS | EMAIL | WHATSAPP | FIELD_VISIT
    outcome: Mapped[str | None] = mapped_column(String(24))   # CONNECTED | NO_ANSWER | WRONG_NUMBER | REFUSED | CALLBACK | PROMISED
    ptp_date: Mapped[date | None] = mapped_column(Date)
    ptp_amount_paise: Mapped[int | None] = mapped_column(BigPaise)
    next_action_date: Mapped[date | None] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(80), nullable=False)
    reference_id: Mapped[str | None] = mapped_column(String(40))
    acted_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, index=True)


# ---------------------------------------------------------------------------
# Customer communications (statement e-mail delivery only)
# ---------------------------------------------------------------------------
class CommunicationLog(Base, TimestampMixin):
    """A statement e-mailed to the customer. Synthetic: nothing leaves the box,
    but every send, re-send and its delivery state is recorded."""

    __tablename__ = "communication_log"

    communication_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    customer_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    bill_id: Mapped[str | None] = mapped_column(String(40), index=True)
    channel: Mapped[str] = mapped_column(String(12), default="EMAIL")
    template: Mapped[str] = mapped_column(String(32), default="STATEMENT")
    recipient: Mapped[str] = mapped_column(String(160), nullable=False)
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    attachment: Mapped[str | None] = mapped_column(String(120))
    delivery_status: Mapped[str] = mapped_column(String(16), default="QUEUED")  # QUEUED | SENT | DELIVERED | OPENED | BOUNCED
    trigger: Mapped[str] = mapped_column(String(16), default="STATEMENT_RUN")  # STATEMENT_RUN | RESEND | DUPLICATE
    triggered_by: Mapped[str] = mapped_column(String(80), default="system")
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    delivered_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    failure_reason: Mapped[str | None] = mapped_column(String(200))


# ---------------------------------------------------------------------------
# Voice transcripts
# ---------------------------------------------------------------------------
class VoiceTurn(Base, TimestampMixin):
    """One utterance in a call, in order."""

    __tablename__ = "voice_turn"

    turn_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("voice_session.voice_session_id", ondelete="CASCADE"),
        nullable=False, index=True)
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    speaker: Mapped[str] = mapped_column(String(12), nullable=False)  # CUSTOMER | AGENT | SYSTEM
    #: Stored masked and capped at 2,000 characters (see cms.core.pii).
    text: Mapped[str] = mapped_column(Text, nullable=False)
    voice_action_id: Mapped[str | None] = mapped_column(String(40))
    spoken_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow)
    language: Mapped[str | None] = mapped_column(String(12))
    stt_confidence_bp: Mapped[int | None] = mapped_column(Integer)
    agent_code: Mapped[str | None] = mapped_column(String(40))
    route: Mapped[str | None] = mapped_column(String(48))
    #: Exact releases that produced this turn: what makes a response reproducible.
    coordinator_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_version.agent_version_id", ondelete="SET NULL"))
    specialist_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("agent_version.agent_version_id", ondelete="SET NULL"))
    prompt_hash: Mapped[str | None] = mapped_column(String(64))
    state_before: Mapped[str | None] = mapped_column(String(24))
    state_after: Mapped[str | None] = mapped_column(String(24))
    interrupted: Mapped[bool] = mapped_column(Boolean, default=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer)


# ---------------------------------------------------------------------------
# Rewards
# ---------------------------------------------------------------------------
class RewardEntry(Base, TimestampMixin):
    """Points ledger for one account. Points are not money: earning posts nothing.
    A redemption converts points to a statement credit, which *is* a voucher."""

    __tablename__ = "reward_entry"

    reward_entry_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    entry_type: Mapped[str] = mapped_column(String(12), nullable=False)  # EARN | REDEEM | REVERSAL
    points: Mapped[int] = mapped_column(Integer, nullable=False)          # signed
    source_type: Mapped[str | None] = mapped_column(String(24))
    source_id: Mapped[str | None] = mapped_column(String(40), index=True)
    spend_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    cash_value_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    voucher_id: Mapped[str | None] = mapped_column(String(40))
    narrative: Mapped[str | None] = mapped_column(String(200))
    actor: Mapped[str] = mapped_column(String(80), default="system")
    policy_id: Mapped[str | None] = mapped_column(String(40))



# ---------------------------------------------------------------------------
# Verification, customer care and offers
# ---------------------------------------------------------------------------
class CardPin(Base, TimestampMixin):
    """The card PIN, as a salted slow hash only. One row per card once a PIN is set.

    Kept apart from ``card`` so adding it needs no column migration, and so the
    secret never rides along when a card row is serialised.
    """
    __tablename__ = "card_pin"

    card_id: Mapped[str] = mapped_column(ForeignKey("card.card_id"), primary_key=True)
    pin_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    salt: Mapped[str] = mapped_column(String(32), nullable=False)
    set_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    set_by: Mapped[str] = mapped_column(String(80), nullable=False)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class OtpChallenge(Base, TimestampMixin):
    """A one-time code sent to the registered mobile to confirm a sensitive change.

    Only a keyed hash of the code is stored, and the challenge is bound to the
    value it confirms, so a code issued for one e-mail cannot approve another.
    """

    __tablename__ = "otp_challenge"

    challenge_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    customer_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    purpose: Mapped[str] = mapped_column(String(24), nullable=False)  # EMAIL_CHANGE
    channel: Mapped[str] = mapped_column(String(8), default="SMS")
    destination_masked: Mapped[str] = mapped_column(String(32), nullable=False)
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    target_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    status: Mapped[str] = mapped_column(String(12), default="PENDING")  # PENDING | VERIFIED | USED | LOCKED | EXPIRED
    requested_by: Mapped[str] = mapped_column(String(80), default="system")
    verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    consumed_by: Mapped[str | None] = mapped_column(String(40))  # service request id


class CustomerSignal(Base, TimestampMixin):
    """A bereavement, vulnerability or hardship signal raised on a customer.

    While one is active, agents stop selling and collecting and hand the call to
    a person; outbound sales and collection campaigns skip the customer.
    """

    __tablename__ = "customer_signal"

    signal_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    customer_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    signal_type: Mapped[str] = mapped_column(String(24), nullable=False)  # BEREAVEMENT | VULNERABILITY | SELF_HARM | HARDSHIP | THIRD_PARTY_PRESSURE
    severity: Mapped[str] = mapped_column(String(8), default="MEDIUM")    # LOW | MEDIUM | HIGH
    source: Mapped[str] = mapped_column(String(16), default="AGENT")      # AGENT | STAFF
    evidence: Mapped[str | None] = mapped_column(String(240))
    voice_session_id: Mapped[str | None] = mapped_column(String(40), index=True)
    status: Mapped[str] = mapped_column(String(12), default="ACTIVE")     # ACTIVE | RESOLVED
    raised_by: Mapped[str] = mapped_column(String(80), default="system")
    resolved_by: Mapped[str | None] = mapped_column(String(80))
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    resolution_note: Mapped[str | None] = mapped_column(String(240))


class Offer(Base, TimestampMixin):
    """A pre-approved offer generated under an OFFER policy for one account."""

    __tablename__ = "offer"

    offer_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    program_id: Mapped[str] = mapped_column(ForeignKey("program.program_id"),
                                            nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"),
                                            nullable=False, index=True)
    customer_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    offer_type: Mapped[str] = mapped_column(String(24), nullable=False)  # CREDIT_LIMIT_INCREASE | EMI_CONVERSION | PERSONAL_LOAN
    policy_code: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, default=1)
    batch_id: Mapped[str | None] = mapped_column(String(40), index=True)
    status: Mapped[str] = mapped_column(String(12), default="GENERATED", index=True)  # GENERATED | QUEUED | ACCEPTED | DECLINED | EXPIRED
    amount_paise: Mapped[int] = mapped_column(BigPaise, default=0)
    current_limit_paise: Mapped[int | None] = mapped_column(BigPaise)
    tenure_months: Mapped[int | None] = mapped_column(Integer)
    rate_pct_annual: Mapped[float | None] = mapped_column(Float)
    reference_type: Mapped[str | None] = mapped_column(String(24))  # LEDGER_ENTRY for EMI offers
    reference_id: Mapped[str | None] = mapped_column(String(40))
    terms: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    valid_until: Mapped[date] = mapped_column(Date, nullable=False)
    generated_by: Mapped[str] = mapped_column(String(80), default="system")
    task_id: Mapped[str | None] = mapped_column(String(40))
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    decided_via: Mapped[str | None] = mapped_column(String(16))  # VOICE | CONSOLE
    result_reference: Mapped[str | None] = mapped_column(String(40))
    decline_reason: Mapped[str | None] = mapped_column(String(200))


class VideoKycSession(Base, TimestampMixin):
    """RBI Master Direction V-CIP (Video-based Customer Identification Process) session."""

    __tablename__ = "video_kyc_session"

    vkyc_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    customer_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    account_id: Mapped[str | None] = mapped_column(String(40), index=True)
    customer_name: Mapped[str] = mapped_column(String(200), nullable=False)
    mobile_number: Mapped[str | None] = mapped_column(String(24))

    ovd_type: Mapped[str] = mapped_column(String(32), default="PAN")  # PAN | PASSPORT | DRIVING_LICENCE | VOTER_ID | MASKED_AADHAAR
    status: Mapped[str] = mapped_column(String(24), default="STARTED", index=True)  # STARTED | LIVENESS_PASSED | PENDING_AUDIT | APPROVED | REJECTED

    # RBI V-CIP Consent, Geo-Tagging & Network Compliance
    consent_given: Mapped[bool] = mapped_column(Boolean, default=False)
    consent_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    geo_lat: Mapped[float | None] = mapped_column(Float)
    geo_lng: Mapped[float | None] = mapped_column(Float)
    geo_accuracy_m: Mapped[float | None] = mapped_column(Float)
    geo_in_india: Mapped[bool] = mapped_column(Boolean, default=True)
    client_ip: Mapped[str | None] = mapped_column(String(64))

    # Dynamic Liveness Challenge & Vision Results
    liveness_code: Mapped[str] = mapped_column(String(12), default="0000")
    liveness_prompt: Mapped[str] = mapped_column(String(240), default="")
    liveness_passed: Mapped[bool] = mapped_column(Boolean, default=False)
    liveness_result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    # OVD Verification & Real-Time Face-to-OVD Match
    ovd_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    ovd_result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    face_match_verdict: Mapped[str | None] = mapped_column(String(24))  # MATCH | BORDERLINE | MISMATCH
    face_match_score: Mapped[int | None] = mapped_column(Integer)  # 0..100
    face_match_result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    # Captured JPEG snapshots (data URLs / base64) for RBI Concurrent Audit
    selfie_b64: Mapped[str | None] = mapped_column(Text)
    ovd_image_b64: Mapped[str | None] = mapped_column(Text)

    # RBI Mandatory Concurrent Audit (Maker-Checker)
    audit_decision: Mapped[str | None] = mapped_column(String(24))  # APPROVED | REJECTED
    audited_by: Mapped[str | None] = mapped_column(String(80))
    audit_notes: Mapped[str | None] = mapped_column(String(600))
    audited_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


# Registered at the end so the mapper classes exist before the listeners attach.
import cms.models_agent  # noqa: E402,F401  (voice agent platform tables)
import cms.models_collections  # noqa: E402,F401  (collections voice agents & campaigns)
import cms.core.numbers  # noqa: E402,F401
