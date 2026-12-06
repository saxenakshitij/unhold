"""Caller verification for voice sessions.

Method: date of birth **and** either the last four digits of a card on the account or
the last four digits of the registered mobile. Which of the two failed is never
revealed.

Controls (limits in ``cms.core.config.settings``):

* **Attempts.** ``verification_max_attempts`` failures in one session lock it for
  account actions for the rest of the call.
* **Cooldown.** ``verification_cooldown_failures`` denied attempts on the same
  account within ``verification_cooldown_hours`` block voice self-service, whichever
  session they came from.
* **Scope.** Verification belongs to one session and one account; it is checked
  against the account a tool is asked to act on and is never carried to another
  session.
* **Expiry.** A call that resumes after ``verification_resume_minutes`` of silence
  must verify again.

Only the outcome and the method are stored. The DOB and the digits are not written
anywhere, not even masked. The attempt is traced as a ``verify_caller`` tool call with
every argument redacted, which is also what the cooldown counts.

DOB plus last four digits is a *testing* mechanism here. Whether it is adequate
authentication in production is a policy decision for risk and compliance.
"""
from __future__ import annotations

import hmac
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cms.core.config import settings
from cms.core.errors import NotFound
from cms.models import Account, Card, Customer, VoiceSession, VoiceTurn
from cms.models_agent import AgentToolCall
from cms.services.conversation_store import ConversationStore

TOOL_NAME = "verify_caller"
#: ``verification_method`` of a call that was never asked (``CMS_REQUIRE_CALLER_VERIFICATION=0``).
NOT_REQUIRED = "NOT_REQUIRED"


def _utc(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _last4(value: str | None) -> str:
    return re.sub(r"\D", "", value or "")[-4:]


def _name_matches(spoken: str, stored: str | None) -> bool:
    """A name the caller says against the one on file: letters only, case ignored, every spoken
    word must be one of the stored words (so a first name alone is accepted, a wrong one is not)."""
    def words(value: str | None) -> list[str]:
        return [w for w in re.sub(r"[^a-z\s]", " ", (value or "").lower()).split() if len(w) >= 2]

    spoken_words, stored_words = words(spoken), words(stored)
    return bool(spoken_words and stored_words) and all(w in stored_words for w in spoken_words)


def _same(a: str, b: str) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        return None


class VerificationService:
    def __init__(self, session: Session):
        self.session = session
        self.store = ConversationStore(session)

    def _voice_session(self, voice_session_id: str) -> VoiceSession:
        vs = self.session.get(VoiceSession, voice_session_id)
        if not vs:
            raise NotFound("voice session not found",
                           details={"voice_session_id": voice_session_id})
        return vs

    # -- state ----------------------------------------------------------------
    def is_verified(self, voice_session_id: str, account_id: str) -> bool:
        """True only for this session, this account, unlocked, not expired."""
        vs = self._voice_session(voice_session_id)
        return (vs.verified_at is not None and vs.verified_account_id == account_id
                and vs.verification_locked_at is None)

    def mark_not_required(self, voice_session_id: str, *, now: datetime | None = None) -> bool:
        """``CMS_REQUIRE_CALLER_VERIFICATION=0``: nobody is asked to identify themselves, so the
        call counts as verified, for the account it is bound to and no other, by the same
        mechanism a passed check uses (so the checkpoint's gate needs no special case). Returns
        True when it changed the session. A call already verified is left as it is."""
        vs = self._voice_session(voice_session_id)
        if (vs.verified_at is not None and vs.verified_account_id == vs.account_id
                and vs.verification_locked_at is None):
            return False
        vs.verified_at = now or datetime.now(timezone.utc)
        vs.verified_account_id = vs.account_id
        vs.verification_method = NOT_REQUIRED
        vs.verification_locked_at = None
        self.session.flush()
        return True

    def resume(self, voice_session_id: str, *, now: datetime | None = None) -> bool:
        """Called when a dropped call reconnects. Returns True if verification survived."""
        now = now or datetime.now(timezone.utc)
        vs = self._voice_session(voice_session_id)
        if vs.verified_at is None:
            return False
        last_turn = self.session.scalar(
            select(func.max(VoiceTurn.spoken_at)).where(VoiceTurn.session_id == voice_session_id))
        last = max(t for t in (_utc(last_turn), _utc(vs.verified_at), _utc(vs.started_at))
                   if t is not None)
        if now - last > timedelta(minutes=settings.verification_resume_minutes):
            vs.verified_at = vs.verified_account_id = vs.verification_method = None
            self.session.flush()
            return False
        return True

    def _recent_denials(self, account_id: str, now: datetime) -> int:
        since = now - timedelta(hours=settings.verification_cooldown_hours)
        return self.session.scalar(
            select(func.count(AgentToolCall.tool_call_id))
            .join(VoiceSession, VoiceSession.voice_session_id == AgentToolCall.session_id)
            .where(AgentToolCall.tool_name == TOOL_NAME, AgentToolCall.status == "DENIED",
                   AgentToolCall.error_code == "NO_MATCH",
                   VoiceSession.account_id == account_id,
                   AgentToolCall.started_at >= since)) or 0

    # -- the attempt ----------------------------------------------------------
    def attempt(self, voice_session_id: str, account_id: str, *, dob: Any = None,
                card_last4: str | None = None, mobile_last4: str | None = None,
                father_name: str | None = None, agent_code: str = "coordinator", now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(timezone.utc)
        vs = self._voice_session(voice_session_id)

        if vs.account_id and vs.account_id != account_id:
            return self._trace(vs, agent_code, "DENIED", "ACCOUNT_MISMATCH",
                               {"verified": False, "locked": False, "error": "ACCOUNT_MISMATCH"})
        if vs.verification_locked_at is not None:
            return self._trace(vs, agent_code, "DENIED", "LOCKED",
                               {"verified": False, "locked": True, "attempts_left": 0})
        if self._recent_denials(account_id, now) >= settings.verification_cooldown_failures:
            vs.verification_locked_at = now
            return self._trace(vs, agent_code, "DENIED", "COOLDOWN",
                               {"verified": False, "locked": True, "attempts_left": 0,
                                "reason": "COOLDOWN"})

        method = self._match(account_id, dob, card_last4, mobile_last4, father_name)
        if method is None:
            vs.verification_attempts = (vs.verification_attempts or 0) + 1
            left = max(0, settings.verification_max_attempts - vs.verification_attempts)
            locked = left == 0
            if locked:
                vs.verification_locked_at = now
            return self._trace(vs, agent_code, "DENIED", "NO_MATCH",
                               {"verified": False, "locked": locked, "attempts_left": left})

        vs.verified_at, vs.verified_account_id, vs.verification_method = now, account_id, method
        return self._trace(vs, agent_code, "OK", None,
                           {"verified": True, "locked": False, "method": method})

    def _match(self, account_id: str, dob: Any, card_last4: str | None,
               mobile_last4: str | None, father_name: str | None = None) -> str | None:
        """The method that matched, or None. Product decision PD-02: any ONE of the date of birth,
        the father's name or the last four digits of a card (or of the registered mobile) identifies
        the caller. Every detail the caller gave must match; one that does not is a miss. All are
        compared even after a miss, so timing says nothing."""
        account = self.session.get(Account, account_id)
        customer = self.session.get(Customer, account.customer_id) if account else None
        if customer is None:
            return None
        given: dict[str, bool] = {}
        if dob not in (None, ""):
            given["DOB"] = customer.customer_dob is not None and _as_date(dob) == customer.customer_dob
        if father_name and father_name.strip():
            given["FATHER_NAME"] = _name_matches(father_name, customer.customer_father_name)
        if card_last4:
            wanted = _last4(card_last4)
            cards = self.session.scalars(select(Card).where(Card.account_id == account_id))
            given["CARD_LAST4"] = any(_same(wanted, c.card_last_four_digits) for c in cards)
        if mobile_last4:
            given["MOBILE_LAST4"] = _same(_last4(mobile_last4), _last4(customer.customer_mobile_number))
        if given and all(given.values()):
            return "+".join(given)
        return None

    def _trace(self, vs: VoiceSession, agent_code: str, status: str,
               error_code: str | None, outcome: dict[str, Any]) -> dict[str, Any]:
        # The arguments are never passed to the store at all; only the outcome, the
        # method and the time are kept.
        self.store.record_tool_call(
            vs.voice_session_id, agent_code=agent_code, tool_name=TOOL_NAME,
            arguments=None, result=outcome, status=status, error_code=error_code)
        self.session.flush()
        return outcome
