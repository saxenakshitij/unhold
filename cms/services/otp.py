"""One-time codes that confirm a sensitive change before it is made.

Only the e-mail address change is in scope. The code goes to the registered
mobile (never to the new address, which is unproven), only its keyed hash is
stored, and a challenge is bound to the exact value it confirms. Deliveries are
synthetic and deliberately not written to the communication log, which records
statement e-mails only.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cms.core.config import settings
from cms.core.errors import ApiError, Conflict, NotFound, ValidationFailed
from cms.core.ids import new
from cms.models import Account, Customer, OtpChallenge

PURPOSE_EMAIL_CHANGE = "EMAIL_CHANGE"
CODE_LENGTH = 6
TTL_MINUTES = 10
MAX_ATTEMPTS = 5
MAX_ISSUES_PER_WINDOW = 3
ISSUE_WINDOW_MINUTES = 15

_KEY = (os.getenv("CMS_OTP_SECRET") or settings.actor_secret
        or secrets.token_hex(32)).encode()


def _now() -> datetime:
    return datetime.now(UTC)


def _digest(*parts: str) -> str:
    return hmac.new(_KEY, "|".join(parts).encode(), hashlib.sha256).hexdigest()


def normalise_email(value: str | None) -> str:
    return str(value or "").strip().lower()


def mask_mobile(mobile: str | None) -> str:
    digits = "".join(ch for ch in str(mobile or "") if ch.isdigit())
    return f"******{digits[-4:]}" if len(digits) >= 4 else "registered mobile"


def _new_code() -> str:
    """A fresh 6-digit code. ``CMS_OTP_FIXED_CODE`` pins it, but only in a local or test
    environment (the eval runs and tests use it so a scripted caller can say the code);
    anywhere else the variable is ignored."""
    fixed = os.getenv("CMS_OTP_FIXED_CODE", "")
    if (settings.environment in ("local", "test") and len(fixed) == CODE_LENGTH
            and fixed.isdigit()):
        return fixed
    return f"{secrets.randbelow(10 ** CODE_LENGTH):0{CODE_LENGTH}d}"


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class OtpService:
    def __init__(self, session: Session):
        self.session = session

    def issue_email_change(self, account_id: str, new_email: str,
                           actor: str = "system") -> dict:
        email = normalise_email(new_email)
        if "@" not in email or "." not in email.rsplit("@", 1)[-1] or len(email) > 160:
            raise ValidationFailed("Enter a valid e-mail address", code="BAD_EMAIL",
                                   details={"field": "email"})
        account = self.session.get(Account, account_id)
        if not account:
            raise NotFound("account not found", details={"account_id": account_id})
        customer = self.session.get(Customer, account.customer_id)
        if not customer or not customer.customer_mobile_number:
            raise Conflict("There is no registered mobile to send the code to",
                           code="NO_REGISTERED_MOBILE")
        if normalise_email(customer.customer_email_id) == email:
            raise Conflict("That is already the registered e-mail address",
                           code="EMAIL_UNCHANGED")
        since = _now() - timedelta(minutes=ISSUE_WINDOW_MINUTES)
        recent = self.session.scalar(select(func.count()).select_from(OtpChallenge).where(
            OtpChallenge.account_id == account_id,
            OtpChallenge.purpose == PURPOSE_EMAIL_CHANGE,
            OtpChallenge.created_at >= since)) or 0
        if recent >= MAX_ISSUES_PER_WINDOW:
            raise ApiError("Too many codes sent. Try again in a few minutes.",
                           code="OTP_RATE_LIMITED", status_code=429,
                           details={"retry_after_minutes": ISSUE_WINDOW_MINUTES})
        # A new code replaces any earlier one still waiting.
        for old in self.session.scalars(select(OtpChallenge).where(
                OtpChallenge.account_id == account_id,
                OtpChallenge.purpose == PURPOSE_EMAIL_CHANGE,
                OtpChallenge.status == "PENDING")):
            old.status = "EXPIRED"
        code = _new_code()
        challenge_id = new("otp")
        challenge = OtpChallenge(
            challenge_id=challenge_id, account_id=account_id,
            customer_id=customer.customer_id, purpose=PURPOSE_EMAIL_CHANGE,
            destination_masked=mask_mobile(customer.customer_mobile_number),
            code_hash=_digest(challenge_id, code),
            target_hash=_digest(challenge_id, "target", email),
            expires_at=_now() + timedelta(minutes=TTL_MINUTES),
            max_attempts=MAX_ATTEMPTS, requested_by=actor)
        self.session.add(challenge)
        self.session.flush()
        out = {"challenge_id": challenge_id, "sent_to": challenge.destination_masked,
               "channel": "SMS", "expires_in_seconds": TTL_MINUTES * 60}
        if settings.environment in ("local", "test"):
            out["dev_code"] = code  # no SMS gateway here; never returned elsewhere
        return out

    def _load(self, account_id: str, challenge_id: str | None) -> OtpChallenge:
        challenge = self.session.get(OtpChallenge, str(challenge_id or ""))
        if (not challenge or challenge.account_id != account_id
                or challenge.purpose != PURPOSE_EMAIL_CHANGE):
            raise ValidationFailed("That code is not valid. Send a new one.",
                                   code="OTP_INVALID")
        return challenge

    def latest_for_email(self, account_id: str, new_email: str) -> str | None:
        """The newest e-mail-change challenge on this account that was sent for this e-mail.
        A voice specialist answers the caller's code a turn after the code was sent and does not
        see the earlier tool result, so it may not have the id; the code is still required."""
        wanted = normalise_email(new_email)
        found = [c for c in self.session.scalars(select(OtpChallenge).where(
                     OtpChallenge.account_id == account_id,
                     OtpChallenge.purpose == PURPOSE_EMAIL_CHANGE)
                     .order_by(OtpChallenge.created_at.desc()))
                 if hmac.compare_digest(c.target_hash, _digest(c.challenge_id, "target", wanted))]
        # a code sent again replaces the older one, so prefer one still waiting or confirmed
        live = [c for c in found if c.status in ("PENDING", "VERIFIED")]
        chosen = (live or found or [None])[0]
        return chosen.challenge_id if chosen else None

    def resolve(self, account_id: str, challenge_id: str | None, new_email: str) -> str:
        """The challenge to check a spoken code against: the id given when it is one of this
        account's, else the newest sent for this e-mail (an id the model guessed or never had)."""
        known = self.session.get(OtpChallenge, str(challenge_id or ""))
        if (known and known.account_id == account_id
                and known.purpose == PURPOSE_EMAIL_CHANGE):
            return known.challenge_id
        return self.latest_for_email(account_id, new_email) or str(challenge_id or "")

    def _check_open(self, challenge: OtpChallenge, new_email: str) -> None:
        if challenge.status == "USED":
            raise Conflict("That code has already been used. Send a new one.",
                           code="OTP_USED")
        if challenge.status == "LOCKED":
            raise Conflict("Too many wrong codes. Send a new one.", code="OTP_LOCKED")
        if challenge.status == "EXPIRED" or _aware(challenge.expires_at) < _now():
            raise Conflict("That code has expired. Send a new one.", code="OTP_EXPIRED")
        if not hmac.compare_digest(challenge.target_hash, _digest(
                challenge.challenge_id, "target", normalise_email(new_email))):
            raise ValidationFailed(
                "The code was sent for a different e-mail address. Send a new one.",
                code="OTP_MISMATCH")

    def verify_email_change(self, account_id: str, challenge_id: str | None,
                            code: str | None, new_email: str) -> dict:
        """Check the code the customer read back.

        A wrong code is returned, not raised, so the caller can commit the
        attempt count before refusing; otherwise a rollback would erase it and
        the code could be guessed without limit.
        """
        challenge = self._load(account_id, challenge_id)
        if challenge.status == "VERIFIED":
            self._check_open(challenge, new_email)
            return {"verified": True, "challenge_id": challenge.challenge_id}
        self._check_open(challenge, new_email)
        supplied = "".join(ch for ch in str(code or "") if ch.isdigit())
        if not hmac.compare_digest(challenge.code_hash,
                                   _digest(challenge.challenge_id, supplied)):
            challenge.attempts += 1
            left = max(challenge.max_attempts - challenge.attempts, 0)
            if left == 0:
                challenge.status = "LOCKED"
            self.session.flush()
            return {"verified": False, "challenge_id": challenge.challenge_id,
                    "code": "OTP_LOCKED" if left == 0 else "OTP_WRONG_CODE",
                    "message": ("That code is wrong. " + (f"{left} tries left." if left
                                                         else "Send a new one.")),
                    "attempts_left": left}
        challenge.status = "VERIFIED"
        challenge.verified_at = _now()
        self.session.flush()
        return {"verified": True, "challenge_id": challenge.challenge_id}

    def check_email_change(self, account_id: str, challenge_id: str | None,
                           new_email: str) -> OtpChallenge:
        """The checks of ``consume_email_change`` without using the challenge up: what a
        dry run (``ServiceRequestService.validate``, the voice pre-flight and read-back)
        needs, so that only the real request spends the code."""
        if not challenge_id:
            raise ValidationFailed(
                "Changing the e-mail needs the code sent to the registered mobile",
                code="OTP_REQUIRED", details={"field": "otp_challenge_id"})
        challenge = self._load(account_id, challenge_id)
        self._check_open(challenge, new_email)
        if challenge.status != "VERIFIED":
            raise ValidationFailed("The code has not been confirmed yet",
                                   code="OTP_NOT_VERIFIED")
        return challenge

    def consume_email_change(self, account_id: str, challenge_id: str | None,
                             new_email: str, consumer: str | None = None) -> OtpChallenge:
        """Use a verified challenge for the change it was issued for."""
        challenge = self.check_email_change(account_id, challenge_id, new_email)
        challenge.status = "USED"
        challenge.consumed_by = consumer
        self.session.flush()
        return challenge
