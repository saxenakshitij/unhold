"""Canonical enumerations.

Values follow the Data-Warehouse entity specification where a source column
exists (account_status, card_status, transaction_indicator, block_code_*).
Where the organisation has no source column yet - bills, fees, policies, loans -
the enum is marked CMS-DEFINED and is deliberately narrow: an enum is a contract,
and every value added later is a breaking change for callers.
"""
from __future__ import annotations

from enum import StrEnum


class CustomerStatus(StrEnum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    BLOCKED = "BLOCKED"
    DORMANT = "DORMANT"


class KycStatus(StrEnum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    RE_KYC_DUE = "RE-KYC DUE"
    PENDING = "PENDING"


class AccountStatus(StrEnum):
    """DW `account_status`."""

    NEW = "NEW"
    ACTIVE = "ACTIVE"
    SOFT_BLOCK = "SOFT_BLOCK"
    HARD_BLOCK = "HARD_BLOCK"
    DORMANT = "DORMANT"
    DORMANT_CLOSED = "DORMANT_CLOSED"
    USER_PRE_CLOSED = "USER_PRE_CLOSED"
    USER_CLOSED = "USER_CLOSED"
    FRAUD_CLOSED = "FRAUD_CLOSED"
    WRITE_OFF_CLOSED = "WRITE_OFF_CLOSED"


class AccountLifecycle(StrEnum):
    """DW `account_status` (lifecycle view). Portfolio stage, separate from the
    operational status above - this is the distinction the CMS spec blurs."""

    CREATED = "CREATED"
    ACTIVE = "ACTIVE"
    DELINQUENT = "DELINQUENT"
    NPA = "NPA"
    CHARGE_OFF = "CHARGE_OFF"
    WRITE_OFF = "WRITE_OFF"
    CLOSED = "CLOSED"
    FRAUD = "FRAUD"
    INACTIVE = "INACTIVE"


class FormFactorType(StrEnum):
    """DW `account_form_factor_type`."""

    ACCOUNT = "ACCOUNT"
    CARD = "CARD"
    WALLET = "WALLET"
    UPI = "UPI"


class CardStatus(StrEnum):
    """DW `card_status`."""

    ISSUED = "ISSUED"
    ACTIVATED = "ACTIVATED"
    TEMP_BLOCKED = "TEMP_BLOCKED"
    CRM_TEMP_BLOCKED = "CRM_TEMP_BLOCKED"
    PERM_BLOCKED = "PERM_BLOCKED"
    EXPIRED = "EXPIRED"


class CardCategory(StrEnum):
    """DW `card_category`."""

    PHYSICAL_INSTANT = "PHYSICAL_INSTANT"
    PHYSICAL_PERSONALISED = "PHYSICAL_PERSONALISED"
    VIRTUAL = "VIRTUAL"
    ADD_ON_CARD = "ADD_ON_CARD"
    REPLACED = "REPLACED"


class CardNetwork(StrEnum):
    VISA = "VISA"
    MASTERCARD = "MASTERCARD"
    RUPAY = "RUPAY"
    DINERS = "DINERS"


class ProductType(StrEnum):
    """Product = the *type* of credit instrument. A program is an issuance of
    one of these (e.g. "Sapphiro Credit Card" is a CREDIT_CARD program)."""

    CREDIT_CARD = "CREDIT_CARD"
    CREDIT_LINE = "CREDIT_LINE"
    PREPAID_CARD = "PREPAID_CARD"
    # Loan production: a program on one of these is a loan book of its own, not a
    # card with a loan offering inside it.
    PERSONAL_LOAN = "PERSONAL_LOAN"
    AUTO_LOAN = "AUTO_LOAN"
    HOME_LOAN = "HOME_LOAN"
    LOAN = "LOAN"


class DayCount(StrEnum):
    """How a period's interest is calculated.

    ``THIRTY_360`` counts every month as thirty days, so a monthly period is
    exactly one twelfth of the annual rate. The ``ACTUAL_*`` methods count real
    days, which is why a February instalment costs less than a March one.
    """

    THIRTY_360 = "THIRTY_360"
    ACTUAL_365 = "ACTUAL_365"
    ACTUAL_360 = "ACTUAL_360"
    ACTUAL_ACTUAL = "ACTUAL_ACTUAL"


class ProgramType(StrEnum):
    """DW `program_type`."""

    UNSECURED = "UNSECURED"
    SECURED = "SECURED"
    CORPORATE = "CORPORATE"


class IssuanceType(StrEnum):
    """DW `program_issuance_type`."""

    STANDALONE = "STANDALONE"
    COBRANDED = "COBRANDED"


class TransactionIndicator(StrEnum):
    """DW `transaction_indicator` - what the entry *is*."""

    CARD_TRANSACTION = "CARD TRANSACTION"
    CC_DEBIT = "CC DEBIT"
    BANK_TRANSFER = "BANK TRANSFER"
    CHARGE = "CHARGE"
    SURCHARGE = "SURCHARGE"
    GST = "GST"
    TCS = "TCS"
    EMI_PRINCIPAL = "EMI PRINCIPAL"
    CREDIT_EMI_INTEREST = "CREDIT EMI INTEREST"
    LOAN_AMORTIZATION = "LOAN AMORTIZATION"
    REPAYMENT = "REPAYMENT"
    CHARGEBACK_CREDIT = "CHARGEBACK CREDIT"
    SURPLUS_TRANSFER = "SURPLUS TRANSFER"


class TransactionChannel(StrEnum):
    """DW `transaction_channel`."""

    ECOM = "ECOM"
    POS = "POS"
    CONTACTLESS = "CONTACTLESS"
    ATM = "ATM"
    NETWORK = "NETWORK"
    BBPS = "BBPS"
    PG = "PG"
    COLLECTIONS = "COLLECTIONS"
    INTERNAL = "INTERNAL"
    OFFLINE = "OFFLINE"
    REWARDS = "REWARDS"
    BACKOFFICE_USER = "BACKOFFICE_USER"
    CLIENT_ADJUSTMENT_SYSTEM = "CLIENT_ADJUSTMENT_SYSTEM"
    CLIENT_ADJUSTMENT_USER = "CLIENT_ADJUSTMENT_USER"


class EntryDirection(StrEnum):
    """Ledger sign. Debit increases what the customer owes."""

    DEBIT = "D"
    CREDIT = "C"


class TransactionState(StrEnum):
    """Lifecycle of a ledger entry.

    AUTHORISED entries carry a limit hold but are not yet owed; the CMS spec's
    batch flow (hold -> settlement -> posted) is why this exists.
    """

    AUTHORISED = "AUTHORISED"
    POSTED = "POSTED"
    REVERSED = "REVERSED"


class BillType(StrEnum):
    """CMS-DEFINED. The four statement types from the CMS product spec."""

    STANDARD_MAD_TAD = "STANDARD_MAD_TAD"
    TAD_ONLY = "TAD_ONLY"
    STATEMENT_TO_LOAN = "STATEMENT_TO_LOAN"
    TAD_WITH_LOAN_OPTION = "TAD_WITH_LOAN_OPTION"


class BillStatus(StrEnum):
    GENERATED = "GENERATED"
    PARTIALLY_PAID = "PARTIALLY_PAID"
    PAID = "PAID"
    OVERDUE = "OVERDUE"
    CLOSED = "CLOSED"


class BillComponent(StrEnum):
    """Statement line classification - needed to explain a bill without
    recomputing it."""

    PURCHASE = "PURCHASE"
    FEE = "FEE"
    INTEREST = "INTEREST"
    TAX = "TAX"
    EMI = "EMI"
    PAYMENT = "PAYMENT"
    CREDIT = "CREDIT"
    ADJUSTMENT = "ADJUSTMENT"


class FeeMethod(StrEnum):
    """CMS-DEFINED. The three application methods in the CMS spec."""

    FLAT = "FLAT"
    PERCENTAGE = "PERCENTAGE"
    SLAB = "SLAB"


class FeeCategory(StrEnum):
    """CMS-DEFINED, following the fee categories in the CMS spec."""

    ONBOARDING = "ONBOARDING"
    TRANSACTIONAL = "TRANSACTIONAL"
    PENALTY = "PENALTY"
    LOAN_RELATED = "LOAN_RELATED"
    SERVICE = "SERVICE"


class InterestState(StrEnum):
    """CMS-DEFINED. Daily interest lifecycle from the CMS spec."""

    DEFERRED = "DEFERRED"
    ACCRUED_UNBILLED = "ACCRUED_UNBILLED"
    ACCRUED_BILLED = "ACCRUED_BILLED"
    WAIVED = "WAIVED"
    LIQUIDATED = "LIQUIDATED"


class LoanType(StrEnum):
    """CMS-DEFINED, matching the four conversion types in the CMS spec."""

    SINGLE_TRANSACTION = "SINGLE_TRANSACTION"
    MULTIPLE_TRANSACTION = "MULTIPLE_TRANSACTION"
    STATEMENT_BALANCE = "STATEMENT_BALANCE"
    OVER_LIMIT = "OVER_LIMIT"


class LoanOrigin(StrEnum):
    """Where the loan came from.

    A card or line converts spend into an instalment plan; a loan program
    disburses cash. The two behave differently at the limit: a conversion
    ring-fences principal in the EMI hold, a disbursement is owed immediately.
    """

    CARD_CONVERSION = "CARD_CONVERSION"
    LOAN_PROGRAM = "LOAN_PROGRAM"


class LoanStatus(StrEnum):
    ACTIVE = "ACTIVE"
    CLOSED = "CLOSED"
    FORECLOSED = "FORECLOSED"
    CANCELLED = "CANCELLED"
    WRITTEN_OFF = "WRITTEN_OFF"


class InstallmentStatus(StrEnum):
    SCHEDULED = "SCHEDULED"
    POSTED = "POSTED"
    PAID = "PAID"
    OVERDUE = "OVERDUE"


class BlockCodeLevel(StrEnum):
    """DW `block_code_level` / `block_code_level_id`."""

    ACCOUNT = "ACCOUNT"
    CARD = "CARD"


class BlockCodeType(StrEnum):
    """DW `block_code_type`. PERMANENT is irreversible by construction."""

    TEMPORARY = "TEMPORARY"
    PERMANENT = "PERMANENT"


class BlockCodeCategory(StrEnum):
    """DW `block_code_category` (widened with the categories used by the
    description enumerations: FRAUD, CLOSURE, LIVE, PORTFOLIO)."""

    CARD = "CARD"
    DELINQUENCY = "DELINQUENCY"
    FRAUD = "FRAUD"
    CLOSURE = "CLOSURE"
    LIVE = "LIVE"
    PORTFOLIO = "PORTFOLIO"


class BlockCodeStatus(StrEnum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"


class BlockCodeAction(StrEnum):
    """The DW `block_code_function_matrix` keys.

    Each is binary allowed/denied. Authorization keys and financial-operation
    keys are kept apart because they fail differently: one declines a purchase,
    the other stops the bank charging what it is owed.
    """

    AUTH_UPI = "AUTH_UPI"
    AUTH_ECOM = "AUTH_ECOM"
    AUTH_POS = "AUTH_POS"
    AUTH_CONTACTLESS = "AUTH_CONTACTLESS"
    AUTH_CASH_WITHDRAWAL = "AUTH_CASH_WITHDRAWAL"
    AUTH_BANK_TRANSFER = "AUTH_BANK_TRANSFER"
    INTEREST_ACCRUAL = "INTEREST_ACCRUAL"
    INTEREST_POSTING = "INTEREST_POSTING"
    LATE_PAYMENT_CHARGE = "LATE_PAYMENT_CHARGE"
    CREDIT_LIMIT_INCREASE = "CREDIT_LIMIT_INCREASE"
    PROGRAMME_UPGRADE = "PROGRAMME_UPGRADE"
    CARD_REPLACEMENT = "CARD_REPLACEMENT"
    CARD_RENEWAL = "CARD_RENEWAL"
    BUREAU_REPORTING = "BUREAU_REPORTING"
    JOINING_FEE = "JOINING_FEE"
    ANNUAL_FEE = "ANNUAL_FEE"


class PolicyType(StrEnum):
    """CMS-DEFINED. Three policy families, matching the modules in scope."""

    LOAN = "LOAN"
    FEE_AND_CHARGE = "FEE_AND_CHARGE"
    BILL = "BILL"
    LIMIT = "LIMIT"
    BLOCK_CODE = "BLOCK_CODE"


class PolicyStatus(StrEnum):
    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    SUPERSEDED = "SUPERSEDED"


class DelinquencyBucket(StrEnum):
    """DW bucket names (`BUCKET_1_29` ... `BUCKET_above_209`)."""

    CURRENT = "CURRENT"
    BUCKET_1_29 = "BUCKET_1_29"
    BUCKET_30_59 = "BUCKET_30_59"
    BUCKET_60_89 = "BUCKET_60_89"
    BUCKET_90_119 = "BUCKET_90_119"
    BUCKET_120_149 = "BUCKET_120_149"
    BUCKET_150_179 = "BUCKET_150_179"
    BUCKET_180_209 = "BUCKET_180_209"
    BUCKET_ABOVE_209 = "BUCKET_ABOVE_209"


class ServiceRequestStatus(StrEnum):
    """CRM-side lifecycle (Unhold seam). Kept separate from CMS states."""

    OPEN = "OPEN"
    PENDING_CUSTOMER = "PENDING_CUSTOMER"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    IN_PROGRESS = "IN_PROGRESS"
    RESOLVED = "RESOLVED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"


class ServiceRequestCategory(StrEnum):
    QUERY = "QUERY"
    REQUEST = "REQUEST"
    COMPLAINT = "COMPLAINT"


class LedgerClass(StrEnum):
    """Accounting class of a ledger code."""

    ASSET = "ASSET"
    INCOME = "INCOME"
    LIABILITY = "LIABILITY"
    EXPENSE = "EXPENSE"


class LedgerCode(StrEnum):
    """The chart of accounts.

    Every financial event is posted as a balanced voucher across these codes.
    Normal side follows the institution's convention, not textbook double entry:
    income and liabilities are credit-first, assets debit-first.
    """

    PRINCIPAL = "PRINCIPAL"                                # ASSET, D - purchase principal receivable
    CASH_PRINCIPAL = "CASH_PRINCIPAL"                      # ASSET, D - cash-advance principal
    EMI_PRINCIPAL = "EMI_PRINCIPAL"                        # ASSET, D - unmatured loan principal
    EMI_DUE_PRINCIPAL = "EMI_DUE_PRINCIPAL"                # ASSET, D - matured EMI principal receivable
    FEE_RECEIVABLE = "FEE_RECEIVABLE"                      # ASSET, D - fee receivable
    CHARGE_RECEIVABLE = "CHARGE_RECEIVABLE"                # ASSET, D - charge receivable
    EMI_INTEREST_RECEIVABLE = "EMI_INTEREST_RECEIVABLE"    # ASSET, D - EMI interest receivable
    GST_RECEIVABLE = "GST_RECEIVABLE"                      # ASSET, D - GST receivable
    MERCHANT_PAYABLE = "MERCHANT_PAYABLE"                  # LIABILITY, C - counterparty on settled spend
    FEE = "FEE"                              # INCOME, C - fees
    CHARGE = "CHARGE"                        # INCOME, C - charges (LPC, forex, etc.)
    EMI_INTEREST = "EMI_INTEREST"            # INCOME, C - finance charge
    GST_CGST = "GST_CGST"                    # LIABILITY, C - central GST
    GST_SGST = "GST_SGST"                    # LIABILITY, C - state GST
    GST_IGST = "GST_IGST"                    # LIABILITY, C - integrated GST
    REPAYMENT = "REPAYMENT"                  # LIABILITY, C - customer credit balance
    SURPLUS = "SURPLUS"                      # LIABILITY, C - refundable surplus
    REWARDS_LIABILITY = "REWARDS_LIABILITY"  # LIABILITY, C - customer rewards points liability
    REWARDS_EXPENSE = "REWARDS_EXPENSE"      # EXPENSE, D - bank loyalty expense counterparty
    BANK_CLEARING = "BANK_CLEARING"          # ASSET, D - cash received


class LedgerEvent(StrEnum):
    """What caused a voucher. Authorisation is deliberately absent: it moves no
    money and posts nothing."""

    PURCHASE_SETTLEMENT = "PURCHASE_SETTLEMENT"
    FEE_CHARGE = "FEE_CHARGE"
    CHARGE_POSTING = "CHARGE_POSTING"
    EMI_BOOKING = "EMI_BOOKING"
    DISBURSEMENT = "DISBURSEMENT"
    REPAYMENT_RECEIPT = "REPAYMENT_RECEIPT"
    REPAYMENT_ALLOCATION = "REPAYMENT_ALLOCATION"
    SURPLUS_TRANSFER = "SURPLUS_TRANSFER"
    SURPLUS_PAYOUT = "SURPLUS_PAYOUT"
    SETTLEMENT_REFUND = "SETTLEMENT_REFUND"
    WAIVER = "WAIVER"
    FORECLOSURE = "FORECLOSURE"
    REVERSAL = "REVERSAL"
    ADJUSTMENT = "ADJUSTMENT"


class GstComponent(StrEnum):
    CGST = "CGST"
    SGST = "SGST"
    IGST = "IGST"


class GstMode(StrEnum):
    """Intra-state supply attracts CGST+SGST; inter-state attracts IGST."""

    INTRA = "INTRA"
    INTER = "INTER"


class FeeType(StrEnum):
    """The ten fee and charge types. Fixed-computation types are marked in
    ``cms/domain/fees.py`` and cannot be configured to another method."""

    FOREIGN_CURRENCY_MARKUP = "FOREIGN_CURRENCY_MARKUP"
    CONVENIENCE_FEE = "CONVENIENCE_FEE"
    LOAN_PROCESSING_FEE = "LOAN_PROCESSING_FEE"
    LOAN_FORECLOSURE_FEE = "LOAN_FORECLOSURE_FEE"
    LOAN_CANCELLATION_FEE = "LOAN_CANCELLATION_FEE"
    CARD_REPLACEMENT_FEE = "CARD_REPLACEMENT_FEE"
    LATE_PAYMENT_CHARGE = "LATE_PAYMENT_CHARGE"
    FINANCIAL_CHARGE = "FINANCIAL_CHARGE"
    JOINING_FEE = "JOINING_FEE"
    ANNUAL_MEMBERSHIP_FEE = "ANNUAL_MEMBERSHIP_FEE"


class FeeClass(StrEnum):
    """Which income ledger a fee posts to."""

    FEE = "FEE"
    CHARGE = "CHARGE"


class WaiverType(StrEnum):
    """Each waiver type resolves to its own program-level policy."""

    FEE = "FEE"
    CHARGE = "CHARGE"
    EMI_INTEREST = "EMI_INTEREST"


class PolicyCategory(StrEnum):
    """Policies are atomic and program-scoped. One program owns every policy
    that governs its behaviour - there is no global fallback."""

    FEE = "FEE"                    # one policy per fee/charge, carries the definition
    WAIVER = "WAIVER"              # per waiver type
    LOAN = "LOAN"                  # optional: whether a loan may be generated, on what terms
    FORECLOSURE = "FORECLOSURE"    # optional
    CANCELLATION = "CANCELLATION"  # optional
    BILL = "BILL"
    BILLING_CYCLE = "BILLING_CYCLE"
    REPAYMENT = "REPAYMENT"
    DELINQUENCY = "DELINQUENCY"
    LIMIT = "LIMIT"
    SERVICE_REQUEST = "SERVICE_REQUEST"  # per-SR & per-fee permissible gating + numeric approval slabs
    CAMPAIGN = "CAMPAIGN"                # outbound pre-due reminder & delinquency/OTS campaign rules
    SUPPORT = "SUPPORT"                  # plain-English agent instructions for requests, complaints, and query overrides
    REWARDS = "REWARDS"                  # optional: points earn rate and redemption value
    OFFER = "OFFER"                      # pre-approved offers: who qualifies, sizing, validity


class AuthorisationStatus(StrEnum):
    AUTHORISED = "AUTHORISED"
    SETTLED = "SETTLED"
    EXPIRED = "EXPIRED"
    REVERSED = "REVERSED"
    DECLINED = "DECLINED"


class SettlementType(StrEnum):
    """A settlement row records money movement against an authorisation, in
    either direction. A refund is still a settlement - it references the original
    and posts back to principal."""

    PURCHASE = "PURCHASE"
    REFUND = "REFUND"


class SettlementStatus(StrEnum):
    POSTED = "POSTED"
    MISMATCH = "MISMATCH"
    REVERSED = "REVERSED"


class JobPhase(StrEnum):
    """When in the day a job runs.

    End-of-day jobs execute at 23:59:59 of the business date. Start-of-day jobs
    execute the next morning, and only after every end-of-day job has finished.
    """

    END_OF_DAY = "EOD"
    START_OF_DAY = "SOD"


class DayType(StrEnum):
    """Resolved per business date from the program calendars and bill due dates."""

    NORMAL = "NORMAL"
    BILLING_CYCLE_END = "BILLING_CYCLE_END"
    PAYMENT_DUE_DATE = "PAYMENT_DUE_DATE"
    REAL_DUE_DATE = "REAL_DUE_DATE"


class JobRunStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class DayRunStatus(StrEnum):
    EOD_PENDING = "EOD_PENDING"
    EOD_RUNNING = "EOD_RUNNING"
    EOD_COMPLETED = "EOD_COMPLETED"
    SOD_RUNNING = "SOD_RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ChargeState(StrEnum):
    ACCRUED = "ACCRUED"
    LIQUIDATED = "LIQUIDATED"
    WAIVED = "WAIVED"
