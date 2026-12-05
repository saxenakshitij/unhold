"""One-time codes that confirm a sensitive change before it is made.

Two purposes: confirming an e-mail address change, and signing in to the
consumer app. The code goes to the registered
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
PURPOSE_LOGIN = "APP_LOGIN"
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
        code = f"{secrets.randbelow(10 ** CODE_LENGTH):0{CODE_LENGTH}d}"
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

    def consume_email_change(self, account_id: str, challenge_id: str | None,
                             new_email: str, consumer: str | None = None) -> OtpChallenge:
        """Use a verified challenge for the change it was issued for."""
        if not challenge_id:
            raise ValidationFailed(
                "Changing the e-mail needs the code sent to the registered mobile",
                code="OTP_REQUIRED", details={"field": "otp_challenge_id"})
        challenge = self._load(account_id, challenge_id)
        self._check_open(challenge, new_email)
        if challenge.status != "VERIFIED":
            raise ValidationFailed("The code has not been confirmed yet",
                                   code="OTP_NOT_VERIFIED")
        challenge.status = "USED"
        challenge.consumed_by = consumer
        self.session.flush()
        return challenge

    # -- consumer app sign-in ---------------------------------------------------
    def issue_login(self, customer: Customer, account_id: str, *,
                    reveal_code: bool = False) -> dict:
        """Send a sign-in code to the customer's registered mobile.

        The challenge is bound to the customer, so a code issued for one person
        can never sign in another. ``account_id`` is only the row the challenge
        hangs off; the rate limit is per customer.
        """
        since = _now() - timedelta(minutes=ISSUE_WINDOW_MINUTES)
        recent = self.session.scalar(select(func.count()).select_from(OtpChallenge).where(
            OtpChallenge.customer_id == customer.customer_id,
            OtpChallenge.purpose == PURPOSE_LOGIN,
            OtpChallenge.created_at >= since)) or 0
        if recent >= MAX_ISSUES_PER_WINDOW:
            raise ApiError("Too many codes sent. Try again in a few minutes.",
                           code="OTP_RATE_LIMITED", status_code=429,
                           details={"retry_after_minutes": ISSUE_WINDOW_MINUTES})
        for old in self.session.scalars(select(OtpChallenge).where(
                OtpChallenge.customer_id == customer.customer_id,
                OtpChallenge.purpose == PURPOSE_LOGIN,
                OtpChallenge.status == "PENDING")):
            old.status = "EXPIRED"
        code = f"{secrets.randbelow(10 ** CODE_LENGTH):0{CODE_LENGTH}d}"
        challenge_id = new("otp")
        challenge = OtpChallenge(
            challenge_id=challenge_id, account_id=account_id,
            customer_id=customer.customer_id, purpose=PURPOSE_LOGIN,
            destination_masked=mask_mobile(customer.customer_mobile_number),
            code_hash=_digest(challenge_id, code),
            target_hash=_digest(challenge_id, "login", customer.customer_id),
            expires_at=_now() + timedelta(minutes=TTL_MINUTES),
            max_attempts=MAX_ATTEMPTS, requested_by="consumer-app")
        self.session.add(challenge)
        self.session.flush()
        out = {"challenge_id": challenge_id, "sent_to": challenge.destination_masked,
               "channel": "SMS", "expires_in_seconds": TTL_MINUTES * 60}
        if reveal_code and settings.environment in ("local", "test"):
            out["dev_code"] = code  # demo only: there is no SMS gateway here
        return out

    def verify_login(self, challenge_id: str | None, code: str | None) -> dict:
        """Check a sign-in code and use it up.

        Returns ``{"verified": False, ...}`` for a wrong code instead of raising,
        so the caller can commit the attempt count before refusing.
        """
        challenge = self.session.get(OtpChallenge, str(challenge_id or ""))
        if not challenge or challenge.purpose != PURPOSE_LOGIN:
            raise ValidationFailed("That code is not valid. Send a new one.",
                                   code="OTP_INVALID")
        if not hmac.compare_digest(challenge.target_hash, _digest(
                challenge.challenge_id, "login", challenge.customer_id)):
            raise ValidationFailed("That code is not valid. Send a new one.",
                                   code="OTP_INVALID")
        if challenge.status == "USED":
            raise Conflict("That code has already been used. Send a new one.",
                           code="OTP_USED")
        if challenge.status == "LOCKED":
            raise Conflict("Too many wrong codes. Send a new one.", code="OTP_LOCKED")
        if challenge.status == "EXPIRED" or _aware(challenge.expires_at) < _now():
            raise Conflict("That code has expired. Send a new one.", code="OTP_EXPIRED")
        supplied = "".join(ch for ch in str(code or "") if ch.isdigit())
        if not hmac.compare_digest(challenge.code_hash,
                                   _digest(challenge.challenge_id, supplied)):
            challenge.attempts += 1
            left = max(challenge.max_attempts - challenge.attempts, 0)
            if left == 0:
                challenge.status = "LOCKED"
            self.session.flush()
            return {"verified": False,
                    "code": "OTP_LOCKED" if left == 0 else "OTP_WRONG_CODE",
                    "message": ("That code is wrong. " + (f"{left} tries left." if left
                                                         else "Send a new one.")),
                    "attempts_left": left}
        # A sign-in code is single use: verifying it is consuming it.
        challenge.status = "USED"
        challenge.verified_at = _now()
        challenge.consumed_by = "APP_LOGIN"
        self.session.flush()
        return {"verified": True, "customer_id": challenge.customer_id}
