"""Fixed numeric transaction type codes.

Every distinct financial event / ledger movement carries a deterministic 4-digit
numeric code so statements, API consumers, and console filters can uniquely
identify minute transaction details (principal vs cash advance vs specific fee
vs specific charge vs EMI interest vs GST vs repayment vs waiver vs surplus).
"""
from __future__ import annotations

#: Exact code -> (fixed numeric code, human label)
NUMERIC_CODES: dict[str, tuple[str, str]] = {
    # Principal & Card Spend (1xxx)
    "PURCHASE": ("1001", "Retail Purchase"),
    "PRINCIPAL": ("1001", "Retail Purchase"),
    "CASH_PRINCIPAL": ("1002", "Cash Advance"),
    "CASH_ADVANCE": ("1002", "Cash Advance"),
    "REFUND": ("1003", "Settlement Refund"),
    "SETTLEMENT_REFUND": ("1003", "Settlement Refund"),
    "AUTHORISATION": ("1004", "Authorisation Hold"),
    # Loans & EMI (2xxx)
    "EMI_CONV": ("2001", "EMI Principal Conversion"),
    "EMI_PRINCIPAL": ("2001", "EMI Principal"),
    "EMI": ("2002", "EMI Instalment Principal"),
    "EMI_DUE_PRINCIPAL": ("2002", "EMI Instalment Principal"),
    "EMI_INTEREST": ("2003", "EMI Interest"),
    "EMI_INTEREST_RECEIVABLE": ("2003", "EMI Interest"),
    "FORECLOSURE": ("2004", "Loan Foreclosure"),
    # Fees (3xxx)
    "JOINING_FEE": ("3001", "Joining Fee"),
    "ANNUAL_MEMBERSHIP_FEE": ("3002", "Annual Membership Fee"),
    "CARD_REPLACEMENT_FEE": ("3003", "Card Replacement Fee"),
    "CONVENIENCE_FEE": ("3004", "Convenience Fee"),
    "LOAN_PROCESSING_FEE": ("3005", "Loan Processing Fee"),
    "LOAN_FORECLOSURE_FEE": ("3006", "Loan Foreclosure Fee"),
    "LOAN_CANCELLATION_FEE": ("3007", "Loan Cancellation Fee"),
    "FEE_RECEIVABLE": ("3099", "Fee Receivable"),
    "FEE": ("3099", "Fee"),
    # Charges (4xxx)
    "LATE_PAYMENT_CHARGE": ("4001", "Late Payment Charge"),
    "FINANCIAL_CHARGE": ("4002", "Financial Charge"),
    "FOREIGN_CURRENCY_MARKUP": ("4003", "Foreign Currency Markup"),
    "CHARGE_RECEIVABLE": ("4099", "Charge Receivable"),
    "CHARGE": ("4099", "Charge"),
    # GST / Tax (5xxx)
    "GST_CGST": ("5001", "CGST"),
    "GST_SGST": ("5002", "SGST"),
    "GST_IGST": ("5003", "IGST"),
    "GST_RECEIVABLE": ("5004", "GST Receivable"),
    "FEE_GST": ("5004", "GST on Fee"),
    "CHARGE_GST": ("5004", "GST on Charge"),
    "EMI_GST": ("5004", "GST on EMI Interest"),
    "TAX": ("5004", "GST"),
    "GST": ("5004", "GST"),
    # Repayments (6xxx)
    "REPAYMENT_RECEIPT": ("6001", "Repayment Receipt"),
    "REPAYMENT_ALLOCATION": ("6002", "Repayment Allocation"),
    "REPAYMENT": ("6001", "Repayment"),
    # Waivers, Surplus & Rewards Liability (7xxx)
    "WAIVER": ("7001", "Waiver"),
    "SURPLUS_TRANSFER": ("7002", "Surplus Credit Transfer"),
    "SURPLUS": ("7002", "Surplus"),
    "SURPLUS_PAYOUT": ("7003", "Surplus Payout"),
    "REWARDS_LIABILITY": ("7101", "Rewards Liability"),
    "REWARDS_EARN": ("7101", "Rewards Earned"),
    "REWARDS_ADJUSTMENT": ("7102", "Rewards Adjustment Credit"),
    "REWARDS_REDEMPTION": ("7103", "Rewards Redemption"),
    "REWARDS_REVERSAL": ("7104", "Rewards Reversal"),
    "REWARDS_EXPENSE": ("7105", "Rewards Program Expense"),
    # Reversals & Adjustments (8xxx)
    "REVERSAL": ("8001", "Reversal"),
    "ADJUSTMENT": ("8002", "Adjustment"),
}

_NARRATIVE_HINTS: tuple[tuple[str, str, str], ...] = (
    ("JOINING_FEE", "3001", "Joining Fee"),
    ("ANNUAL_MEMBERSHIP_FEE", "3002", "Annual Membership Fee"),
    ("CARD_REPLACEMENT_FEE", "3003", "Card Replacement Fee"),
    ("CONVENIENCE_FEE", "3004", "Convenience Fee"),
    ("LOAN_PROCESSING_FEE", "3005", "Loan Processing Fee"),
    ("LOAN_FORECLOSURE_FEE", "3006", "Loan Foreclosure Fee"),
    ("LOAN_CANCELLATION_FEE", "3007", "Loan Cancellation Fee"),
    ("LATE_PAYMENT_CHARGE", "4001", "Late Payment Charge"),
    ("FINANCIAL_CHARGE", "4002", "Financial Charge"),
    ("FOREIGN_CURRENCY_MARKUP", "4003", "Foreign Currency Markup"),
)


def resolve_numeric_code(
    transaction_code: str | None = None,
    ledger_code: str | None = None,
    transaction_type: str | None = None,
    narrative: str | None = None,
) -> tuple[str, str]:
    """Return (fixed_4_digit_code, label) for a ledger entry or transaction."""
    nar_upper = (narrative or "").upper()
    tc_upper = (transaction_code or "").upper()
    lc_upper = (ledger_code or "").upper()
    tt_upper = (transaction_type or "").upper()

    # Check narrative for exact fee/charge policy codes first (unless it's GST or WAIVER)
    if lc_upper not in ("GST_RECEIVABLE", "GST_CGST", "GST_SGST", "GST_IGST") and tc_upper != "WAIVER":
        for token, num, label in _NARRATIVE_HINTS:
            if token in nar_upper:
                return num, label

    for candidate in (tc_upper, lc_upper, tt_upper):
        if candidate in NUMERIC_CODES:
            return NUMERIC_CODES[candidate]

    return "8002", "Adjustment"
