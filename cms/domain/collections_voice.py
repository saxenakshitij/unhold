"""Fixed V1 catalogues for the Collections Voice Agent platform.

Bank users pick from these lists; they never type field names, tool names or
dispositions. Central policy limits live here too: campaign settings may be
stricter, never looser.
"""
from __future__ import annotations

from datetime import date

# ---------------------------------------------------------------------------
# Agent profile
# ---------------------------------------------------------------------------
TEMPLATES = {
    "EARLY_DPD_REMINDER": {
        "label": "Early DPD reminder",
        "objective": "REMIND_OVERDUE",
        "actions": ["FETCH_DUES", "FETCH_PAYMENTS", "RECORD_PTP", "SCHEDULE_CALLBACK",
                    "SEND_PAYMENT_LINK", "CREATE_CASE", "ESCALATE"],
        "required_fields": ["DPD", "OVERDUE_AMOUNT", "DUE_DATE"],
    },
    "PTP_FOLLOW_UP": {
        "label": "PTP follow-up",
        "objective": "OBTAIN_PTP",
        "actions": ["FETCH_DUES", "FETCH_PAYMENTS", "RECORD_PTP", "SCHEDULE_CALLBACK",
                    "CREATE_CASE", "ESCALATE"],
        "required_fields": ["DPD", "OVERDUE_AMOUNT", "PTP_DATE", "PTP_AMOUNT", "PTP_STATUS"],
    },
    "BROKEN_PTP_FOLLOW_UP": {
        "label": "Broken PTP follow-up",
        "objective": "BROKEN_PTP",
        "actions": ["FETCH_DUES", "FETCH_PAYMENTS", "RECORD_PTP", "SCHEDULE_CALLBACK",
                    "SEND_PAYMENT_LINK", "CREATE_CASE", "ESCALATE"],
        "required_fields": ["DPD", "OVERDUE_AMOUNT", "PTP_DATE", "PTP_AMOUNT", "PTP_STATUS"],
    },
    "GENERAL_OVERDUE": {
        "label": "General overdue reminder",
        "objective": "REMIND_OVERDUE",
        "actions": ["FETCH_DUES", "RECORD_PTP", "SCHEDULE_CALLBACK", "CREATE_CASE", "ESCALATE"],
        "required_fields": ["DPD", "OVERDUE_AMOUNT"],
    },
}

OBJECTIVES = {
    "REMIND_OVERDUE": "Remind customer of overdue amount",
    "OBTAIN_PTP": "Obtain payment commitment (PTP)",
    "BROKEN_PTP": "Follow up on broken PTP",
    "CONFIRM_PAYMENT": "Confirm payment status",
}

# Campaign objective -> agent objectives that may serve it.
CAMPAIGN_OBJECTIVES = {
    "REMIND_OVERDUE": "Overdue reminder",
    "OBTAIN_PTP": "Obtain PTP",
    "BROKEN_PTP": "Broken PTP follow-up",
    "CONFIRM_PAYMENT": "Payment status confirmation",
}

STAGES = [
    ("opening", "Opening / introduction", "Introduction and disclosure"),
    ("verification", "Identity verification instruction", "Customer verification"),
    ("account_summary", "Account summary instruction", "Account / overdue summary (only after verification)"),
    ("payment_discussion", "Payment discussion instruction", "Understand reason for non-payment and payment intent"),
    ("resolution", "Resolution / next-step instruction", "Resolve: PTP, payment information, callback, dispute or escalation"),
    ("closing", "Closing instruction", "Confirm next step and close"),
]

DEFAULT_STAGE_TEXT = {
    "opening": ("Greet the customer by first name, introduce yourself as the virtual collections "
                "assistant of the bank, say the call is recorded, and ask if it is a good time to talk."),
    "verification": ("Before sharing any account detail, confirm you are speaking to the account holder: "
                     "ask them to confirm their full name and the last four digits of their registered "
                     "mobile number. If they cannot, do not disclose anything."),
    "account_summary": ("State the overdue amount, the days past due and the due date in plain words. "
                        "Use rupees with Indian grouping. Never threaten or mention legal action."),
    "payment_discussion": ("Ask, without pressure, why the payment was missed and when they can pay. "
                           "Listen for hardship; if they mention job loss, illness or bereavement, be "
                           "empathetic and offer a human follow-up."),
    "resolution": ("If they give a date and amount, record a promise to pay. If they ask, send a payment "
                   "link. If they are busy, schedule a callback. If they dispute the dues, create a case. "
                   "If they ask for a person, escalate."),
    "closing": ("Repeat the agreed next step with its date and amount, thank them, and end the call "
                "politely."),
}

TEMPLATE_STAGE_TEXT = {
    "PTP_FOLLOW_UP": {
        "account_summary": ("Remind the customer of the payment they promised: its date and amount, "
                            "and the overdue amount still outstanding."),
        "payment_discussion": "Ask whether the promised payment has been made or is still on track.",
    },
    "BROKEN_PTP_FOLLOW_UP": {
        "account_summary": ("Say that the promised payment of the stated amount on the stated date was not "
                            "received, and give the current overdue amount."),
        "payment_discussion": ("Ask what prevented the payment, without blame, and agree a new, realistic "
                               "date and amount."),
    },
}

def default_instructions(template: str) -> str:
    """The template's call flow as one plain-English instruction the bank can edit."""
    text = {**DEFAULT_STAGE_TEXT, **TEMPLATE_STAGE_TEXT.get(template, {})}
    return "\n\n".join(f"{stage}: {text[key]}" for key, _, stage in STAGES)


#: The longest instruction text an agent version may carry.
MAX_INSTRUCTIONS = 6000

LANGUAGES = {
    "en-IN": "English (India)",
    "hi-IN": "Hindi",
    "ta-IN": "Tamil",
    "te-IN": "Telugu",
    "mr-IN": "Marathi",
    "bn-IN": "Bengali",
}

# Pre-integrated voices; every one is multilingual on the configured speech stack.
VOICES = {
    "Kore": "Kore — warm, female",
    "Puck": "Puck — bright, male",
    "Charon": "Charon — calm, male",
    "Aoede": "Aoede — clear, female",
}

LANGUAGE_HANDLING = {
    "PRIMARY_ONLY": "Use primary language",
    "ALLOW_SWITCH": "Allow switch to selected additional languages",
}
SPEAKING_STYLES = {"PROFESSIONAL": "Professional", "FRIENDLY": "Friendly",
                   "EMPATHETIC": "Empathetic", "FIRM_RESPECTFUL": "Firm and respectful"}
SPEAKING_SPEEDS = {"SLOW": "Slow", "NORMAL": "Normal", "FAST": "Fast"}

# ---------------------------------------------------------------------------
# CMS field access (mapped standard fields only)
# ---------------------------------------------------------------------------
CMS_FIELD_GROUPS = {
    "identity": ("Customer identity", [
        ("CUSTOMER_NAME", "Customer name"),
        ("MOBILE_MASKED", "Registered mobile (masked)"),
    ]),
    "account": ("Account", [
        ("ACCOUNT_NUMBER", "Account number"),
        ("PRODUCT", "Loan product"),
        ("ACCOUNT_STATUS", "Account status"),
    ]),
    "delinquency": ("Delinquency", [
        ("DPD", "Days past due"),
        ("BUCKET", "Delinquency bucket"),
        ("OVERDUE_AMOUNT", "Overdue amount"),
        ("TOTAL_OUTSTANDING", "Total outstanding"),
        ("DUE_DATE", "Due date"),
        ("MINIMUM_DUE", "Minimum due"),
    ]),
    "payment": ("Payment", [
        ("LAST_PAYMENT_DATE", "Last payment date"),
        ("LAST_PAYMENT_AMOUNT", "Last payment amount"),
    ]),
    "ptp": ("Promise to pay", [
        ("PTP_DATE", "Existing PTP date"),
        ("PTP_AMOUNT", "Existing PTP amount"),
        ("PTP_STATUS", "PTP status"),
    ]),
    "interaction": ("Previous interaction", [
        ("LAST_CALL_DATE", "Last call date"),
        ("LAST_CALL_DISPOSITION", "Last call disposition"),
    ]),
    "preference": ("Customer preference", [
        ("PREFERRED_LANGUAGE", "Preferred language"),
    ]),
}
CMS_FIELDS = {code: label for _, (_, items) in CMS_FIELD_GROUPS.items() for code, label in items}
#: Platform standard field -> CMS source (the pre-integrated mapping, admin-owned).
FIELD_MAPPING = {
    "CUSTOMER_NAME": "customer.customer_full_name",
    "MOBILE_MASKED": "customer.customer_mobile_number (masked to last 4)",
    "ACCOUNT_NUMBER": "account.account_number",
    "PRODUCT": "program.program_name",
    "ACCOUNT_STATUS": "account.account_status",
    "DPD": "current_account_delinquency.dpd",
    "BUCKET": "current_account_delinquency.bucket",
    "OVERDUE_AMOUNT": "current_account_delinquency.overdue_amount_paise",
    "TOTAL_OUTSTANDING": "ledger balance: total outstanding",
    "DUE_DATE": "current_account_delinquency.oldest_due_date / bill.payment_due_date",
    "MINIMUM_DUE": "bill.minimum_amount_due_paise (latest statement)",
    "LAST_PAYMENT_DATE": "account.last_payment_date",
    "LAST_PAYMENT_AMOUNT": "account.last_payment_paise",
    "PTP_DATE": "collection_action.ptp_date (latest PTP)",
    "PTP_AMOUNT": "collection_action.ptp_amount_paise (latest PTP)",
    "PTP_STATUS": "derived: open / kept / broken from repayments since the promise",
    "LAST_CALL_DATE": "cv_call_attempt.started_at (latest)",
    "LAST_CALL_DISPOSITION": "cv_call_attempt.disposition (latest)",
    "PREFERRED_LANGUAGE": "not mapped in this CMS — bank default en-IN applies",
}
REQUIRED_IDENTITY_FIELDS = ["CUSTOMER_NAME", "MOBILE_MASKED"]
REQUIRED_ACCOUNT_FIELDS = ["ACCOUNT_NUMBER"]
#: Sensitive mapped fields that bank policy does not allow agents to read.
SENSITIVE_FIELDS = {"FULL_MOBILE", "DOB", "PAN", "CARD_NUMBER"}

# ---------------------------------------------------------------------------
# Action catalogue -> the agent tools each action unlocks
# ---------------------------------------------------------------------------
ACTIONS = {
    "FETCH_DUES": {"label": "Fetch account/dues", "tools": ["get_account_overview", "answer_customer_query"],
                   "write": False, "approval": None},
    "FETCH_PAYMENTS": {"label": "Fetch payment history/status", "tools": ["answer_customer_query"],
                       "write": False, "approval": None},
    "RECORD_PTP": {"label": "Record promise-to-pay (PTP)", "tools": ["record_promise_to_pay"],
                   "write": True, "approval": None},
    "SCHEDULE_CALLBACK": {"label": "Schedule callback", "tools": ["schedule_callback"],
                          "write": True, "approval": None},
    "GENERATE_PAYMENT_LINK": {"label": "Generate payment link", "tools": ["send_payment_link"],
                              "write": True, "approval": None},
    "SEND_PAYMENT_LINK": {"label": "Send payment link", "tools": ["send_payment_link"],
                          "write": True, "approval": None, "channel": "SMS (bank-approved)"},
    "CREATE_CASE": {"label": "Create dispute/service case", "tools": ["log_complaint_or_dispute"],
                    "write": True, "approval": "Case is reviewed by the owning team"},
    "ESCALATE": {"label": "Create human follow-up / escalate", "tools": ["escalate_to_human_agent"],
                 "write": True, "approval": None},
}
#: Always on: care signals are a mandatory guardrail, not a bank choice.
ALWAYS_TOOLS = ["flag_customer_vulnerability"]

# ---------------------------------------------------------------------------
# Guardrails
# ---------------------------------------------------------------------------
POLICY_PROFILES = {"RBI_FPC_COLLECTIONS": "RBI Fair Practices Code — collections (bank default)"}
PROHIBITED_RULES = [
    "No threats, abuse or intimidation of any kind",
    "No harassment: no calls outside permitted hours, no contacting third parties about the debt",
    "No misleading claims about legal action, bureau impact or consequences",
    "No disclosure of account details before verification",
    "No settlement, waiver or concession that policy has not approved",
]
ESCALATION_TRIGGERS = {
    "CUSTOMER_REQUESTS_HUMAN": "Customer requests human",
    "DISPUTE_OR_COMPLAINT": "Dispute or complaint",
    "VERIFICATION_FAILED": "Verification cannot be completed",
    "HARDSHIP_OR_VULNERABILITY": "Hardship or vulnerability flag",
    "REPEATED_ACTION_FAILURE": "Repeated action failure",
    "CANNOT_RESOLVE": "Agent cannot resolve query",
}
MANDATORY_TRIGGERS = ["CUSTOMER_REQUESTS_HUMAN", "DISPUTE_OR_COMPLAINT", "HARDSHIP_OR_VULNERABILITY"]
ESCALATION_DESTINATIONS = {"COLLECTIONS_FOLLOW_UP": "Collections human follow-up queue",
                           "SERVICE_CASE_QUEUE": "Service case queue"}
LOW_CONFIDENCE_FALLBACKS = {"CLARIFY": "Ask a clarifying question",
                            "HUMAN_FOLLOW_UP": "Create human follow-up",
                            "END_AND_FLAG": "End politely and flag for review"}
ACTION_FAILURE_FALLBACKS = {"RETRY": "Retry within platform limits",
                            "FOLLOW_UP": "Create follow-up",
                            "END_AND_FLAG": "End politely and flag"}

TEST_SCENARIOS = {
    "WILLING_TO_PAY": "Willing to pay",
    "ALREADY_PAID": "Already paid",
    "UNABLE_TO_PAY": "Unable to pay",
    "DISPUTES_DUES": "Disputes dues",
    "REQUESTS_CALLBACK": "Requests callback",
    "REQUESTS_HUMAN": "Requests human",
    "WRONG_PARTY": "Wrong party",
    "NO_RESPONSE": "No response",
}

# ---------------------------------------------------------------------------
# Campaigns
# ---------------------------------------------------------------------------
WEEKDAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
DELAY_OPTIONS = {"4H": 240, "12H": 720, "24H": 1440, "48H": 2880}
UNIT_MINUTES = {"MINUTES": 1, "HOURS": 60, "DAYS": 1440}

DISPOSITIONS = {
    "NO_ANSWER": {"label": "No answer", "actions": ["RETRY", "STOP"], "delay": True},
    "BUSY": {"label": "Busy", "actions": ["RETRY", "STOP"], "delay": True},
    "UNREACHABLE": {"label": "Switched off / Not reachable", "actions": ["RETRY", "STOP"], "delay": True},
    "REJECTED": {"label": "Call rejected", "actions": ["RETRY", "STOP"], "delay": True},
    "WRONG_NUMBER": {"label": "Wrong number / Invalid number",
                     "actions": ["SUPPRESS_NUMBER", "CONTACT_DATA_FOLLOW_UP"], "delay": False},
    "NOT_VERIFIED": {"label": "Customer not verified",
                     "actions": ["RETRY_LATER", "HUMAN_FOLLOW_UP"], "delay": True},
    "CLAIMS_PAID": {"label": "Customer says already paid",
                    "actions": ["VERIFY_PAYMENT", "FOLLOW_UP"], "delay": False},
    "PAYMENT_CONFIRMED": {"label": "Payment confirmed in CMS", "actions": ["STOP_CUSTOMER"], "delay": False},
    "PTP_RECORDED": {"label": "PTP recorded", "actions": ["STOP_AND_TRACK_PTP"], "delay": False},
    "DISPUTE_RAISED": {"label": "Dispute / complaint raised", "actions": ["CASE_AND_STOP"], "delay": False},
    "CALLBACK_REQUESTED": {"label": "Customer requests callback", "actions": ["SCHEDULE_CALLBACK"], "delay": False},
    "HUMAN_REQUESTED": {"label": "Customer requests human", "actions": ["HUMAN_FOLLOW_UP", "TRANSFER"], "delay": False},
    "UNABLE_OR_REFUSES": {"label": "Customer unable or refuses to pay",
                          "actions": ["END", "RETRY_LATER", "HUMAN_FOLLOW_UP"], "delay": True},
    "TECHNICAL_FAILURE": {"label": "Technical call failure",
                          "actions": ["PLATFORM_RETRY", "MARK_FAILED"], "delay": False},
}
NEXT_ACTIONS = {
    "RETRY": "Retry",
    "STOP": "Stop for this campaign",
    "SUPPRESS_NUMBER": "Suppress number",
    "CONTACT_DATA_FOLLOW_UP": "Create contact-data follow-up",
    "RETRY_LATER": "Retry later",
    "HUMAN_FOLLOW_UP": "Create human follow-up",
    "VERIFY_PAYMENT": "Verify payment in CMS",
    "FOLLOW_UP": "Create follow-up",
    "STOP_CUSTOMER": "Stop campaign calls for customer",
    "STOP_AND_TRACK_PTP": "Stop campaign calls and track PTP",
    "CASE_AND_STOP": "Create case and stop calls pending handling",
    "SCHEDULE_CALLBACK": "Schedule callback",
    "TRANSFER": "Transfer if supported",
    "END": "End call",
    "PLATFORM_RETRY": "Platform-managed technical retry",
    "MARK_FAILED": "Mark failed",
}
#: Dispositions reached only after a live conversation with the right party.
RIGHT_PARTY_DISPOSITIONS = {"CLAIMS_PAID", "PAYMENT_CONFIRMED", "PTP_RECORDED", "DISPUTE_RAISED",
                            "CALLBACK_REQUESTED", "HUMAN_REQUESTED", "UNABLE_OR_REFUSES"}


def default_retry_table() -> dict[str, dict]:
    rows = {}
    for code, d in DISPOSITIONS.items():
        action = d["actions"][0]
        rows[code] = {"action": action, "delay": "24H" if d["delay"] else None,
                      "custom_value": None, "custom_unit": None}
    rows["UNABLE_OR_REFUSES"]["action"] = "RETRY_LATER"
    rows["UNABLE_OR_REFUSES"]["delay"] = "48H"
    rows["NOT_VERIFIED"]["delay"] = "24H"
    return rows


AUDIENCE_FIELDS = {
    "PRODUCT": {"label": "Loan product", "type": "enum", "ops": ["IS", "IS_NOT"]},
    "ACCOUNT_STATUS": {"label": "Account status", "type": "enum", "ops": ["IS", "IS_NOT"],
                       "values": ["NEW", "ACTIVE", "SOFT_BLOCK", "HARD_BLOCK", "DORMANT", "DORMANT_CLOSED",
                                  "USER_PRE_CLOSED", "USER_CLOSED", "FRAUD_CLOSED", "WRITE_OFF_CLOSED"]},
    "DPD": {"label": "DPD", "type": "number", "ops": ["EQ", "GT", "LT", "BETWEEN"]},
    "BUCKET": {"label": "Delinquency bucket", "type": "multi", "ops": ["IN"],
               "values": ["BUCKET_1_29", "BUCKET_30_59", "BUCKET_60_89", "BUCKET_90_119",
                          "BUCKET_120_149", "BUCKET_150_179", "BUCKET_180_209", "BUCKET_ABOVE_209"]},
    "OVERDUE_AMOUNT": {"label": "Overdue amount", "type": "amount", "ops": ["EQ", "GT", "LT", "BETWEEN"]},
    "TOTAL_OUTSTANDING": {"label": "Total outstanding", "type": "amount", "ops": ["EQ", "GT", "LT", "BETWEEN"]},
    "DUE_DATE": {"label": "Due date", "type": "date", "ops": ["ON", "BEFORE", "AFTER", "BETWEEN"]},
    "PTP_STATUS": {"label": "Previous PTP status", "type": "enum", "ops": ["IS", "IS_NOT"],
                   "values": ["NO_PTP", "ACTIVE", "KEPT", "BROKEN"]},
    "LAST_DISPOSITION": {"label": "Previous call disposition", "type": "multi", "ops": ["IN", "NOT_IN"],
                         "values": list(DISPOSITIONS)},
    "LANGUAGE": {"label": "Preferred language", "type": "multi", "ops": ["IN"], "values": list(LANGUAGES)},
    "STATE": {"label": "State/region", "type": "multi", "ops": ["IN"]},
}
OPERATOR_LABELS = {"IS": "Is", "IS_NOT": "Is not", "EQ": "Equals", "GT": "Greater than",
                   "LT": "Less than", "BETWEEN": "Between", "IN": "Is any of", "NOT_IN": "Is none of",
                   "ON": "On", "BEFORE": "Before", "AFTER": "After"}

MANDATORY_EXCLUSIONS = {
    "CLOSED_OR_INELIGIBLE": "Closed or ineligible account",
    "NO_OVERDUE": "Confirmed payment / zero overdue",
    "CONTACT_RESTRICTED": "Legal, regulatory or bank contact restriction",
    "INVALID_NUMBER": "Invalid or suppressed contact number",
    "OPEN_DISPUTE": "Open complaint or dispute",
    "DUPLICATE": "Duplicate record within the audience",
}

MANDATORY_STOPS = [
    ("Confirmed payment / no overdue", "Suppress further collection calls after CMS verification"),
    ("Account closed or ineligible", "Exclude or stop campaign calls"),
    ("Legal/regulatory/bank restriction", "Suppress contact according to the bank policy engine"),
    ("Wrong/invalid number", "Suppress the invalid number; corrected CMS data is considered later"),
    ("Maximum campaign attempts reached", "Stop further attempts for that customer in this campaign"),
]

SORT_FIELDS = {"DPD": "DPD", "OVERDUE_AMOUNT": "Overdue amount", "DUE_DATE": "Due date",
               "PTP_STATUS": "Previous PTP status"}
TIE_BREAKERS = {"OLDEST_DUE_DATE": "Oldest due date", "HIGHEST_OVERDUE": "Highest overdue amount",
                "OLDEST_ACCOUNT": "Oldest account"}

# ---------------------------------------------------------------------------
# Central bank policy (Part C). Campaigns can be stricter, never looser.
# ---------------------------------------------------------------------------
POLICY_LIMITS = {
    "timezone": "Asia/Kolkata",
    "calling_hours": ("08:00", "19:00"),          # RBI recovery-agent guidance
    "permitted_days": ["MON", "TUE", "WED", "THU", "FRI", "SAT"],   # Sunday off by bank policy
    "max_attempts_campaign": 6,
    "max_attempts_day": 2,
    "max_calls_per_day": 5000,
    "max_concurrent_calls": 20,
    "max_callback_horizon_days": 7,
    #: Applied block codes whose category stops collection contact.
    "restrictive_block_categories": ["FRAUD", "CLOSURE"],
}
APPROVED_TIMEZONES = {"Asia/Kolkata": "India Standard Time (IST)"}

HOLIDAY_CALENDARS = {
    "IN_NATIONAL": ("Indian national & bank holidays", {
        date(2026, 1, 26), date(2026, 3, 4), date(2026, 4, 3), date(2026, 5, 1),
        date(2026, 8, 15), date(2026, 10, 2), date(2026, 10, 20), date(2026, 11, 9),
        date(2026, 12, 25),
        date(2027, 1, 26), date(2027, 3, 22), date(2027, 3, 26), date(2027, 5, 1),
        date(2027, 8, 15), date(2027, 10, 2), date(2027, 10, 29), date(2027, 12, 25),
    }),
}


def label_map(d: dict) -> list[dict]:
    """{code: label} or {code: {"label": ...}} -> [{"code", "label"}]."""
    out = []
    for code, v in d.items():
        out.append({"code": code, "label": v["label"] if isinstance(v, dict) else v})
    return out
