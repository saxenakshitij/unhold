"""PII masking for everything the voice stack persists or logs.

Two layers, because neither alone is enough:

* **By key name.** A value under ``dob``, ``card_number``, ``mobile`` and the like
  is masked whatever it looks like.
* **By pattern.** Free text and unknown keys are scanned for card numbers, bank
  account numbers, Indian mobiles, Aadhaar and PAN numbers, e-mail addresses and
  birth-date-looking dates.

Devanagari digits are normalised for matching only; the surviving text keeps its
original characters.

Known limits, deliberately accepted:

* Dates are only masked when they look like a birth date (a year at least
  ``BIRTH_YEAR_GAP`` years back, or a nearby "dob / born" cue). Due dates and
  transaction dates stay readable in transcripts.
* CMS reference numbers (14 digits starting ``1000``, handed out by
  ``cms.core.numbers``) are kept so a transcript can still say "request
  10000000000123". These are bank-issued references, not customer-supplied bank
  account numbers.
* A 9+ digit number typed in free text is treated as an account number, unless an
  identifier-like character (letter, digit or underscore) is glued to it: record ids
  such as ``acc_4829107365ab`` are left alone. Spoken numbers come out of speech-to-text
  with spaces, so a card number glued to letters is not a case we expect.
"""
from __future__ import annotations

import logging
import re
import traceback
from datetime import date
from typing import Any

MASK_DEPTH = 12
BIRTH_YEAR_GAP = 16
REDACTED = "[REDACTED]"

_DEVANAGARI = str.maketrans("०१२३४५६७८९", "0123456789")

#: Values under these keys are masked whatever their content.
SENSITIVE_KEYS = frozenset({
    "dob", "date_of_birth", "birth_date", "customer_dob",
    "card_number", "card_no", "pan", "cvv", "cvc", "pin", "otp", "otp_code", "one_time_code",
    "passcode", "password",
    "secret", "token", "api_key", "authorization",
    "account_number", "account_no", "beneficiary_account_number", "acct_no",
    "mobile", "phone", "mobile_number", "customer_mobile_number",
    "email", "email_id", "customer_email_id",
})

_MONTHS = ("jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|"
           "january|february|march|april|june|july|august|september|october|"
           "november|december")

_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_AADHAAR = re.compile(r"(?<!\d)\d{4}[ \-]?\d{4}[ \-]?\d{4}(?!\d)")
# Digit runs only count when nothing identifier-like is glued to them: a run inside a
# record id such as ``acc_4829107365ab`` is not a card, account or mobile number.
_B = r"(?<![A-Za-z0-9_])"
_E = r"(?![A-Za-z0-9_])"
_AADHAAR = re.compile(_B + r"\d{4}[ \-]?\d{4}[ \-]?\d{4}" + _E)
_CARD = re.compile(_B + r"(?:\d[ \-]?){12,18}\d" + _E)
_MOBILE = re.compile(_B + r"(?:(?:\+|00)?91[ \-]?)?0?[6-9]\d{4}[ \-]?\d{5}" + _E)
_ACCOUNT = re.compile(_B + r"\d{9,18}" + _E)
_DATE_NUMERIC = re.compile(r"(?<!\d)(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})(?!\d)")
_DATE_ISO = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_DATE_DMY_WORDS = re.compile(
    rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{_MONTHS})\.?,?\s+(\d{{4}})(?!\d)",
    re.IGNORECASE)
_DATE_MDY_WORDS = re.compile(
    rf"\b(?:{_MONTHS})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})(?!\d)",
    re.IGNORECASE)
_BIRTH_CUE = re.compile(r"(dob|date of birth|birth|born|janam|janm)", re.IGNORECASE)
_CMS_REFERENCE = re.compile(r"^1000\d{10}$")
# A one-time code the caller speaks: 4 to 8 digits (said as "483920" or "4 8 3 9 2 0") right after
# a cue word. "pin code", "zip code", "IFSC code" and a code glued to letters are not one-time codes.
_OTP_CUE = (r"(?:\botp\b|one[\s\-]?time|pass[\s\-]?code|verification\s+code|security\s+code"
            r"|(?<!pin)(?<!pin )(?<!pin-)(?<!zip )(?<!postal )(?<!ifsc )(?<!promo )(?<!std )"
            r"(?<!area )\bcode\b|ओटीपी|कोड)")
_OTP = re.compile(_OTP_CUE + r"(?:\s+(?:is|was|are|hai|hain|ka|ki|ye|yeh|it's|its|the|my|your|मेरा|आपका|है|हैं|का|यह)){0,3}"
                  r"[\s:=\-,.]*(?P<digits>(?<![A-Za-z0-9_])\d(?:[\s\-]?\d){3,7}(?![A-Za-z0-9_]))",
                  re.IGNORECASE)


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def _last4(text: str) -> str:
    return f"****{_digits(text)[-4:]}"


def _year(raw: str) -> int:
    year = int(raw)
    if year < 100:                       # two-digit years: 70 -> 1970, 05 -> 2005
        year += 2000 if year <= (date.today().year % 100) else 1900
    return year


def _birth_like(year: int, context: str) -> bool:
    if year <= date.today().year - BIRTH_YEAR_GAP:
        return True
    return bool(_BIRTH_CUE.search(context))


def _find_spans(norm: str) -> list[tuple[int, int, str]]:
    """Every (start, end, replacement) in ``norm``; earlier patterns win overlaps."""
    spans: list[tuple[int, int, str]] = []

    def take(pattern: re.Pattern, make, *, check=None) -> None:
        for m in pattern.finditer(norm):
            if check and not check(m):
                continue
            s, e = m.span()
            if any(s < pe and e > ps for ps, pe, _ in spans):
                continue
            spans.append((s, e, make(m)))

    take(_EMAIL, lambda m: f"{m.group(0)[0]}***@{m.group(0).split('@', 1)[1]}")
    take(_PAN, lambda m: "[PAN]")
    take(_OTP, lambda m: norm[m.start():m.start("digits")] + "[OTP]")
    take(_DATE_ISO, lambda m: "[DOB]",
         check=lambda m: _birth_like(int(m.group(1)), norm[max(0, m.start() - 30):m.start()]))
    take(_DATE_NUMERIC, lambda m: "[DOB]",
         check=lambda m: _birth_like(_year(m.group(3)),
                                     norm[max(0, m.start() - 30):m.start()]))
    take(_DATE_DMY_WORDS, lambda m: "[DOB]",
         check=lambda m: _birth_like(int(m.group(2)),
                                     norm[max(0, m.start() - 30):m.start()]))
    take(_DATE_MDY_WORDS, lambda m: "[DOB]",
         check=lambda m: _birth_like(int(m.group(2)),
                                     norm[max(0, m.start() - 30):m.start()]))
    take(_CARD, lambda m: _last4(m.group(0)), check=lambda m: not _CMS_REFERENCE.match(_digits(m.group(0))))
    take(_MOBILE, lambda m: f"******{_digits(m.group(0))[-4:]}")
    take(_AADHAAR, lambda m: "[AADHAAR]")
    take(_ACCOUNT, lambda m: _last4(m.group(0)), check=lambda m: not _CMS_REFERENCE.match(m.group(0)))
    spans.sort()
    return spans


def mask_text(text: Any) -> Any:
    """Mask PII in a string. Non-strings are returned unchanged."""
    if not isinstance(text, str) or not text:
        return text
    norm = text.translate(_DEVANAGARI)
    spans = _find_spans(norm)
    if not spans:
        return text
    out, cursor = [], 0
    for start, end, replacement in spans:
        out.append(text[cursor:start])
        out.append(replacement)
        cursor = end
    out.append(text[cursor:])
    return "".join(out)


#: Keys whose value is a credential or a birth date: never even a partial value.
_REDACT_ENTIRELY = frozenset({
    "dob", "date_of_birth", "birth_date", "customer_dob", "cvv", "cvc", "pin", "otp",
    "otp_code", "one_time_code", "passcode", "password", "secret", "token", "api_key", "authorization"})


def _mask_by_key(key: str, value: Any) -> Any:
    if value is None or value == "":
        return value
    if key in _REDACT_ENTIRELY or not isinstance(value, str):
        return REDACTED
    if "@" in value:
        return mask_text(value)
    digits = _digits(value.translate(_DEVANAGARI))
    return f"****{digits[-4:]}" if len(digits) >= 4 else REDACTED


def mask_json(value: Any, *, _depth: int = 0) -> Any:
    """Return a masked copy of nested dicts / lists / strings.

    Numbers, booleans and ``None`` pass through (a ``*_paise`` amount must not be
    mistaken for an account number); sensitive keys are masked by name.
    """
    if _depth > MASK_DEPTH:
        return REDACTED
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for key, item in value.items():
            if isinstance(key, str) and key.lower() in SENSITIVE_KEYS:
                out[key] = (REDACTED if isinstance(item, (dict, list))
                            else _mask_by_key(key.lower(), item))
            else:
                out[key] = mask_json(item, _depth=_depth + 1)
        return out
    if isinstance(value, (list, tuple, set, frozenset)):
        return [mask_json(item, _depth=_depth + 1) for item in value]
    return value


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
_INSTALLED = False


def install_log_masking() -> None:
    """Mask every log record at creation, whatever logger or handler emits it.

    Wrapping the record factory covers loggers and handlers added later, which a
    handler-level filter would miss. The message, its arguments, the formatted
    exception and the stack text are all masked.
    """
    global _INSTALLED
    if _INSTALLED:
        return
    previous = logging.getLogRecordFactory()

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        if record.name == "uvicorn.access" and isinstance(record.args, tuple):
            # uvicorn's access formatter unpacks record.args, so keep the tuple
            # and mask each value in place (client, method, path, version, status).
            record.args = tuple(mask_text(a) if isinstance(a, str) else a for a in record.args)
            return record
        try:
            message = record.getMessage()
        except Exception:                 # a bad format string must not break logging
            message = str(record.msg)
        record.msg = mask_text(message)
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = "".join(traceback.format_exception(*record.exc_info))
        if record.exc_text:
            record.exc_text = mask_text(record.exc_text)
        if record.stack_info:
            record.stack_info = mask_text(record.stack_info)
        return record

    logging.setLogRecordFactory(factory)
    _INSTALLED = True
