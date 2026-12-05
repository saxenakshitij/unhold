"""PII masking: formats, nesting, logs and exceptions."""
from __future__ import annotations

import logging
from datetime import date

import pytest

from cms.core.pii import install_log_masking, mask_json, mask_text


@pytest.mark.parametrize("raw", [
    "4111 1111 1111 1111", "4111-1111-1111-1111", "4111111111111111",
    "my card is 4111 1111 1111 1111 please",
])
def test_card_numbers_keep_only_the_last_four(raw):
    out = mask_text(raw)
    assert "4111 1111" not in out and "41111111" not in out and "4111-1111" not in out
    assert "****1111" in out


@pytest.mark.parametrize("raw", [
    "9876543210", "98765 43210", "98765-43210", "+91 98765 43210", "+919876543210",
    "09876543210", "91-9876543210", "call me on 9876543210 tomorrow",
])
def test_mobile_formats(raw):
    out = mask_text(raw)
    assert "98765" not in out and "9876543210" not in out
    assert "3210" in out


def test_devanagari_digits_are_matched_but_text_is_kept():
    out = mask_text("मेरा नंबर ९८७६५४३२१० है")
    assert "९८७६५" not in out
    assert out.startswith("मेरा नंबर") and out.endswith("है")


@pytest.mark.parametrize("raw", ["123456789", "123456789012", "12345678901234567"])
def test_bank_account_numbers(raw):
    assert raw not in mask_text(f"account {raw}")


def test_email_pan_and_aadhaar():
    assert mask_text("write to priya.sharma@gmail.com") == "write to p***@gmail.com"
    assert "ABCDE1234F" not in mask_text("PAN ABCDE1234F")
    assert "1234 5678 9012" not in mask_text("aadhaar 1234 5678 9012")


@pytest.mark.parametrize("raw", [
    "12/04/1990", "12-04-1990", "12.04.90", "1990-04-12", "12 April 1990",
    "12th of April 1990", "April 12, 1990", "Apr 12 1990", "my dob is 12/04/2015",
    "born on 2012-06-05",
])
def test_birth_dates(raw):
    out = mask_text(raw)
    assert "[DOB]" in out
    assert "1990" not in out and "2015" not in out and "2012" not in out


def test_recent_dates_stay_readable():
    today = date.today()
    text = f"due on {today.day:02d}/{today.month:02d}/{today.year}"
    assert mask_text(text) == text


def test_cms_reference_numbers_and_amounts_are_kept():
    assert mask_text("request 10000000000123 raised") == "request 10000000000123 raised"
    assert mask_text("paid 1,25,000 rupees") == "paid 1,25,000 rupees"
    # A *_paise amount is a number, not an account number.
    assert mask_json({"amount_paise": 123456789012})["amount_paise"] == 123456789012


def test_last_four_digits_alone_are_not_masked():
    assert mask_text("the card ending 4242") == "the card ending 4242"
    assert mask_json({"card_last4": "4242"}) == {"card_last4": "4242"}


def test_nested_json_is_masked_by_pattern_and_by_key():
    out = mask_json({
        "customer": {"mobile": "9876543210", "dob": "1990-04-12", "email": "a@b.com"},
        "history": [{"note": "call 9876543210"}, {"card_number": "4111111111111111"}],
        "ok": True, "n": 5, "none": None,
    })
    assert out["customer"]["mobile"] == "****3210"
    assert out["customer"]["dob"] == "[REDACTED]"
    assert out["customer"]["email"] == "a***@b.com"
    assert out["history"][0]["note"] == "call ******3210"
    assert out["history"][1]["card_number"] == "****1111"
    assert out["ok"] is True and out["n"] == 5 and out["none"] is None


def test_credentials_are_redacted_entirely():
    out = mask_json({"otp": "123456", "pin": "4321", "cvv": "123", "password": "hunter2"})
    assert set(out.values()) == {"[REDACTED]"}


def test_a_dict_under_a_sensitive_key_is_redacted_not_walked():
    assert mask_json({"mobile": {"primary": "9876543210"}}) == {"mobile": "[REDACTED]"}


def test_deeply_nested_input_cannot_run_away():
    value: dict = {}
    cursor = value
    for _ in range(40):
        cursor["x"] = {}
        cursor = cursor["x"]
    mask_json(value)        # must terminate


def test_log_records_and_exceptions_are_masked(caplog):
    install_log_masking()
    install_log_masking()   # idempotent
    log = logging.getLogger("pii-test")
    with caplog.at_level(logging.INFO, logger="pii-test"):
        log.info("card %s mobile %s", "4111 1111 1111 1111", "9876543210")
        try:
            raise ValueError("lookup failed for 9876543210 / a@b.com")
        except ValueError:
            log.exception("boom for %s", "4111111111111111")
    text = caplog.text
    for raw in ("4111 1111", "4111111111111111", "9876543210", "a@b.com"):
        assert raw not in text
    assert "****1111" in text


def test_a_bad_format_string_does_not_break_logging(caplog):
    install_log_masking()
    with caplog.at_level(logging.INFO, logger="pii-test"):
        logging.getLogger("pii-test").info("only one placeholder %s %s", "a")
    assert "only one placeholder" in caplog.text


def test_generated_record_ids_are_never_altered():
    import uuid

    for _ in range(3000):
        for prefix in ("acc", "fee", "sr", "vsn", "tcf"):
            ident = f"{prefix}_{uuid.uuid4().hex[:24]}"
            assert mask_text(ident) == ident
            assert mask_json({"id": ident, "ids": [ident]}) == {"id": ident, "ids": [ident]}


def test_ids_next_to_real_pii_do_not_shield_it():
    out = mask_text("acc_123456789012345678abcd called from 9876543210")
    assert out.startswith("acc_123456789012345678abcd") and "9876543210" not in out
