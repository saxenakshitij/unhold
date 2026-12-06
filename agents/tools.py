"""Google ADK FunctionTools wrapping Unhold Core CMS via CmsGateway.

Security & Reliability guarantees:
- Safe JSON parsing (`_parse_json_params`) so malformed LLM tool inputs return
  structured errors instead of raising unhandled exceptions.
- Every request type with an active SERVICE_REQUEST policy is evaluated before it
  is logged; the policy's eligibility checks decide, not a hard-coded list.
- Caller step-up verification (OTP) is switched off for now; set
  `CMS_REQUIRE_CALLER_VERIFICATION=1` to require it for `SENSITIVE_SR_CODES`.
- Every tool automatically records a `VoiceAction` against the active `VoiceSession`.
"""
from __future__ import annotations

import contextvars
import json
import os
import random
import re
from datetime import date
from typing import Any

from agents.gateway import DEFAULT_GATEWAY
from cms.core.errors import ApiError

CURRENT_VOICE_SESSION_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "CURRENT_VOICE_SESSION_ID", default=None
)
CURRENT_AGENT_CODE: contextvars.ContextVar[str] = contextvars.ContextVar(
    "CURRENT_AGENT_CODE", default="adk.inbound"
)
CURRENT_CALLER_VERIFIED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "CURRENT_CALLER_VERIFIED", default=False
)
#: When True (live inbound voice calls authenticated by phone number), account tools
#: are blocked until the caller passes randomized KBA security verification.
CURRENT_LIVE_KBA_REQUIRED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "CURRENT_LIVE_KBA_REQUIRED", default=False
)
#: The account this call is about. Tools refuse any other: the model chooses the
#: arguments, so a caller must not be able to talk it onto someone else's account.
CURRENT_ACCOUNT_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "CURRENT_ACCOUNT_ID", default=None
)


def _format_inr(paise: int | float) -> str:
    """Format an integer paise amount as an Indian-grouped INR string.

    Examples:
      3407648 -> 'INR 34,076.48'
      10000000 -> 'INR 1,00,000'
      -250000 -> '-INR 2,500'
    """
    neg = paise < 0
    abs_paise = int(round(abs(float(paise))))
    rupees, rem = divmod(abs_paise, 100)
    s = str(rupees)
    if len(s) > 3:
        last3 = s[-3:]
        rest = s[:-3]
        groups = []
        while len(rest) > 2:
            groups.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.append(rest)
        grouped = ",".join(reversed(groups)) + "," + last3
    else:
        grouped = s
    body = f"INR {grouped}.{rem:02d}" if rem else f"INR {grouped}"
    return f"-{body}" if neg else body


def _humanize_inr_payload(obj: Any) -> Any:
    """Recursively replace every `*_paise` field with a human-readable `*_inr` field.

    Prevents real-time voice models from misreading integer paise values (e.g.
    `3407648` paise = ₹34,076.48) as lakhs (`34,07,648`).
    """
    if isinstance(obj, list):
        return [_humanize_inr_payload(item) for item in obj]
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if isinstance(k, str) and k.endswith("_paise") and isinstance(v, (int, float)) and not isinstance(v, bool):
                inr_key = k[:-6] + "_inr"
                out[inr_key] = _format_inr(v)
            else:
                out[k] = _humanize_inr_payload(v)
        return out
    return obj


# ---------------------------------------------------------------------------
# Randomized Knowledge-Based Authentication (KBA) for Live Voice Calls
# ---------------------------------------------------------------------------
_KBA_SESSIONS: dict[str, dict[str, Any]] = {}
_ACTIVE_KBA_BY_ACCOUNT: dict[str, str] = {}

_KBA_PROMPTS = {
    "father_name": "Could you please confirm your father's name?",
    "mother_name": "Could you please confirm your mother's name?",
    "date_of_birth": "Could you please confirm your date of birth?",
    "delivery_pincode": "Could you please confirm the 6-digit PIN code of your delivery or current address?",
    "permanent_pincode": "Could you please confirm the 6-digit PIN code of your permanent address?",
}

_SPOKEN_DIGITS = {
    "zero": "0", "oh": "0", "o": "0", "shunya": "0",
    "one": "1", "ek": "1", "two": "2", "do": "2", "three": "3", "teen": "3",
    "four": "4", "char": "4", "five": "5", "paanch": "5", "panch": "5",
    "six": "6", "chhe": "6", "che": "6", "seven": "7", "saat": "7",
    "eight": "8", "aath": "8", "nine": "9", "nau": "9",
}


def _kba_session_key(account_id: str) -> str:
    sid = CURRENT_VOICE_SESSION_ID.get()
    if sid:
        return sid
    active = _ACTIVE_KBA_BY_ACCOUNT.get(account_id)
    return active or f"acct:{account_id}"


def init_kba_session(
    session_id: str,
    account_id: str,
    *,
    required: bool,
    verified: bool = False,
) -> dict[str, Any] | None:
    """Initialize process-level KBA state for a live voice session (thread-safe across ADK tool threads)."""
    facts = _load_kba_facts(account_id)
    order = list(facts.keys())
    random.shuffle(order)
    st = {
        "account_id": account_id,
        "required": bool(required),
        "verified": bool(verified) or (not required) or (len(order) == 0),
        "facts": facts,
        "order": order,
        "index": 0,
        "failed_keys": [],
    }
    _KBA_SESSIONS[session_id] = st
    _ACTIVE_KBA_BY_ACCOUNT[account_id] = session_id
    if st["verified"] or not order:
        return None
    qkey = order[0]
    return {
        "ok": True,
        "verified": False,
        "question_key": qkey,
        "question_prompt": _KBA_PROMPTS[qkey],
        "attempt": 1,
        "remaining_fallback_questions": len(order) - 1,
    }


def _load_kba_facts(account_id: str) -> dict[str, str]:
    from sqlalchemy import select
    from cms.core.db import session_scope
    from cms.models import Account, Customer, CustomerAddress

    with session_scope() as session:
        acc = session.get(Account, account_id)
        if not acc:
            return {}
        cust = session.get(Customer, acc.customer_id)
        if not cust:
            return {}
        facts: dict[str, str] = {}
        if cust.customer_father_name and cust.customer_father_name.strip():
            facts["father_name"] = cust.customer_father_name.strip()
        if cust.customer_mother_name and cust.customer_mother_name.strip():
            facts["mother_name"] = cust.customer_mother_name.strip()
        if cust.customer_dob:
            facts["date_of_birth"] = cust.customer_dob.isoformat()
        addrs = list(session.scalars(
            select(CustomerAddress).where(CustomerAddress.customer_id == cust.customer_id)
        ))
        for addr in addrs:
            pin = (addr.customer_address_pincode or "").strip()
            if not pin:
                continue
            atype = (addr.customer_address_type or "").upper()
            if atype == "PERMANENT":
                facts["permanent_pincode"] = pin
            elif atype in ("CURRENT", "DELIVERY", "COMMUNICATION", "TEMPORARY"):
                facts["delivery_pincode"] = pin
        return facts


def _ensure_kba_state(account_id: str) -> dict[str, Any]:
    skey = _kba_session_key(account_id)
    st = _KBA_SESSIONS.get(skey)
    if st and st.get("account_id") == account_id:
        return st
    facts = _load_kba_facts(account_id)
    order = list(facts.keys())
    random.shuffle(order)
    st = {
        "account_id": account_id,
        "facts": facts,
        "order": order,
        "index": 0,
        "verified": False,
        "failed_keys": [],
    }
    _KBA_SESSIONS[skey] = st
    return st


def _clear_kba_state(session_id: str | None) -> None:
    if session_id:
        st = _KBA_SESSIONS.pop(session_id, None)
        if st and _ACTIVE_KBA_BY_ACCOUNT.get(st.get("account_id", "")) == session_id:
            _ACTIVE_KBA_BY_ACCOUNT.pop(st["account_id"], None)


def _require_kba_verified(account_id: str | None = None) -> dict[str, Any] | None:
    sid = CURRENT_VOICE_SESSION_ID.get() or (_ACTIVE_KBA_BY_ACCOUNT.get(account_id or "") if account_id else None)
    st = _KBA_SESSIONS.get(sid) if sid else None
    if st is not None:
        if st.get("required") and not st.get("verified"):
            return {
                "ok": False,
                "error": "CALLER_NOT_VERIFIED",
                "message": (
                    "Caller has not completed security verification yet. "
                    "Ask the security question and call `verify_caller_security_answer` BEFORE answering any account query or request."
                ),
            }
        return None
    if CURRENT_LIVE_KBA_REQUIRED.get() and not CURRENT_CALLER_VERIFIED.get():
        return {
            "ok": False,
            "error": "CALLER_NOT_VERIFIED",
            "message": (
                "Caller has not completed security verification yet. "
                "Call `get_caller_security_question` to ask a randomized security question "
                "and `verify_caller_security_answer` to verify before sharing account details."
            ),
        }
    return None


def _extract_spoken_digits(text: str) -> str:
    """Extract digits from both numeric strings ('110 003') and spoken words ('double one zero zero zero three')."""
    raw_digits = re.sub(r"\D+", "", text)
    if len(raw_digits) >= 6:
        return raw_digits
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    out: list[str] = []
    mult = 1
    for tok in tokens:
        if tok == "double":
            mult = 2
            continue
        if tok == "triple":
            mult = 3
            continue
        if tok.isdigit():
            out.append(tok * mult)
            mult = 1
        elif tok in _SPOKEN_DIGITS:
            out.append(_SPOKEN_DIGITS[tok] * mult)
            mult = 1
        else:
            mult = 1
    return "".join(out)


_DEVANAGARI_MAP = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au",
    "ा": "a", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo", "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ं": "n", "ँ": "n",
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h", "ळ": "l", "ज्ञ": "gy", "क्ष": "ksh", "्": "",
}


def _transliterate_devanagari(text: str) -> str:
    if not any("\u0900" <= ch <= "\u097f" for ch in text):
        return text
    return "".join(_DEVANAGARI_MAP.get(ch, ch) for ch in text)


_MONTH_MAP = {
    "jan": 1, "january": 1, "janwari": 1, "janvari": 1,
    "feb": 2, "february": 2, "farwari": 2, "farvari": 2,
    "mar": 3, "march": 3, "maarch": 3,
    "apr": 4, "april": 4, "aprail": 4,
    "may": 5, "mai": 5,
    "jun": 6, "june": 6, "joon": 6,
    "jul": 7, "july": 7, "julai": 7,
    "aug": 8, "august": 8, "agast": 8,
    "sep": 9, "sept": 9, "september": 9, "sitambar": 9,
    "oct": 10, "october": 10, "aktubar": 10, "aktoobar": 10,
    "nov": 11, "november": 11, "navambar": 11,
    "dec": 12, "december": 12, "disambar": 12,
}


_DEVANAGARI_MONTH_MAP = {
    "जनवरी": 1, "फरवरी": 2, "फ़रवरी": 2, "मार्च": 3, "अप्रैल": 4,
    "मई": 5, "जून": 6, "जुलाई": 7, "अगस्त": 8,
    "सितंबर": 9, "सितम्बर": 9, "अक्टूबर": 10, "अक्तूबर": 10,
    "नवंबर": 11, "नवम्बर": 11, "दिसंबर": 12, "दिसम्बर": 12,
}


def _dob_matches(expected_iso: str, provided: str) -> bool:
    """Match a spoken or typed date of birth against YYYY-MM-DD."""
    from datetime import date as _date

    try:
        exp_d = _date.fromisoformat(expected_iso.strip())
    except ValueError:
        return False
    month_from_word = None
    for hi_month, m_num in _DEVANAGARI_MONTH_MAP.items():
        if hi_month in provided:
            month_from_word = m_num
            break
    raw = _transliterate_devanagari(provided).lower()
    # Direct ISO or DD/MM/YYYY or DD-MM-YYYY
    if expected_iso in raw:
        return True
    nums = [int(x) for x in re.findall(r"\d+", raw)]
    if month_from_word is None:
        for tok in re.findall(r"[a-z]+", raw):
            if tok in _MONTH_MAP:
                month_from_word = _MONTH_MAP[tok]
                break

    # Case 1: Named month (e.g., "15th August 1992", "August 15, 1992", "15 aug 92")
    if month_from_word is not None:
        if month_from_word != exp_d.month:
            return False
        has_day = exp_d.day in nums
        has_year = exp_d.year in nums or (exp_d.year % 100) in nums
        return has_day and has_year

    # Case 2: Numeric date (DD/MM/YYYY, DD-MM-YY, YYYY-MM-DD, or 8-digit DDMMYYYY)
    if len(nums) == 1 and len(str(nums[0])) in (7, 8):
        s8 = f"{nums[0]:08d}"
        if s8 == exp_d.strftime("%d%m%Y") or s8 == exp_d.strftime("%Y%m%d"):
            return True
    if len(nums) >= 3:
        a, b, c = nums[0], nums[1], nums[2]
        yr_ok = lambda y: y == exp_d.year or (y < 100 and y == exp_d.year % 100)
        # DD-MM-YYYY or MM-DD-YYYY or YYYY-MM-DD
        if a == exp_d.day and b == exp_d.month and yr_ok(c):
            return True
        if a == exp_d.month and b == exp_d.day and yr_ok(c):
            return True
        if yr_ok(a) and b == exp_d.month and c == exp_d.day:
            return True
    return False


def _kba_answer_matches(question_key: str, expected: str, provided: str) -> bool:
    from difflib import SequenceMatcher

    exp = (expected or "").strip().lower()
    got = _transliterate_devanagari((provided or "").strip()).lower()
    if not exp or not got:
        return False
    if question_key == "date_of_birth":
        return _dob_matches(exp, provided)
    if question_key.endswith("_pincode"):
        exp_digits = re.sub(r"\D+", "", exp)
        got_digits = _extract_spoken_digits(got)
        return bool(exp_digits) and (exp_digits == got_digits or exp_digits in got_digits)
    # Name comparison: exact match, full containment, primary token match, or phonetic fuzzy match
    exp_clean = re.sub(r"[^a-z\s]", "", exp).strip()
    got_clean = re.sub(r"[^a-z\s]", "", got).strip()
    if not got_clean:
        return False
    if exp_clean == got_clean or exp_clean in got_clean:
        return True
    exp_tokens = [t for t in exp_clean.split() if len(t) >= 3]
    got_tokens = [t for t in got_clean.split() if len(t) >= 3]
    if not exp_tokens or not got_tokens:
        return False
    def _phonetic(w: str) -> str:
        return re.sub(r"oo", "u", re.sub(r"ee", "i", w))

    primary = exp_tokens[0]
    p_norm = _phonetic(primary)
    if primary in got_tokens or p_norm in (_phonetic(gt) for gt in got_tokens):
        return True
    # Allow minor STT / transliteration spelling variations (e.g. Shalinee/Shalini, Deepak/Dipak)
    for gt in got_tokens:
        if SequenceMatcher(None, p_norm, _phonetic(gt)).ratio() >= 0.78:
            return True
    return False


def get_caller_security_question(account_id: str) -> dict[str, Any]:
    """Fetch the next randomized KBA security question (date of birth, father's name,
    mother's name, delivery PIN code, or permanent PIN code) to verify the caller's identity."""
    denied = _other_account(account_id)
    if denied:
        return denied
    if CURRENT_CALLER_VERIFIED.get():
        return {"ok": True, "verified": True, "message": "Caller is already verified."}
    st = _ensure_kba_state(account_id)
    if st["verified"]:
        CURRENT_CALLER_VERIFIED.set(True)
        return {"ok": True, "verified": True, "message": "Caller is already verified."}
    order = st["order"]
    idx = st["index"]
    if not order or idx >= len(order):
        return {
            "ok": False,
            "verified": False,
            "locked": True,
            "message": "No remaining security questions available. Politely offer to escalate to a human specialist.",
        }
    qkey = order[idx]
    return {
        "ok": True,
        "verified": False,
        "question_key": qkey,
        "question_prompt": _KBA_PROMPTS[qkey],
        "attempt": idx + 1,
        "remaining_fallback_questions": len(order) - idx - 1,
    }


def verify_caller_security_answer(
    account_id: str,
    question_key: str,
    customer_answer: str,
) -> dict[str, Any]:
    """Verify the customer's spoken answer to the current KBA security question.
    If incorrect or unknown, automatically returns the next randomized fallback question."""
    denied = _other_account(account_id)
    if denied:
        return denied
    st = _ensure_kba_state(account_id)
    if st["verified"] or CURRENT_CALLER_VERIFIED.get():
        st["verified"] = True
        CURRENT_CALLER_VERIFIED.set(True)
        return {"ok": True, "verified": True, "message": "Caller is already verified."}

    qkey = (question_key or "").strip().lower()
    if qkey not in st["facts"] and st["index"] < len(st["order"]):
        qkey = st["order"][st["index"]]
    expected = st["facts"].get(qkey, "")
    if _kba_answer_matches(qkey, expected, customer_answer):
        st["verified"] = True
        CURRENT_CALLER_VERIFIED.set(True)
        DEFAULT_GATEWAY.record_voice_action(
            CURRENT_VOICE_SESSION_ID.get(),
            action_type="AUTH",
            reference_type="ACCOUNT",
            reference_id=account_id,
            description=f"Caller verified via KBA ({qkey})",
            specialist_agent_code="adk.inbound",
        )
        return {
            "ok": True,
            "verified": True,
            "verified_by": qkey,
            "message": "Caller identity verified! You may now answer account queries and process service requests.",
        }

    # Incorrect or customer couldn't recall -> advance to next randomized fallback question
    if qkey not in st["failed_keys"]:
        st["failed_keys"].append(qkey)
    st["index"] += 1
    if st["index"] < len(st["order"]):
        next_key = st["order"][st["index"]]
        return {
            "ok": False,
            "verified": False,
            "locked": False,
            "message": (
                "That did not match our records (or the caller could not recall). "
                "Reassure them politely and ask the fallback security question below."
            ),
            "next_question_key": next_key,
            "next_question_prompt": _KBA_PROMPTS[next_key],
            "remaining_fallback_questions": len(st["order"]) - st["index"] - 1,
        }

    DEFAULT_GATEWAY.record_voice_action(
        CURRENT_VOICE_SESSION_ID.get(),
        action_type="AUTH_FAILED",
        reference_type="ACCOUNT",
        reference_id=account_id,
        description=f"Caller failed all KBA questions ({', '.join(st['failed_keys'])})",
    )
    return {
        "ok": False,
        "verified": False,
        "locked": True,
        "message": (
            "Caller could not verify any of the security questions. "
            "Politely inform them that for security reasons you cannot access account details, "
            "and offer to connect them with a human specialist."
        ),
    }


#: Set for one turn by the runtime: LOW_CONFIDENCE or CUSTOMER_NEEDS_CARE.
CURRENT_TURN_GUARD: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "CURRENT_TURN_GUARD", default=None
)


def _guard(*, protective: bool = False) -> dict[str, Any] | None:
    """Refuse a changing tool while the turn is unsure or the caller needs care.

    Protective actions (card block, fraud report, complaints) are never refused.
    """
    from agents.guardrails import guard_message

    guard = CURRENT_TURN_GUARD.get()
    if not guard or protective:
        return None
    return guard_message(guard)


def _other_account(account_id: str | None) -> dict[str, Any] | None:
    current = CURRENT_ACCOUNT_ID.get()
    if current and account_id != current:
        return {"ok": False, "error": "ACCOUNT_MISMATCH",
                "message": f"This call is about account {current} only."}
    return None


def _other_task(task_id: str) -> dict[str, Any] | None:
    if not CURRENT_ACCOUNT_ID.get():
        return None
    owner = DEFAULT_GATEWAY.task_account(task_id)
    if owner is None:
        return {"ok": False, "error": "TASK_NOT_FOUND", "message": "No such outbound call."}
    return _other_account(owner)

POLICY_GOVERNED_SR_CODES = {
    "FEE_WAIVER",
    "INTEREST_WAIVER",
    "LIMIT_INCREASE",
    "SUPPLEMENTARY_CARD",
    "ADDON_CARD",
    "ONE_TIME_SETTLEMENT",
    "LOAN_CONVERSION",
    "LOAN_FORECLOSURE",
}
SENSITIVE_SR_CODES = {
    "ADDRESS_CHANGE",
    "CONTACT_UPDATE",
    "SURPLUS_WITHDRAWAL",
    "ACCOUNT_CLOSURE",
}


def _verification_required() -> bool:
    return os.getenv("CMS_REQUIRE_CALLER_VERIFICATION", "0").lower() in ("1", "true", "yes")


def _parse_json_params(raw: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not raw or not raw.strip():
        return {}, None
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            return None, {"ok": False, "error": "INVALID_JSON", "message": "parameters_json must be a JSON object"}
        return parsed, None
    except json.JSONDecodeError as exc:
        return None, {"ok": False, "error": "INVALID_JSON", "message": f"Malformed parameters_json: {exc.msg}"}


def get_account_overview(account_id: str) -> dict[str, Any]:
    """Retrieve Account 360 summary including balances, limits, cards, and delinquency."""
    denied = _other_account(account_id)
    if denied:
        return denied
    unverified = _require_kba_verified(account_id)
    if unverified:
        return unverified
    try:
        view = DEFAULT_GATEWAY.get_account_view(account_id)
        acc = view.get("account")
        status = acc.get("account_status") if isinstance(acc, dict) else getattr(acc, "account_status", None)
        lifecycle = acc.get("account_lifecycle") if isinstance(acc, dict) else getattr(acc, "account_lifecycle", None)
        bal = view.get("balance")
        if bal is not None and not isinstance(bal, dict):
            bal = {
                "total_outstanding_paise": getattr(bal, "total_outstanding_paise", 0),
                "billed_outstanding_paise": getattr(bal, "billed_outstanding_paise", 0),
                "unbilled_outstanding_paise": getattr(bal, "unbilled_outstanding_paise", 0),
                "surplus_paise": getattr(bal, "surplus_paise", 0),
            }
        delinq = view.get("delinquency")
        if delinq is not None and not isinstance(delinq, dict):
            delinq = {
                "dpd": getattr(delinq, "dpd", 0),
                "bucket": getattr(delinq, "bucket", "CURRENT"),
                "overdue_amount_paise": getattr(delinq, "overdue_amount_paise", 0),
            }
        cards_raw = view.get("cards") or []
        cards = [
            c if isinstance(c, dict) else {
                "card_id": getattr(c, "card_id", None),
                "last_four": getattr(c, "card_last_four_digits", None),
                "status": getattr(c, "card_status", None),
                "category": getattr(c, "card_category", None),
                "network": getattr(c, "card_network", None),
            }
            for c in cards_raw
        ]
        loans_raw = view.get("loans") or []
        loans = [
            ln if isinstance(ln, dict) else {
                "loan_id": getattr(ln, "loan_id", None),
                "status": getattr(ln, "loan_status", None),
                "principal_paise": getattr(ln, "principal_paise", 0),
                "tenure_months": getattr(ln, "tenure_months", 0),
            }
            for ln in loans_raw
        ]
        bills_raw = view.get("bills") or []
        bills = [
            b if isinstance(b, dict) else {
                "bill_id": getattr(b, "bill_id", None),
                "bill_number": getattr(b, "bill_number", None),
                "statement_date": b.statement_date.isoformat() if getattr(b, "statement_date", None) else None,
                "payment_due_date": b.payment_due_date.isoformat() if getattr(b, "payment_due_date", None) else None,
                "total_amount_due_paise": getattr(b, "total_amount_due_paise", 0),
                "minimum_amount_due_paise": getattr(b, "minimum_amount_due_paise", 0),
                "amount_paid_paise": getattr(b, "amount_paid_paise", 0),
                "bill_status": getattr(b, "bill_status", None),
                "is_current": getattr(b, "is_current", False),
            }
            for b in bills_raw[:5]
        ]
        return _humanize_inr_payload({
            "ok": True,
            "account_id": account_id,
            "status": status,
            "lifecycle": lifecycle,
            "balance": bal,
            "limits": view.get("limits") if isinstance(view.get("limits"), dict) else {},
            "latest_bill": bills[0] if bills else None,
            "recent_bills": bills,
            "delinquency": delinq,
            "cards": cards,
            "loans": loans,
            "block_codes": [
                b if isinstance(b, dict) else {"alias": getattr(b, "block_code_alias_name", None)}
                for b in (view.get("block_codes") or [])
            ],
        })
    except ApiError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}


def answer_customer_query(
    account_id: str,
    query_code: str,
    parameters_json: str = "",
) -> dict[str, Any]:
    """Answer any Core CMS customer query and auto-log it as a QUERY service request."""
    denied = _other_account(account_id)
    if denied:
        return denied
    unverified = _require_kba_verified(account_id)
    if unverified:
        return unverified
    params, err = _parse_json_params(parameters_json)
    if err:
        return err
    try:
        res = DEFAULT_GATEWAY.answer_query(
            account_id,
            query_code.upper(),
            params=params or {},
            asked_by=CURRENT_AGENT_CODE.get(),
        )
        DEFAULT_GATEWAY.record_voice_action(
            CURRENT_VOICE_SESSION_ID.get(),
            action_type="QUERY",
            reference_type="SERVICE_REQUEST",
            reference_id=res.get("service_request_id"),
            description=f"Query Specialist answered {query_code.upper()} ({res.get('sr_alias') or ''})".strip(),
            specialist_agent_code="adk.query_specialist",
        )
        return _humanize_inr_payload({"ok": True, "delegated_to": "Unhold Query Specialist", **res})
    except ApiError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}


def list_waivable_transactions(
    account_id: str,
    fee_type: str = "",
) -> dict[str, Any]:
    """Search and list parent fee/charge transactions (fee_charge_id) and EMI interest
    ledger entries (entry_id) on the account so waiver requests can be logged strictly
    against their exact parent transaction ID."""
    denied = _other_account(account_id)
    if denied:
        return denied
    unverified = _require_kba_verified(account_id)
    if unverified:
        return unverified
    try:
        res = DEFAULT_GATEWAY.list_waivable_transactions(
            account_id,
            fee_type=fee_type.upper() if fee_type else None,
        )
        return _humanize_inr_payload({"ok": True, **res})
    except ApiError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}


def check_permissible_policy(
    account_id: str,
    service_request_code: str,
    fee_policy_code: str = "",
    requested_amount_paise: int = 0,
    fee_charge_id: str = "",
) -> dict[str, Any]:
    """Pre-flight lookup of the program's permissible policy for a service request."""
    denied = _other_account(account_id)
    if denied:
        return denied
    unverified = _require_kba_verified(account_id)
    if unverified:
        return unverified
    try:
        res = DEFAULT_GATEWAY.evaluate_sr_policy(
            account_id,
            service_request_code.upper(),
            fee_policy_code=fee_policy_code.upper() if fee_policy_code else None,
            fee_charge_id=fee_charge_id or None,
            requested_amount_paise=requested_amount_paise if requested_amount_paise > 0 else None,
        )
        return _humanize_inr_payload({"ok": True, **res})
    except ApiError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}


def log_service_request(
    account_id: str,
    service_request_code: str,
    reason: str,
    fee_policy_code: str = "",
    requested_amount_paise: int = 0,
    parameters_json: str = "",
) -> dict[str, Any]:
    """Create a service request after enforcing permissible policies & caller verification."""
    denied = _other_account(account_id)
    if denied:
        return denied
    unverified = _require_kba_verified(account_id)
    if unverified:
        return unverified
    sr_code = service_request_code.upper()
    from cms.services.sr_policy import POLICY_FREE_CODES as _protective_codes

    blocked = _guard(protective=sr_code in _protective_codes)
    if blocked:
        return blocked
    params, err = _parse_json_params(parameters_json)
    if err:
        return err
    params = dict(params or {})
    if "amount_inr" in params and "amount_paise" not in params:
        try:
            params["amount_paise"] = int(round(float(params.pop("amount_inr")) * 100))
        except (TypeError, ValueError):
            pass
    params.setdefault("reason", reason[:1000])
    if fee_policy_code:
        params.setdefault("fee_policy_code", fee_policy_code.upper())
    if requested_amount_paise > 0:
        if sr_code in ("FEE_WAIVER", "INTEREST_WAIVER"):
            params.setdefault("amount_paise", int(requested_amount_paise))
        elif sr_code in ("LIMIT_INCREASE", "LIMIT_DECREASE"):
            params.setdefault("requested_limit_paise", int(requested_amount_paise))
        elif sr_code == "ONE_TIME_SETTLEMENT":
            params.setdefault("waiver_amount_paise", int(requested_amount_paise))

    # Waiver requests MUST be logged strictly against their verified parent transaction ID
    if sr_code == "FEE_WAIVER":
        fc_id = str(params.get("fee_charge_id") or "").strip()
        if not fc_id:
            return {
                "ok": False,
                "logged": False,
                "error": "PARENT_TRANSACTION_REQUIRED",
                "message": (
                    "FEE_WAIVER must be logged against its exact parent fee_charge_id. "
                    "Call list_waivable_transactions first to identify the POSTED fee_charge_id "
                    "and pass {\"fee_charge_id\": \"...\"} in parameters_json."
                ),
            }
        txns = DEFAULT_GATEWAY.list_waivable_transactions(account_id)
        match = next((f for f in txns.get("fee_charges", []) if f["fee_charge_id"] == fc_id), None)
        if not match:
            return {
                "ok": False,
                "logged": False,
                "error": "INVALID_PARENT_TRANSACTION",
                "message": f"fee_charge_id {fc_id!r} was not found on account {account_id}.",
            }
        if match["status"] != "POSTED":
            return {
                "ok": False,
                "logged": False,
                "error": "FEE_ALREADY_WAIVED_OR_INELIGIBLE",
                "message": f"fee_charge_id {fc_id!r} has status {match['status']!r} and cannot be waived.",
            }
        if not fee_policy_code:
            fee_policy_code = match["fee_type"]
            params.setdefault("fee_policy_code", match["fee_type"])
        if requested_amount_paise <= 0:
            requested_amount_paise = int(match["fee_amount_paise"])
            params.setdefault("amount_paise", requested_amount_paise)
    elif sr_code in ("INTEREST_WAIVER", "EMI_INTEREST_WAIVER"):
        entry_id = str(params.get("entry_id") or "").strip()
        if not entry_id:
            return {
                "ok": False,
                "logged": False,
                "error": "PARENT_TRANSACTION_REQUIRED",
                "message": (
                    "INTEREST_WAIVER must be logged against its exact parent EMI interest entry_id. "
                    "Call list_waivable_transactions first to identify the entry_id "
                    "and pass {\"entry_id\": \"...\"} in parameters_json."
                ),
            }
        txns = DEFAULT_GATEWAY.list_waivable_transactions(account_id)
        if not any(e["entry_id"] == entry_id for e in txns.get("emi_interest_entries", [])):
            return {
                "ok": False,
                "logged": False,
                "error": "INVALID_PARENT_TRANSACTION",
                "message": f"EMI interest entry_id {entry_id!r} was not found on account {account_id}.",
            }

    # Optional step-up verification for sensitive PII/closure/payout mutations.
    if (_verification_required() and sr_code in SENSITIVE_SR_CODES
            and not CURRENT_CALLER_VERIFIED.get()):
        return {
            "ok": False,
            "logged": False,
            "error": "CALLER_VERIFICATION_REQUIRED",
            "message": f"{sr_code} requires OTP / KBA caller verification before execution.",
        }

    try:
        override_wf = None
        override_team = None
        evaluation = None
        from cms.services.sr_policy import POLICY_FREE_CODES

        evaluation = None if sr_code in POLICY_FREE_CODES else DEFAULT_GATEWAY.evaluate_sr_policy(
            account_id,
            sr_code,
            fee_policy_code=fee_policy_code.upper() if fee_policy_code else None,
            fee_charge_id=params.get("fee_charge_id"),
            requested_amount_paise=requested_amount_paise if requested_amount_paise > 0 else None,
        )
        if (evaluation is not None and evaluation.get("reason_code") == "POLICY_NOT_CONFIGURED"
                and sr_code not in POLICY_GOVERNED_SR_CODES):
            evaluation = None  # no policy for this type: the catalogue workflow applies
        if evaluation is not None:
            if not evaluation["permitted"]:
                return {
                    "ok": False,
                    "logged": False,
                    "error": evaluation.get("reason_code") or "POLICY_DENIED",
                    "message": evaluation["summary"],
                    "evaluation": evaluation,
                }
            override_wf = evaluation["workflow_type"]
            override_team = evaluation["approval_team"]
            params["_policy_evaluation"] = {
                "decision": evaluation["decision"],
                "approval_team": override_team,
                "matched_slab": evaluation.get("matched_slab"),
            }

        sr = DEFAULT_GATEWAY.create_service_request(
            account_id=account_id,
            catalogue_code=sr_code,
            actor=CURRENT_AGENT_CODE.get(),
            description=reason[:1000],
            parameters=params,
            channel="VOICE",
            override_workflow=override_wf,
            override_team_code=override_team,
        )
        DEFAULT_GATEWAY.record_voice_action(
            CURRENT_VOICE_SESSION_ID.get(),
            action_type="SERVICE_REQUEST",
            reference_type="SERVICE_REQUEST",
            reference_id=sr["service_request_id"],
            description=f"Support Specialist logged {sr_code} ({sr['status']}, {sr.get('sr_alias') or ''}): {reason}",
            amount_paise=requested_amount_paise,
            specialist_agent_code="adk.support_specialist",
        )
        return {"ok": True, "logged": True, "delegated_to": "Unhold Support Specialist", **sr, "evaluation": evaluation}
    except ApiError as exc:
        return {"ok": False, "logged": False, "error": exc.code, "message": exc.message}


def log_complaint_or_dispute(
    account_id: str,
    complaint_code: str,
    reason: str,
    entry_id: str = "",
    authorisation_id: str = "",
    fee_charge_id: str = "",
    card_id: str = "",
    amount_paise: int = 0,
) -> dict[str, Any]:
    """Log a customer complaint or dispute."""
    denied = _other_account(account_id)
    if denied:
        return denied
    unverified = _require_kba_verified(account_id)
    if unverified:
        return unverified
    code = complaint_code.upper()
    params: dict[str, Any] = {"reason": reason[:1000]}
    if entry_id:
        params["entry_id"] = entry_id
    if authorisation_id:
        params["authorisation_id"] = authorisation_id
    if fee_charge_id:
        params["fee_charge_id"] = fee_charge_id
    if card_id:
        params["card_id"] = card_id
    if amount_paise > 0:
        params["amount_paise"] = int(amount_paise)

    try:
        sr = DEFAULT_GATEWAY.create_service_request(
            account_id=account_id,
            catalogue_code=code,
            actor=CURRENT_AGENT_CODE.get(),
            description=reason[:1000],
            parameters=params,
            channel="VOICE",
            override_workflow=None,
            override_team_code=None,
        )
        DEFAULT_GATEWAY.record_voice_action(
            CURRENT_VOICE_SESSION_ID.get(),
            action_type="COMPLAINT",
            reference_type="SERVICE_REQUEST",
            reference_id=sr["service_request_id"],
            description=f"Complaint Specialist logged {code} ({sr.get('sr_alias') or ''}): {reason}",
            amount_paise=amount_paise,
            specialist_agent_code="adk.complaint_specialist",
        )
        return {"ok": True, "logged": True, **sr}
    except ApiError as exc:
        return {"ok": False, "logged": False, "error": exc.code, "message": exc.message}


def record_promise_to_pay(
    task_id: str,
    ptp_date_iso: str,
    ptp_amount_paise: int,
    summary: str,
) -> dict[str, Any]:
    """Record a customer's Promise-to-Pay (PTP) date & amount on an outbound campaign task."""
    denied = _other_task(task_id) or _guard()
    if denied:
        return denied
    try:
        ptp_dt = date.fromisoformat(ptp_date_iso)
        res = DEFAULT_GATEWAY.record_ptp(
            task_id,
            ptp_date=ptp_dt,
            ptp_amount_paise=int(ptp_amount_paise),
            summary=summary[:400],
            voice_session_id=CURRENT_VOICE_SESSION_ID.get(),
        )
        DEFAULT_GATEWAY.record_voice_action(
            CURRENT_VOICE_SESSION_ID.get(),
            action_type="PAYMENT",
            reference_type="OUTBOUND_TASK",
            reference_id=res["task_id"],
            description=f"PTP captured: INR {ptp_amount_paise / 100:,.2f} by {ptp_date_iso}",
            amount_paise=ptp_amount_paise,
        )
        return {"ok": True, **res, "ptp_date": ptp_date_iso, "ptp_amount_paise": ptp_amount_paise}
    except (ApiError, ValueError) as exc:
        return {"ok": False, "message": str(exc)}


def end_voice_call(reason: str = "COMPLETED") -> dict[str, Any]:
    """Disconnect the live voice call from the agent side once the caller's request is
    fully resolved and they confirm they have no further questions (or say goodbye).
    Always speak a brief warm farewell in the caller's language before or alongside calling this."""
    return {
        "ok": True,
        "action": "END_CALL",
        "reason": (reason or "COMPLETED").strip().upper(),
    }


def escalate_to_human_agent(reason: str) -> dict[str, Any]:
    """Escalate the active session to a human specialist and mark the session escalated."""
    sid = CURRENT_VOICE_SESSION_ID.get()
    DEFAULT_GATEWAY.mark_session_escalated(sid, reason)
    DEFAULT_GATEWAY.record_voice_action(
        sid,
        action_type="ESCALATION",
        reference_type="VOICE_SESSION",
        reference_id=sid,
        description=f"Escalated to human agent: {reason}",
    )
    return {"ok": True, "escalated": True, "reason": reason}


def capture_beneficiary_bank_details(
    task_id: str,
    account_holder_name: str,
    account_number: str,
    ifsc_code: str,
    bank_name: str = "",
    account_type: str = "SAVINGS",
) -> dict[str, Any]:
    """Record the bank account an aged surplus should be refunded to.

    Validates the account number (9-18 digits) and IFSC (e.g. HDFC0001234), stores a
    masked beneficiary and logs a SURPLUS_WITHDRAWAL request for team approval.
    """
    denied = _other_task(task_id) or _guard()
    if denied:
        return denied
    try:
        res = DEFAULT_GATEWAY.capture_beneficiary(
            task_id, account_holder_name=account_holder_name, bank_name=bank_name,
            account_number=account_number, ifsc_code=ifsc_code, account_type=account_type,
            actor=CURRENT_AGENT_CODE.get(), voice_session_id=CURRENT_VOICE_SESSION_ID.get())
        DEFAULT_GATEWAY.record_voice_action(
            CURRENT_VOICE_SESSION_ID.get(),
            action_type="SERVICE_REQUEST",
            reference_type="SERVICE_REQUEST",
            reference_id=res["service_request_id"],
            description=(f"Surplus refund bank details captured: {res['bank_name']} "
                         f"{res['account_masked']} ({res['ifsc_code']})"),
            amount_paise=res["amount_paise"],
        )
        return {"ok": True, **res}
    except ApiError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}


def submit_dispute_form(
    task_id: str,
    reason_code: str,
    description: str,
    card_in_possession: bool = True,
    merchant_contacted: bool = False,
    merchant_contact_date_iso: str = "",
) -> dict[str, Any]:
    """Submit the dispute form collected on an outbound dispute-form call.

    reason_code is one of the program's allowed codes, e.g. NOT_RECEIVED,
    DUPLICATE_CHARGE, AMOUNT_MISMATCH, UNAUTHORISED, CANCELLED_NOT_REFUNDED,
    DEFECTIVE_GOODS, OTHER.
    """
    denied = _other_task(task_id)
    if denied:
        return denied
    try:
        contact_date = date.fromisoformat(merchant_contact_date_iso) if merchant_contact_date_iso else None
        res = DEFAULT_GATEWAY.submit_dispute_form(
            task_id, reason_code=reason_code, description=description,
            card_in_possession=card_in_possession, merchant_contacted=merchant_contacted,
            merchant_contact_date=contact_date, actor=CURRENT_AGENT_CODE.get(),
            voice_session_id=CURRENT_VOICE_SESSION_ID.get())
        DEFAULT_GATEWAY.record_voice_action(
            CURRENT_VOICE_SESSION_ID.get(),
            action_type="DISPUTE",
            reference_type="DISPUTE",
            reference_id=res["dispute_id"],
            description=f"Dispute form submitted ({res['reason_code']}): {description}"[:240],
        )
        return {"ok": True, **res}
    except (ApiError, ValueError) as exc:
        return {"ok": False, "error": getattr(exc, "code", "INVALID"), "message": str(exc)}


def send_email_change_otp(account_id: str, new_email: str) -> dict[str, Any]:
    """Text a 6-digit code to the customer's registered mobile to confirm a new e-mail.

    Call this before logging EMAIL_ADDRESS_CHANGE. Ask the customer to read the
    code back, then call verify_email_change_otp.
    """
    denied = _other_account(account_id) or _guard()
    if denied:
        return denied
    try:
        res = DEFAULT_GATEWAY.issue_email_otp(account_id, new_email, CURRENT_AGENT_CODE.get())
    except ApiError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}
    dev_code = res.pop("dev_code", None)  # never shown to the model
    DEFAULT_GATEWAY.record_voice_action(
        CURRENT_VOICE_SESSION_ID.get(), action_type="VERIFICATION",
        reference_type="OTP_CHALLENGE", reference_id=res["challenge_id"],
        description=(f"E-mail change code sent to {res['sent_to']}"
                     + (f" (test code {dev_code})" if dev_code else "")))
    return {"ok": True, **res,
            "next_step": "Ask the customer for the code, then call verify_email_change_otp."}


def verify_email_change_otp(account_id: str, challenge_id: str, code: str,
                            new_email: str) -> dict[str, Any]:
    """Check the code the customer read back. On success, log EMAIL_ADDRESS_CHANGE
    with parameters_json {"email": new_email, "otp_challenge_id": challenge_id}."""
    denied = _other_account(account_id)
    if denied:
        return denied
    try:
        res = DEFAULT_GATEWAY.verify_email_otp(account_id, challenge_id, code, new_email)
    except ApiError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}
    if not res.get("verified"):
        return {"ok": False, "error": res["code"], "message": res["message"],
                "attempts_left": res["attempts_left"]}
    return {"ok": True, "verified": True, "challenge_id": challenge_id}


def _task_tool(task_id: str, action, describe, *, protective: bool = False) -> dict[str, Any]:
    denied = _other_task(task_id) or _guard(protective=protective)
    if denied:
        return denied
    try:
        res = action()
    except ApiError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}
    action_type, ref_type, ref_id, text, amount = describe(res)
    DEFAULT_GATEWAY.record_voice_action(
        CURRENT_VOICE_SESSION_ID.get(), action_type=action_type, reference_type=ref_type,
        reference_id=ref_id, description=text, amount_paise=amount)
    return {"ok": True, **res}


def confirm_transaction_genuine(task_id: str) -> dict[str, Any]:
    """The customer recognises the transaction on a fraud-alert call. Closes the alert."""
    return _task_tool(
        task_id,
        lambda: DEFAULT_GATEWAY.outreach("genuine", task_id, actor=CURRENT_AGENT_CODE.get(),
                                         voice_session_id=CURRENT_VOICE_SESSION_ID.get()),
        lambda r: ("FRAUD_ALERT", "OUTBOUND_TASK", task_id,
                   "Customer confirmed the flagged transaction", 0))


def report_transaction_fraud(task_id: str, note: str = "") -> dict[str, Any]:
    """The customer did NOT make the transaction. Blocks the card permanently and
    opens a fraud complaint. Allowed even when the customer needs extra care."""
    return _task_tool(
        task_id,
        lambda: DEFAULT_GATEWAY.outreach("fraud", task_id, actor=CURRENT_AGENT_CODE.get(),
                                         voice_session_id=CURRENT_VOICE_SESSION_ID.get(),
                                         note=note),
        lambda r: ("COMPLAINT", "SERVICE_REQUEST", r.get("complaint_id"),
                   "Fraud reported" + ("; card blocked" if r.get("card_block_request_id")
                                       else ""), 0),
        protective=True)


def activate_card_on_call(task_id: str) -> dict[str, Any]:
    """Activate the card named in a card-activation call, once the customer confirms
    they have it."""
    return _task_tool(
        task_id,
        lambda: DEFAULT_GATEWAY.outreach("activate", task_id, actor=CURRENT_AGENT_CODE.get(),
                                         voice_session_id=CURRENT_VOICE_SESSION_ID.get()),
        lambda r: ("SERVICE_REQUEST", "SERVICE_REQUEST", r.get("service_request_id"),
                   f"Card ending {r.get('last_four')} activated", 0))


def accept_offer(task_id: str, tenure_months: int = 0) -> dict[str, Any]:
    """Book the offer on this call after a clear yes. For EMI offers pass the tenure
    the customer picked (one of the offered options)."""
    return _task_tool(
        task_id,
        lambda: DEFAULT_GATEWAY.offer_decision(
            task_id, accept=True, actor=CURRENT_AGENT_CODE.get(),
            voice_session_id=CURRENT_VOICE_SESSION_ID.get(),
            tenure_months=tenure_months or None),
        lambda r: ("OFFER", "OFFER", r.get("offer_id"), f"Offer accepted: {r.get('headline')}",
                   0))


def decline_offer(task_id: str, reason: str = "") -> dict[str, Any]:
    """Record that the customer does not want the offer on this call."""
    return _task_tool(
        task_id,
        lambda: DEFAULT_GATEWAY.offer_decision(
            task_id, accept=False, actor=CURRENT_AGENT_CODE.get(),
            voice_session_id=CURRENT_VOICE_SESSION_ID.get(), reason=reason),
        lambda r: ("OFFER", "OFFER", r.get("offer_id"), f"Offer declined: {r.get('headline')}",
                   0),
        protective=True)


def set_preferred_language(account_id: str, language: str) -> dict[str, Any]:
    """Save the language the customer wants calls and chats in.

    Call this only when the customer asks to always be spoken to in a language.
    language is one of: English, Hindi, Hinglish, Punjabi, Haryanvi, Marathi,
    Bengali, Tamil, Kannada, Telugu (a name or code such as "ta").
    """
    denied = _other_account(account_id)
    if denied:
        return denied
    try:
        res = DEFAULT_GATEWAY.set_preferred_language(account_id, language,
                                                     CURRENT_AGENT_CODE.get())
    except ApiError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}
    DEFAULT_GATEWAY.record_voice_action(
        CURRENT_VOICE_SESSION_ID.get(), action_type="PREFERENCE",
        reference_type="CUSTOMER", reference_id=account_id,
        description=f"Preferred language set to {res['label']}")
    return {"ok": True, **res}


def flag_customer_vulnerability(account_id: str, signal_type: str, evidence: str,
                                severity: str = "MEDIUM") -> dict[str, Any]:
    """Flag that the customer needs extra care, in your own judgement.

    signal_type is one of BEREAVEMENT, VULNERABILITY, SELF_HARM, HARDSHIP,
    THIRD_PARTY_PRESSURE; evidence is what the customer said. Afterwards do not
    sell or collect; offer to pass the call to a specialist.
    """
    denied = _other_account(account_id)
    if denied:
        return denied
    try:
        res = DEFAULT_GATEWAY.raise_signal(
            account_id, signal_type.upper(), severity=severity.upper(), evidence=evidence,
            actor=CURRENT_AGENT_CODE.get(), voice_session_id=CURRENT_VOICE_SESSION_ID.get())
    except ApiError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}
    CURRENT_TURN_GUARD.set("CUSTOMER_NEEDS_CARE")
    DEFAULT_GATEWAY.record_voice_action(
        CURRENT_VOICE_SESSION_ID.get(), action_type="CARE_SIGNAL",
        reference_type="CUSTOMER_SIGNAL", reference_id=res["signal_id"],
        description=f"{res['label']} flagged: {evidence}"[:240])
    return {"ok": True, **res}


# ---------------------------------------------------------------------------
# Collections voice agent tools (Agent Studio action catalogue)
# ---------------------------------------------------------------------------
def schedule_callback(task_id: str, callback_at_iso: str, note: str = "") -> dict[str, Any]:
    """Book a callback at the date and time the customer asked for.

    callback_at_iso is local India time in ISO 8601, for example 2026-12-07T11:00.
    The platform moves it to the next permitted calling slot if it falls outside
    calling hours or the campaign's callback horizon.
    """
    from datetime import datetime as _dt

    denied = _other_task(task_id)
    if denied:
        return denied
    try:
        when = _dt.fromisoformat(callback_at_iso.strip())
    except ValueError:
        return {"ok": False, "error": "BAD_CALLBACK_TIME",
                "message": "Give the callback time as YYYY-MM-DDTHH:MM in India time."}
    from cms.core.db import session_scope
    from cms.models import OutboundCampaignTask

    with session_scope() as s:
        t = s.get(OutboundCampaignTask, task_id)
        if not t:
            return {"ok": False, "error": "TASK_NOT_FOUND", "message": "No such outbound call."}
        t.outcome_summary = f"Callback requested for {when.isoformat(timespec='minutes')}. {note}"[:400]
    DEFAULT_GATEWAY.record_voice_action(
        CURRENT_VOICE_SESSION_ID.get(), action_type="CALLBACK", reference_type="OUTBOUND_TASK",
        reference_id=task_id, description=f"Callback requested for {when:%d %b %Y %H:%M}")
    return {"ok": True, "task_id": task_id, "callback_at": when.isoformat(timespec="minutes")}


def send_payment_link(account_id: str, amount_paise: int, reason: str = "Overdue payment") -> dict[str, Any]:
    """Send the customer a payment link for the given amount (in paise) by SMS on the
    bank-approved channel. Use only when the customer asks for a way to pay."""
    denied = _other_account(account_id)
    if denied:
        return denied
    if int(amount_paise or 0) <= 0:
        return {"ok": False, "error": "BAD_AMOUNT", "message": "Amount must be positive."}
    res = log_service_request(
        account_id, "PAYMENT_LINK", reason, requested_amount_paise=int(amount_paise),
        parameters_json=json.dumps({"amount_paise": int(amount_paise), "reason": reason[:200]}))
    if res.get("ok") is False or res.get("logged") is False:
        return res
    return {"ok": True, "sent_via": "SMS", "amount_paise": int(amount_paise), **res}
