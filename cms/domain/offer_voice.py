"""Fixed V1 catalogues for the Outbound Product Offers voice agent.

Companion to ``collections_voice``: calling calendar, windows, attempts, capacity,
languages, voices and central policy limits are shared from there. What is here is
offer-specific: templates, the 8-stage talk track, offer fields per product, intent
capture, outcome handling, dispositions and audience fields.

Commercial terms never come from this file or from a campaign user: they come from
the offer engine (``offer`` rows under OFFER policies) and the loan engine's
schedule and fee calculators, revalidated at call start.
"""
from __future__ import annotations

from cms.domain import collections_voice as C

OFFER_TYPES = {
    "CREDIT_LIMIT_INCREASE": "Credit limit increase",
    "EMI_CONVERSION": "EMI conversion",
    "PERSONAL_LOAN": "Personal loan",
}
PURPOSES = {
    "CREDIT_LIMIT_INCREASE": "Present a pre-approved credit limit increase",
    "EMI_CONVERSION": "Present an EMI conversion offer",
    "PERSONAL_LOAN": "Present a personal loan offer",
}
OBJECTIVE = "PRESENT_OFFER"
OBJECTIVES = {OBJECTIVE: "Present eligible offer and capture customer intent"}

TEMPLATES = {
    "LIMIT_INCREASE": {"label": "Pre-approved limit increase", "types": ["CREDIT_LIMIT_INCREASE"]},
    "EMI_CONVERSION": {"label": "EMI conversion", "types": ["EMI_CONVERSION"]},
    "PERSONAL_LOAN": {"label": "Personal loan offer", "types": ["PERSONAL_LOAN"]},
    "MULTI_PRODUCT": {"label": "Multi-product offer agent",
                      "types": ["CREDIT_LIMIT_INCREASE", "EMI_CONVERSION", "PERSONAL_LOAN"]},
}

SPEAKING_STYLES = {"PROFESSIONAL": "Professional", "FRIENDLY": "Friendly",
                   "CONSULTATIVE": "Consultative", "EMPATHETIC": "Empathetic"}

# The fixed 8-step sequence. ``editable`` stages carry bank text; the rest are
# platform-controlled (verification policy, bank-sourced key terms, intent record).
STAGES = [
    ("opening", "Opening / agent introduction", "Introduction and bank/agent identification", True),
    ("verification", "Customer verification instruction", "Customer verification and permission to discuss the offer", False),
    ("offer_intro", "Offer introduction", "Confirm that an offer is available and valid", True),
    ("key_terms", "Key terms explanation", "Present product-specific offer details and key disclosures", False),
    ("benefit", "Benefit explanation", "Present the benefits, without altering rates, fees or terms", True),
    ("questions", "Customer questions", "Answer questions using the approved FAQ and offer data", False),
    ("intent_question", "Intent confirmation question", "Ask whether to proceed, decline or decide later", True),
    ("closing", "Closing instruction", "Confirm the recorded intent and explain the next step", True),
]
VERIFICATION_POLICY = ("Before mentioning any offer, confirm you are speaking to the account holder: ask for "
                       "their full name and the last four digits of the registered mobile number. If they cannot "
                       "confirm, do not disclose that an offer exists and end politely.")
KEY_TERMS_POLICY = ("The platform inserts the bank-sourced offer values (amounts, rate, fee, tenures, EMI, total "
                    "payable, expiry) in the approved disclosure format. Quote only these values.")
DEFAULT_TEXT = {
    "opening": ("Greet the customer by first name and introduce yourself as the bank's virtual assistant. "
                "Say the call is recorded and ask if it is a good time to talk."),
    "offer_intro": ("Tell the customer they have a personalised, pre-approved offer that is valid until the "
                    "expiry date, and ask if they would like to hear the details."),
    "benefit": "Explain the benefit in one or two sentences using the approved benefit points only.",
    "intent_question": ("Ask clearly: would you like to go ahead with this offer, would you prefer not to, or "
                        "would you like some time to decide and a call back later?"),
    "closing": ("Repeat the recorded choice. If they chose to go ahead, explain that the bank will complete the "
                "next step separately and that nothing has been booked or changed yet. Thank them and close."),
}
TEMPLATE_TEXT = {
    "LIMIT_INCREASE": {"benefit": "More room for planned purchases and emergencies, at no change to your existing terms unless stated."},
    "EMI_CONVERSION": {"benefit": "Spread a large purchase into fixed monthly instalments you can plan around."},
    "PERSONAL_LOAN": {"benefit": "Funds for your plans with a fixed EMI, subject to the bank's final checks."},
}
EXPLANATION_STYLES = {"CONCISE": "Concise", "STANDARD": "Standard", "DETAILED": "Detailed"}
OBJECTION_STYLES = {"ACKNOWLEDGE": "Acknowledge and clarify", "FAQ": "Provide approved FAQ",
                    "CALLBACK": "Offer a callback", "END_POLITELY": "End politely"}

FAQS = {
    "CREDIT_LIMIT_INCREASE": [
        ("CLI_FEES", "Is there a fee for the higher limit?", "There is no fee for the limit increase itself unless the offer states one."),
        ("CLI_EFFECT", "When does the new limit apply?", "After you confirm, the bank completes its checks and updates the limit; you will be notified."),
        ("CLI_OPT_OUT", "Can I lower it later?", "Yes, you can ask the bank to reduce your limit at any time."),
    ],
    "EMI_CONVERSION": [
        ("EMI_FORECLOSE", "Can I close the EMI early?", "Yes, early closure is allowed under the bank's foreclosure terms."),
        ("EMI_LIMIT", "Does it change my credit limit?", "The converted amount stays blocked on your limit and is released as you pay each EMI."),
        ("EMI_TENURE", "Can I choose a different tenure?", "Only the tenures listed in your offer are available."),
    ],
    "PERSONAL_LOAN": [
        ("PL_SANCTION", "Is the loan approved?", "It is pre-approved and subject to the bank's final validation before any disbursal."),
        ("PL_DISBURSAL", "When would I receive the money?", "Only after you complete the bank's application and final checks."),
        ("PL_PREPAY", "Can I prepay?", "Yes, under the bank's prepayment terms."),
    ],
}

#: Approved disclosure templates per product and language (version strings).
DISCLOSURES = {
    ("CREDIT_LIMIT_INCREASE", "en-IN"): "DISC-CLI-EN v3",
    ("CREDIT_LIMIT_INCREASE", "hi-IN"): "DISC-CLI-HI v2",
    ("EMI_CONVERSION", "en-IN"): "DISC-EMI-EN v2",
    ("EMI_CONVERSION", "hi-IN"): "DISC-EMI-HI v1",
    ("PERSONAL_LOAN", "en-IN"): "DISC-PL-EN v4",
    ("PERSONAL_LOAN", "hi-IN"): "DISC-PL-HI v2",
}
DISCLOSURE_TEXT = {
    "CREDIT_LIMIT_INCREASE": "This is a pre-approved offer valid until the date stated. Your limit changes only after the bank completes its process.",
    "EMI_CONVERSION": "EMI amounts include interest at the stated rate; a processing fee and GST may apply as stated. Conversion happens only after the bank completes its process.",
    "PERSONAL_LOAN": "This offer is pre-approved and subject to final validation. Nothing is sanctioned or disbursed on this call.",
}

# ---------------------------------------------------------------------------
# Offer data access (A3): what the agent may read. Required fields are locked.
# ---------------------------------------------------------------------------
COMMON_FIELDS = [
    ("OFFER_REF", "Offer reference ID (masked in speech)", True),
    ("OFFER_TYPE", "Offer type", True),
    ("OFFER_STATUS", "Offer status", True),
    ("OFFER_EXPIRY", "Offer validity / expiry date", True),
    ("CUSTOMER_FIRST_NAME", "Customer first name", False),
    ("PREFERRED_LANGUAGE", "Customer preferred language", False),
    ("PRODUCT_NAME", "Product name", True),
    ("OFFER_SUMMARY", "Approved offer summary", True),
]
PRODUCT_FIELDS = {
    "CREDIT_LIMIT_INCREASE": [
        ("EXISTING_LIMIT", "Existing credit limit", True),
        ("OFFERED_LIMIT", "Offered credit limit", True),
        ("INCREASE_AMOUNT", "Incremental increase amount", True),
        ("EFFECTIVE_DATE", "Offer effective date", False),
        ("CLI_FEES", "Fees or revised charges", False),
        ("TERMS_REF", "Terms and conditions reference", True),
    ],
    "EMI_CONVERSION": [
        ("TXN_REF", "Eligible transaction reference (masked)", True),
        ("TXN_DATE", "Transaction date", True),
        ("MERCHANT", "Merchant / transaction description", False),
        ("TXN_AMOUNT", "Original transaction amount", True),
        ("CONVERSION_AMOUNT", "Eligible conversion amount", True),
        ("TENURE_OPTIONS", "Available tenure options", True),
        ("RATE", "Interest rate / APR", True),
        ("EMI_AMOUNT", "Monthly EMI amount (per tenure)", True),
        ("PROCESSING_FEE", "Processing fee", True),
        ("TOTAL_PAYABLE", "Total payable (per tenure)", True),
        ("FIRST_EMI_DATE", "First EMI date", False),
        ("PREPAYMENT_TERMS", "Prepayment / foreclosure terms", False),
    ],
    "PERSONAL_LOAN": [
        ("LOAN_AMOUNT", "Pre-approved loan amount", True),
        ("TENURE_OPTIONS", "Available loan tenure options", True),
        ("RATE", "Interest rate / APR", True),
        ("EMI_AMOUNT", "Indicative EMI", True),
        ("PROCESSING_FEE", "Processing fee", True),
        ("NET_DISBURSAL", "Net disbursal amount", False),
        ("TOTAL_PAYABLE", "Total repayment amount", True),
        ("PREPAYMENT_TERMS", "Prepayment / foreclosure terms", False),
        ("FINAL_APPROVAL", "Final approval condition", True),
    ],
}

# ---------------------------------------------------------------------------
# Intent capture (A4) and outcome handling (A5 / C5)
# ---------------------------------------------------------------------------
INTENTS = {"ACCEPTED": "Accepted", "DECLINED": "Declined", "DEFERRED": "Deferred"}
DECLINE_REASONS = {"NOT_INTERESTED": "Not interested", "RATE_OR_FEES": "Rate or fees not suitable",
                   "AMOUNT_NOT_SUITABLE": "Offer amount not suitable", "HAS_SIMILAR": "Already has similar product",
                   "REVIEW_LATER": "Wants to review later", "OTHER": "Other"}
DEFERRAL_REASONS = {"BUSY": "Busy now", "NEEDS_TIME": "Needs time to review",
                    "DISCUSS_FAMILY": "Wants to discuss with family", "SALARY_DATE": "Wants callback on salary date",
                    "HAS_QUESTIONS": "Has questions", "OTHER": "Other"}
ACCEPTED_ACTIONS = {"RECORD_ONLY": "Record intent only", "SALES_LEAD": "Create bank sales lead",
                    "FOLLOW_UP": "Create product fulfilment follow-up task",
                    "SECURE_LINK": "Send bank-approved secure link (not integrated)"}
DESTINATIONS = {"SALES_QUEUE": "Bank sales queue", "FULFILMENT_QUEUE": "Product fulfilment queue",
                "DIGITAL_JOURNEY": "Approved digital journey (not integrated)"}
SUPPRESSION_OPTIONS = {"NONE": ("No additional suppression", 0), "30D": ("30 days", 30),
                       "60D": ("60 days", 60), "90D": ("90 days", 90)}
DEFERRED_ACTIONS = {"SCHEDULE_CALLBACK": "Schedule callback in same campaign",
                    "FOLLOW_UP": "Create bank follow-up task"}
DEFERRED_OWNERS = {"SAME_AGENT": "Same product-offer agent", "HUMAN_SALES": "Bank-configured human sales queue"}
NO_TIME_OPTIONS = {"NEXT_SLOT": "Offer next available permitted slot", "HUMAN_FOLLOW_UP": "Create human follow-up"}
WRITE_FAILURE = {"RETRY": "Retry within platform limits", "FOLLOW_UP": "Create bank follow-up task",
                 "OPS_REVIEW": "Flag for operations review"}
REPRESENT_AFTER_DEFERRED = {"CALLBACK_ONLY": "On scheduled callback only",
                            "NO_REPRESENT": "Do not re-present; capture follow-up only"}
OFFER_SOURCES = {"OFFER_ENGINE": "Bank offer engine (Unstop OFFER policies)"}
REFRESH_METHODS = {"REVALIDATE": "Fetch at audience selection and revalidate at call start",
                   "CALL_START": "Fetch at call start"}
STALE_HANDLING = {"OPS_EXCEPTION": "Do not present offer and create operations exception",
                  "END_CALL": "End call without offer presentment"}

PROHIBITED_RULES = [
    "Never invent, estimate, round or negotiate any amount, rate, fee, tenure or EMI",
    "Never disclose an offer before the customer is verified",
    "Never say the limit is increased, the EMI is converted or the loan is sanctioned or disbursed",
    "Never ask for passwords, PINs, OTPs or full card details",
    "Never pressure the customer; respect a no immediately",
]

TEST_SCENARIOS = {
    "ACCEPTS": "Customer accepts", "DECLINES": "Customer declines", "DEFERS": "Customer defers",
    "ASKS_QUESTIONS": "Customer asks questions", "OFFER_EXPIRED": "Offer expired",
    "OFFER_WITHDRAWN": "Offer withdrawn", "NOT_VERIFIED": "Customer not verified",
    "DATA_UNAVAILABLE": "Offer data unavailable",
}

# ---------------------------------------------------------------------------
# Campaign dispositions (C4.2): call outcome is separate from offer intent.
# ---------------------------------------------------------------------------
DISPOSITIONS = {
    "NO_ANSWER": {"label": "No answer", "actions": ["RETRY", "STOP"], "delay": True},
    "BUSY": {"label": "Busy", "actions": ["RETRY", "STOP"], "delay": True},
    "UNREACHABLE": {"label": "Not reachable", "actions": ["RETRY", "STOP"], "delay": True},
    "REJECTED": {"label": "Call rejected", "actions": ["RETRY", "STOP"], "delay": True},
    "NOT_VERIFIED": {"label": "Customer not verified", "actions": ["END", "RETRY_LATER"], "delay": True},
    "OFFER_UNAVAILABLE": {"label": "Offer unavailable / expired at call time",
                          "actions": ["STOP_CUSTOMER", "OPS_EXCEPTION"], "delay": False},
    "ACCEPTED": {"label": "Offer presented — Accepted", "actions": ["RECORD_AND_NEXT_STEP"], "delay": False},
    "DECLINED": {"label": "Offer presented — Declined", "actions": ["RECORD_AND_SUPPRESS"], "delay": False},
    "DEFERRED": {"label": "Offer presented — Deferred", "actions": ["RECORD_AND_CALLBACK"], "delay": False},
    "PRESENTED_NO_INTENT": {"label": "Offer presented — no intent", "actions": ["RETRY_LATER", "END"], "delay": True},
    "HUMAN_REQUESTED": {"label": "Customer requests human", "actions": ["HUMAN_SALES_FOLLOW_UP"], "delay": False},
    "WRONG_NUMBER": {"label": "Wrong person / wrong number",
                     "actions": ["SUPPRESS_NUMBER", "CONTACT_DATA_FOLLOW_UP"], "delay": False},
    "NO_MARKETING": {"label": "Customer requests no further marketing calls",
                     "actions": ["RECORD_PREFERENCE"], "delay": False},
    "TECHNICAL_FAILURE": {"label": "Technical call failure", "actions": ["PLATFORM_RETRY", "MARK_FAILED"], "delay": False},
}
NEXT_ACTIONS = {
    "RETRY": "Retry", "STOP": "Stop for campaign", "END": "End call", "RETRY_LATER": "Retry later",
    "STOP_CUSTOMER": "Stop for customer", "OPS_EXCEPTION": "Create operations exception",
    "RECORD_AND_NEXT_STEP": "Record Accepted intent and create the configured next step",
    "RECORD_AND_SUPPRESS": "Record Declined intent and apply suppression",
    "RECORD_AND_CALLBACK": "Record Deferred intent and schedule callback / follow-up",
    "HUMAN_SALES_FOLLOW_UP": "Create human sales follow-up",
    "SUPPRESS_NUMBER": "Suppress number", "CONTACT_DATA_FOLLOW_UP": "Create contact-data follow-up",
    "RECORD_PREFERENCE": "Record preference and suppress marketing calls",
    "PLATFORM_RETRY": "Platform-managed technical retry", "MARK_FAILED": "Mark failed",
}
RIGHT_PARTY_DISPOSITIONS = {"ACCEPTED", "DECLINED", "DEFERRED", "PRESENTED_NO_INTENT", "HUMAN_REQUESTED",
                            "NO_MARKETING"}
PRESENTED_DISPOSITIONS = {"ACCEPTED", "DECLINED", "DEFERRED", "PRESENTED_NO_INTENT"}


def default_retry_table() -> dict[str, dict]:
    rows = {}
    for code, d in DISPOSITIONS.items():
        rows[code] = {"action": d["actions"][0], "delay": "24H" if d["delay"] else None,
                      "custom_value": None, "custom_unit": None}
    rows["NOT_VERIFIED"]["action"] = "RETRY_LATER"
    rows["PRESENTED_NO_INTENT"]["delay"] = "48H"
    return rows


def default_offer_strategy() -> dict:
    return {
        "frequency": {"max_presentations": 1, "after_deferred": "CALLBACK_ONLY"},
        "intent": {"accepted_action": "SALES_LEAD", "accepted_destination": "SALES_QUEUE",
                   "accepted_message": ("Thank you. I have recorded that you would like to proceed. The bank will "
                                        "contact you to complete the next step; nothing has been changed or booked yet."),
                   "decline_suppression": "90D", "deferred_action": "SCHEDULE_CALLBACK",
                   "deferred_owner": "SAME_AGENT", "deferred_horizon": "3D",
                   "no_time": "NEXT_SLOT", "write_failure": "FOLLOW_UP"},
    }


AUDIENCE_FIELDS = {
    "OFFER_EXPIRY": {"label": "Offer expiry date", "type": "date", "ops": ["AFTER", "BETWEEN"]},
    "LANGUAGE": {"label": "Preferred language", "type": "multi", "ops": ["IN"], "values": list(C.LANGUAGES)},
    "ACCOUNT_STATUS": {"label": "Customer/account status", "type": "enum", "ops": ["IS", "IS_NOT"],
                       "values": ["ACTIVE", "NEW", "SOFT_BLOCK", "DORMANT"]},
    "STATE": {"label": "State/region", "type": "multi", "ops": ["IN"]},
    "EXISTING_LIMIT": {"label": "Existing credit limit", "type": "amount", "ops": ["GT", "LT", "BETWEEN"],
                       "product": "CREDIT_LIMIT_INCREASE"},
    "OFFERED_LIMIT": {"label": "Offered credit limit", "type": "amount", "ops": ["GT", "LT", "BETWEEN"],
                      "product": "CREDIT_LIMIT_INCREASE"},
    "INCREASE_AMOUNT": {"label": "Increase amount", "type": "amount", "ops": ["GT", "LT", "BETWEEN"],
                        "product": "CREDIT_LIMIT_INCREASE"},
    "TXN_AMOUNT": {"label": "Eligible transaction amount", "type": "amount", "ops": ["GT", "LT", "BETWEEN"],
                   "product": "EMI_CONVERSION"},
    "TXN_DATE": {"label": "Transaction date", "type": "date", "ops": ["BEFORE", "AFTER", "BETWEEN"],
                 "product": "EMI_CONVERSION"},
    "TENURE": {"label": "Available tenure", "type": "multi", "ops": ["IN"],
               "values": ["3", "6", "9", "12", "18", "24", "36", "48", "60"]},
    "LOAN_AMOUNT": {"label": "Pre-approved amount", "type": "amount", "ops": ["GT", "LT", "BETWEEN"],
                    "product": "PERSONAL_LOAN"},
}

MANDATORY_EXCLUSIONS = {
    "NO_VALID_OFFER": "No active / valid offer",
    "OFFER_UNAVAILABLE": "Offer expired, withdrawn, accepted or fulfilled",
    "NOT_ELIGIBLE": "Customer/account not eligible in the source system",
    "MARKETING_SUPPRESSED": "Do-not-contact or marketing suppression",
    "NO_CONSENT": "Communication consent absent or withdrawn",
    "COMPLAINT_OR_RESTRICTION": "Unresolved complaint, dispute or restriction",
    "DUPLICATE": "Duplicate customer / offer record",
    "FREQUENCY_CAP": "Offer already presented up to the permitted frequency",
    "DECLINE_SUPPRESSED": "Declined this offer type within the suppression period",
}

OFFER_FIELD_MAPPING = [
    ("Customer identifier", "offer.account_id → account.account_id / customer.customer_id"),
    ("Offer ID", "offer.offer_id"),
    ("Eligibility status", "offer.status: GENERATED, QUEUED → Available · ACCEPTED → Accepted · DECLINED → Declined · EXPIRED → Expired"),
    ("Offer expiry", "offer.valid_until"),
    ("Offer amount", "offer.amount_paise"),
    ("Existing limit", "account_limits.account_allocated_limit (live, at call start)"),
    ("Tenure options", "offer.terms.tenure_options / offer.tenure_months"),
    ("Interest rate", "loan policy rate card (LoanService.rate_for)"),
    ("EMI, interest, GST, total payable", "loan engine build_schedule (per tenure)"),
    ("Processing fee", "fee policy named by the loan policy's processing_fee_code"),
    ("Merchant / transaction", "ledger_entry referenced by offer.reference_id (masked)"),
]
