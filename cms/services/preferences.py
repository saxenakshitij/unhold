"""The customer's preferred language for calls and chats.

The preference belongs to the person, so setting it updates every product they
hold under the same customer relationship.
"""
from __future__ import annotations

import re
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.core.errors import NotFound, ValidationFailed
from cms.domain import languages
from cms.models import Account, Customer, VoiceSession, VoiceTurn

_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")


def detect_session_language(turns: list[VoiceTurn]) -> str | None:
    """Return the dominant language of a call across customer turns (and post-greeting
    agent turns when customer STT uses an ambiguous script like Devanagari for Punjabi)."""
    cust_counts: Counter[str] = Counter()
    cust_last: dict[str, int] = {}
    agent_counts: Counter[str] = Counter()
    agent_last: dict[str, int] = {}
    seen_customer = False

    for idx, t in enumerate(turns):
        spk = (t.speaker or "").upper()
        text = (t.text or "").strip()
        if not text:
            continue
        code = languages.detect(text)
        if not code and len(_LATIN_WORD.findall(text)) >= 2:
            code = "en"
        if not code:
            continue
        if spk == "CUSTOMER":
            seen_customer = True
            cust_counts[code] += 1
            cust_last[code] = idx
        elif spk == "AGENT" and seen_customer:
            # Post-greeting agent replies reflect the actual language the conversation
            # settled into (and Gemini output transcription often uses native Gurmukhi/
            # Tamil/etc. even when input STT falls back to Devanagari).
            agent_counts[code] += 1
            agent_last[code] = idx

    # If post-greeting agent turns clearly used a distinct regional language (e.g. Punjabi
    # Gurmukhi 'pa') while customer STT fell back to generic Devanagari ('hi'), prefer it.
    distinct_regional = {"pa", "mr", "bgc", "bn", "ta", "te", "kn"}
    if agent_counts:
        top_agent = max(agent_counts.keys(), key=lambda c: (agent_counts[c], agent_last[c]))
        if top_agent in distinct_regional:
            top_cust = (
                max(cust_counts.keys(), key=lambda c: (cust_counts[c], cust_last[c]))
                if cust_counts else None
            )
            if top_cust in (None, "hi", "hinglish", "en"):
                return top_agent

    if cust_counts:
        return max(cust_counts.keys(), key=lambda c: (cust_counts[c], cust_last[c]))
    if agent_counts:
        return max(agent_counts.keys(), key=lambda c: (agent_counts[c], agent_last[c]))
    return None


class PreferenceService:
    def __init__(self, session: Session):
        self.session = session

    def _customer(self, account_id: str) -> Customer:
        account = self.session.get(Account, account_id)
        customer = self.session.get(Customer, account.customer_id) if account else None
        if not customer:
            raise NotFound("account not found", details={"account_id": account_id})
        return customer

    def language(self, account_id: str) -> dict:
        customer = self._customer(account_id)
        code = languages.normalise(customer.customer_preferred_language)
        lang = languages.get(code)
        return {"account_id": account_id, "language": lang.code, "label": lang.label,
                "native": lang.native, "is_default": code is None}

    def preferred_code(self, account_id: str) -> str | None:
        account = self.session.get(Account, account_id)
        customer = self.session.get(Customer, account.customer_id) if account else None
        return languages.normalise(customer.customer_preferred_language) if customer else None

    def set_language(self, account_id: str, language: str, *, actor: str) -> dict:
        code = languages.normalise(language)
        if not code:
            raise ValidationFailed("That language is not supported",
                                   code="UNSUPPORTED_LANGUAGE",
                                   details={"supported": list(languages.LANGUAGES)})
        customer = self._customer(account_id)
        for c in self.session.scalars(select(Customer).where(
                Customer.relationship_id == customer.relationship_id)):
            c.customer_preferred_language = code
        from cms.services.ledger import record_operation

        record_operation(self.session, "LANGUAGE_PREFERENCE", actor=actor,
                         account_id=account_id, payload={"language": code},
                         result={"customer_id": customer.customer_id})
        self.session.flush()
        return self.language(account_id)

    def update_from_session_majority(self, customer_id: str) -> str | None:
        """Recompute and persist the customer's preferred language from the majority
        of all their recorded sessions (breaking ties in favour of the most recent session)."""
        self.session.flush()
        customer = self.session.get(Customer, customer_id)
        if not customer:
            return None
        rel_customers = list(self.session.scalars(
            select(Customer).where(Customer.relationship_id == customer.relationship_id)
        ))
        cust_ids = [c.customer_id for c in rel_customers]
        if not cust_ids:
            return None
        # A language the customer asked for (set by staff or by the agent on
        # request) is never overridden by what recent calls happened to be in.
        from cms.models import Operation

        account_ids = select(Account.account_id).where(Account.customer_id.in_(cust_ids))
        if self.session.scalar(select(Operation.operation_id).where(
                Operation.operation_type == "LANGUAGE_PREFERENCE",
                Operation.account_id.in_(account_ids)).limit(1)):
            return languages.normalise(customer.customer_preferred_language)
        sessions = list(self.session.scalars(
            select(VoiceSession)
            .where(
                VoiceSession.customer_id.in_(cust_ids),
                VoiceSession.language.is_not(None),
            )
            .order_by(VoiceSession.started_at.asc())
        ))
        counts: Counter[str] = Counter()
        last_idx: dict[str, int] = {}
        for idx, vs in enumerate(sessions):
            code = languages.normalise(vs.language)
            if code:
                counts[code] += 1
                last_idx[code] = idx
        if not counts:
            return None
        winner = max(counts.keys(), key=lambda c: (counts[c], last_idx[c]))
        for c in rel_customers:
            c.customer_preferred_language = winner
        self.session.flush()
        return winner
