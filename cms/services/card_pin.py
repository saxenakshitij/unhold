"""Card PIN: set, change, and the support-desk reset.

Only a salted PBKDF2 hash is stored. The PIN itself is never logged, returned
or put in an operation payload. Three wrong "current PIN" entries lock changes
until support resets it, which clears the PIN so the customer sets a new one.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime
from itertools import pairwise

from sqlalchemy.orm import Session

from cms.core.errors import Conflict, NotFound, ValidationFailed
from cms.models import Card, CardPin

PIN_LENGTH = 4
MAX_ATTEMPTS = 3
_ITERATIONS = 200_000


def _hash(pin: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt),
                               _ITERATIONS).hex()


def weak_reason(pin: str) -> str | None:
    """Why a PIN is too easy to guess, or None."""
    if len(pin) != PIN_LENGTH or not pin.isdigit():
        return f"Use exactly {PIN_LENGTH} digits."
    if len(set(pin)) == 1:
        return "Don't use the same digit four times."
    steps = {int(b) - int(a) for a, b in pairwise(pin)}
    if steps in ({1}, {-1}):
        return "Don't use digits in a row, like 1234 or 4321."
    return None


class CardPinService:
    def __init__(self, session: Session):
        self.session = session

    def _card(self, card_id: str) -> Card:
        card = self.session.get(Card, card_id)
        if not card:
            raise NotFound("card not found", details={"card_id": card_id})
        return card

    def status(self, card_id: str) -> dict:
        row = self.session.get(CardPin, card_id)
        return {"pin_set": row is not None,
                "pin_locked": bool(row and row.locked_at),
                "pin_set_at": row.set_at.isoformat() if row else None}

    def set_pin(self, card_id: str, new_pin: str, *, current_pin: str | None,
                actor: str) -> dict:
        """Set a first PIN, or change it with the current one.

        A wrong current PIN is returned (not raised) so the caller can commit
        the attempt count before refusing; a rollback would erase it.
        """
        card = self._card(card_id)
        if card.card_status in ("PERM_BLOCKED", "EXPIRED"):
            raise Conflict("This card can't be used any more.", code="CARD_NOT_USABLE")
        reason = weak_reason(str(new_pin or ""))
        if reason:
            raise ValidationFailed(reason, code="PIN_TOO_WEAK", details={"field": "pin"})
        row = self.session.get(CardPin, card_id)
        if row:
            if row.locked_at:
                raise Conflict("PIN changes are locked after too many wrong tries. "
                               "Call support to reset your PIN.", code="PIN_LOCKED")
            if not current_pin:
                raise ValidationFailed("Enter your current PIN.", code="CURRENT_PIN_REQUIRED",
                                       details={"field": "current_pin"})
            if not hmac.compare_digest(row.pin_hash, _hash(str(current_pin), row.salt)):
                row.failed_attempts += 1
                left = max(MAX_ATTEMPTS - row.failed_attempts, 0)
                if not left:
                    row.locked_at = datetime.now(UTC)
                self.session.flush()
                return {"changed": False,
                        "code": "PIN_LOCKED" if not left else "WRONG_PIN",
                        "message": ("Your current PIN is wrong. "
                                    + (f"{left} tries left." if left else
                                       "PIN changes are now locked. Call support to reset it.")),
                        "attempts_left": left}
            if hmac.compare_digest(row.pin_hash, _hash(new_pin, row.salt)):
                raise ValidationFailed("Choose a PIN different from your current one.",
                                       code="PIN_UNCHANGED", details={"field": "pin"})
        salt = secrets.token_hex(16)
        now = datetime.now(UTC)
        if row:
            row.pin_hash, row.salt, row.set_at, row.set_by = _hash(new_pin, salt), salt, now, actor
            row.failed_attempts = 0
        else:
            self.session.add(CardPin(card_id=card_id, pin_hash=_hash(new_pin, salt), salt=salt,
                                     set_at=now, set_by=actor, failed_attempts=0))
        self.session.flush()
        return {"changed": True, "first_time": row is None}

    def reset(self, card_id: str, *, actor: str) -> dict:
        """Support-desk reset: clear the PIN so the customer can set a new one."""
        self._card(card_id)
        row = self.session.get(CardPin, card_id)
        if row:
            self.session.delete(row)
            self.session.flush()
        return {"card_id": card_id, "reset": row is not None, "by": actor}
