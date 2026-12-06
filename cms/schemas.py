"""Request models.

Wire convention: money is **integer paise** with a `_paise` suffix. No floats, no
locale-formatted strings. The console formats for display; the API never does.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- institution ----------------------------------------------------------
class ClientCreate(Strict):
    client_code: str = Field(min_length=2, max_length=24)
    client_name: str
    state_code: str = Field(min_length=2, max_length=2)
    gst_mode: str = Field(default="INTRA", pattern=r"^(INTRA|INTER)$")


class RelationshipCreate(Strict):
    client_id: str
    full_name: str
    primary_mobile: str = Field(pattern=r"^\d{10}$")
    external_ref: str | None = None
    email: str | None = None


class ProductCreate(Strict):
    product_code: str
    product_type: str = Field(pattern=r"^(CREDIT_CARD|CREDIT_LINE|PREPAID_CARD|PERSONAL_LOAN|AUTO_LOAN|HOME_LOAN|LOAN)$")
    product_name: str
    description: str | None = None


class ProgramCreate(Strict):
    client_id: str
    product_id: str
    programme_code: str
    program_name: str
    interest_free_days: int = Field(default=20, ge=0, le=60)
    grace_days: int = Field(default=3, ge=0, le=30)
    default_bill_type: str = "STANDARD_MAD_TAD"
    gst_bp: int = Field(default=1800, ge=0, le=5000)


class CustomerOpen(Strict):
    relationship_id: str
    program_id: str
    first_name: str = Field(min_length=1, max_length=80)
    last_name: str = Field(min_length=1, max_length=80)
    mobile: str = Field(pattern=r"^\d{10}$")
    title: str | None = None
    gender: str | None = None
    dob: date | None = None
    email: str | None = None
    cif: str | None = None


# ---- policy ---------------------------------------------------------------
class PolicyCreate(Strict):
    policy_category: str
    policy_code: str
    policy_name: str
    rules: dict[str, Any]
    effective_from: date = Field(default_factory=date.today)
    effective_to: date | None = None
    description: str | None = None
    created_by: str = "ops.admin"

    @field_validator("policy_category")
    @classmethod
    def known_category(cls, value: str) -> str:
        allowed = {"FEE", "WAIVER", "LOAN", "FORECLOSURE", "CANCELLATION",
                   "BILL", "BILLING_CYCLE", "REPAYMENT", "DELINQUENCY", "LIMIT",
                   "REWARDS", "CAMPAIGN", "SERVICE_REQUEST", "SUPPORT"}
        if value not in allowed:
            raise ValueError(f"unknown policy category {value!r}")
        return value


# ---- customer data --------------------------------------------------------
class AddressCreate(Strict):
    address_type: str = Field(pattern=r"^(CURRENT|DELIVERY|PERMANENT)$")
    line1: str
    line2: str | None = None
    city: str
    state: str
    pincode: str = Field(pattern=r"^\d{6}$")


class OvdCreate(Strict):
    doc_type: str = Field(pattern=r"^(AADHAAR|PAN|PASSPORT|DRIVING_LICENSE)$")
    masked_number: str = Field(max_length=20)
    valid_till: date | None = None


class ConsentCreate(Strict):
    consent_type: str
    version: int = 1
    remarks: str | None = None


# ---- account --------------------------------------------------------------
class AccountCreate(Strict):
    customer_id: str
    program_id: str
    allocated_limit_paise: int = Field(gt=0)
    cash_limit_paise: int = Field(default=0, ge=0)
    bill_type: str | None = None


class AccountStatusUpdate(Strict):
    status: str
    lifecycle: str | None = None
    reason: str | None = None


class LimitAdjust(Strict):
    new_allocated_limit_paise: int | None = Field(default=None, gt=0)
    new_cash_limit_paise: int | None = Field(default=None, ge=0)
    reason: str


class AccountClose(Strict):
    reason: str


# ---- authorisation / settlement ------------------------------------------
class AuthorisationCreate(Strict):
    amount_paise: int = Field(gt=0)
    channel: str = "ECOM"
    card_id: str | None = None
    merchant_name: str | None = None
    merchant_category_code: str | None = None
    external_ref: str | None = None


class SettlementCreate(Strict):
    settled_amount_paise: int | None = Field(default=None, gt=0)
    batch_ref: str | None = None


class ReversalCreate(Strict):
    reason: str


class RefundCreate(Strict):
    amount_paise: int | None = Field(default=None, gt=0)
    reason: str


class SurplusPayoutCreate(Strict):
    amount_paise: int = Field(gt=0)
    reason: str


# ---- billing --------------------------------------------------------------
class StatementRun(Strict):
    as_of: date | None = None


class RepaymentCreate(Strict):
    amount_paise: int = Field(gt=0)
    channel: str = "PG"
    external_ref: str | None = None
    allocate: bool = True


# ---- fees and waivers -----------------------------------------------------
class FeeChargeCreate(Strict):
    fee_code: str
    base_amount_paise: int = Field(default=0, ge=0)
    reference: str | None = None
    narrative: str | None = None


class FeeWaiverCreate(Strict):
    waived_paise: int | None = Field(default=None, gt=0)
    reason: str
    approved_by: str
    approval_ref: str | None = None


class InterestWaiverCreate(Strict):
    waived_paise: int | None = Field(default=None, gt=0)
    reason: str
    approved_by: str
    approval_ref: str | None = None


# ---- loans ----------------------------------------------------------------
class LoanQuoteRequest(Strict):
    entry_ids: list[str] = Field(min_length=1)
    tenure_months: int = Field(ge=1, le=60)


class LoanConvertRequest(Strict):
    quote_id: str
    consent_ref: str


class ConsentExecute(Strict):
    consent_ref: str


# ---- block codes ----------------------------------------------------------
class BlockCodeApply(Strict):
    alias: str
    card_id: str | None = None
    reason: str
    event: str = "BACKOFFICE"
    allow_permanent: bool = False


class BlockCodeRemove(Strict):
    reason: str
    event: str = "BACKOFFICE"


# ---- catalogue, teams, queries -------------------------------------------
class TeamCreate(Strict):
    client_id: str
    team_code: str
    team_name: str
    description: str | None = None


class UserCreate(Strict):
    client_id: str
    user_code: str
    full_name: str
    email: str | None = None
    role: str = "AGENT"


class TeamMemberAdd(Strict):
    user_id: str
    role_in_team: str = "MEMBER"


class QueryAsk(Strict):
    query_code: str
    parameters: dict[str, Any] = Field(default_factory=dict)


class ServiceRequestCreate2(Strict):
    catalogue_code: str
    subject: str | None = None
    description: str | None = None
    priority: str = Field(default="NORMAL", pattern=r"^(LOW|NORMAL|HIGH|URGENT)$")
    parameters: dict[str, Any] = Field(default_factory=dict)


class ServiceRequestResolve(Strict):
    resolution: str = Field(pattern=r"^(APPROVED|REJECTED)$")
    user_code: str
    reason: str


# ---- form factors -----------------------------------------------------------
class UpiIssue(Strict):
    vpa: str | None = Field(default=None, max_length=120,
                           pattern=r"^[a-zA-Z0-9._-]+@[a-zA-Z0-9.-]+$")
    card_id: str | None = None
    device_ref: str | None = Field(default=None, max_length=64)


class UpiStatus(Strict):
    status: str = Field(pattern=r"^(ACTIVE|BLOCKED|REMOVED)$")


# ---- simulator -------------------------------------------------------------
class SimulationCreate(Strict):
    client_id: str
    simulation_name: str
    start_date: date | None = None


class SimulationTransaction(Strict):
    account_id: str
    amount_paise: int = Field(gt=0)
    merchant: str = "Simulated merchant"
    channel: str = "ECOM"


class SimulationLoan(Strict):
    account_id: str
    entry_id: str
    tenure_months: int = Field(default=9, ge=1, le=60)


class SimulationAdvance(Strict):
    days: int = Field(default=1, ge=1, le=400)


# ---- disputes -------------------------------------------------------------
class DisputeOpen(Strict):
    amount_paise: int = Field(gt=0)
    entry_id: str | None = None
    paid_portion_paise: int | None = Field(default=None, ge=0)
    stage: str = Field(default="CHARGEBACK",
                       pattern=r"^(CHARGEBACK|REPRESENTMENT|PRE_ARBITRATION|ARBITRATION)$")
    reason: str | None = None


class DisputeStage(Strict):
    stage: str | None = Field(
        default=None,
        pattern=r"^(CHARGEBACK|REPRESENTMENT|PRE_ARBITRATION|ARBITRATION)$")


class ProvisionalCredit(Strict):
    amount_paise: int | None = Field(default=None, gt=0)


class DisputeResolve(Strict):
    merchant_liable: bool
    amount_paise: int | None = Field(default=None, gt=0)
    reason: str | None = None


# ---- batch ----------------------------------------------------------------
class DayRunRequest(Strict):
    business_date: date
    day_type: str | None = Field(
        default=None,
        pattern=r"^(NORMAL|BILLING_CYCLE_END|PAYMENT_DUE_DATE|REAL_DUE_DATE)$")
    reason: str | None = None


# ---- service requests -----------------------------------------------------
class ServiceRequestCreate(Strict):
    customer_id: str
    account_id: str | None = None
    category: str = Field(pattern=r"^(QUERY|REQUEST|COMPLAINT)$")
    request_type: str
    subject: str = Field(max_length=160)
    description: str | None = None
    priority: str = Field(default="NORMAL", pattern=r"^(LOW|NORMAL|HIGH|URGENT)$")
    channel: str = "CRM"
    parameters: dict[str, Any] | None = None


class ServiceRequestUpdate(Strict):
    status: str | None = None
    assigned_to: str | None = None
    priority: str | None = None
    resolution: str | None = None


class NoteCreate(Strict):
    note: str
    author: str = "crm.agent"


# ---- new / typed schemas for previously untyped or missing endpoints ------
class LoanDisburseRequest(Strict):
    principal_paise: int = Field(gt=0)
    tenure_months: int = Field(ge=1, le=120)
    consent_ref: str | None = None


class LoanCancelRequest(Strict):
    reason: str = "Customer requested cancellation"


class AllocationCreate(Strict):
    amount_paise: int = Field(gt=0)


class SimulationAccountAdd(Strict):
    program_id: str
    allocated_limit_paise: int = Field(default=10_000_000, gt=0)
    cash_limit_paise: int | None = Field(default=None, ge=0)
    customer_name: str | None = None
    mobile: str | None = None
    #: Optional; lets a voice agent verify the caller. Synthetic data only.
    dob: date | None = None


class ValidationAuthoriseRequest(Strict):
    account_id: str
    action: str
    card_id: str | None = None
    amount_paise: int | None = Field(default=None, ge=0)
    channel: str | None = None


class OtsCaseCreate(Strict):
    account_id: str
    agreed_settlement_paise: int = Field(gt=0)
    payment_due_date: date
    approval_ref: str | None = None
    reason: str = "One-time settlement agreed"


class WriteOffRequest(Strict):
    reason: str
    approval_ref: str | None = None


class CardIssueRequest(Strict):
    category: str = "PHYSICAL"
    network: str = "VISA"
    customer_name: str | None = None


class CardControlsUpdate(Strict):
    domestic_atm: bool | None = None
    domestic_pos: bool | None = None
    domestic_ecom: bool | None = None
    domestic_contactless: bool | None = None
    international_atm: bool | None = None
    international_pos: bool | None = None
    international_ecom: bool | None = None
    international_contactless: bool | None = None
    upi_enabled: bool | None = None


class CardReplaceRequest(Strict):
    reason: str = "Damaged or lost card"
    charge_fee: bool = False
