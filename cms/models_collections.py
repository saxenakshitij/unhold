"""Storage for the Collections Voice Agent platform (V1).

Five tables:

* ``cv_agent`` - a reusable collections voice agent (identity, template, products).
* ``cv_agent_version`` - the release unit. Every configuration change is a new
  draft version; a campaign pins one PUBLISHED version and is never changed by a
  later edit.
* ``cv_campaign`` - a calling campaign: audience filters, calling strategy,
  approval and launch state.
* ``cv_campaign_contact`` - one row per customer account in a launched campaign:
  attempts, next eligible time, disposition and why it stopped.
* ``cv_call_attempt`` - one row per dial attempt, simulated or real.
* ``cv_app_call`` - a campaign call rung through to the customer's consumer app: ringing,
  picked up, declined, missed or ended. The conversation itself is the voice session.

Money and promises stay in the CMS: a PTP is recorded on the outbound campaign
task by the agent tool, and payments are read back from the ledger.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import JSON, Boolean, Date, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from cms.core.db import Base
from cms.core.types import UTCDateTime
from cms.models import BigPaise, TimestampMixin


class CvAgent(Base, TimestampMixin):
    __tablename__ = "cv_agent"

    agent_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    #: COLLECTIONS | OFFERS: which platform module owns the agent.
    kind: Mapped[str] = mapped_column(String(16), default="COLLECTIONS", index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500))
    template: Mapped[str] = mapped_column(String(32), nullable=False)
    products: Mapped[list] = mapped_column(JSON, default=list)        # program ids
    objective: Mapped[str] = mapped_column(String(32), nullable=False)
    owner_team: Mapped[str | None] = mapped_column(String(40))
    #: DRAFT | PENDING_APPROVAL | PUBLISHED | ARCHIVED (summary of its versions)
    status: Mapped[str] = mapped_column(String(20), default="DRAFT", index=True)
    published_version_id: Mapped[str | None] = mapped_column(String(40))
    created_by: Mapped[str] = mapped_column(String(80), default="system")
    archived_by: Mapped[str | None] = mapped_column(String(80))
    archived_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class CvAgentVersion(Base, TimestampMixin):
    __tablename__ = "cv_agent_version"

    version_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("cv_agent.agent_id"), nullable=False, index=True)
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    #: DRAFT | PENDING_APPROVAL | REJECTED | PUBLISHED | SUPERSEDED
    status: Mapped[str] = mapped_column(String(20), default="DRAFT", index=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    version_notes: Mapped[str | None] = mapped_column(String(500))
    created_by: Mapped[str] = mapped_column(String(80), default="system")
    submitted_by: Mapped[str | None] = mapped_column(String(80))
    submitted_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    decided_by: Mapped[str | None] = mapped_column(String(80))
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    decision_note: Mapped[str | None] = mapped_column(String(500))
    published_by: Mapped[str | None] = mapped_column(String(80))
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    test_runs: Mapped[int] = mapped_column(Integer, default=0)
    last_test: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class CvCampaign(Base, TimestampMixin):
    __tablename__ = "cv_campaign"

    campaign_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), default="COLLECTIONS", index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    #: Offer campaigns: one product type and one offer program (policy code) each.
    offer_type: Mapped[str | None] = mapped_column(String(32))
    offer_program: Mapped[str | None] = mapped_column(String(64))
    description: Mapped[str | None] = mapped_column(String(500))
    program_id: Mapped[str] = mapped_column(ForeignKey("program.program_id"), nullable=False, index=True)
    objective: Mapped[str] = mapped_column(String(32), nullable=False)
    agent_id: Mapped[str] = mapped_column(ForeignKey("cv_agent.agent_id"), nullable=False, index=True)
    agent_version_id: Mapped[str] = mapped_column(ForeignKey("cv_agent_version.version_id"), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    owner: Mapped[str] = mapped_column(String(80), nullable=False)
    priority: Mapped[str] = mapped_column(String(8), default="NORMAL")
    audience: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    strategy: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    #: DRAFT | PENDING_APPROVAL | APPROVED | SCHEDULED | RUNNING | PAUSED |
    #: COMPLETED | STOPPED | REJECTED
    status: Mapped[str] = mapped_column(String(20), default="DRAFT", index=True)
    notes: Mapped[str | None] = mapped_column(String(1000))
    last_preview: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_by: Mapped[str] = mapped_column(String(80), default="system")
    submitted_by: Mapped[str | None] = mapped_column(String(80))
    submitted_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    decided_by: Mapped[str | None] = mapped_column(String(80))
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    decision_note: Mapped[str | None] = mapped_column(String(500))
    launch_mode: Mapped[str | None] = mapped_column(String(12))       # NOW | SCHEDULED
    scheduled_launch_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    launched_by: Mapped[str | None] = mapped_column(String(80))
    launched_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    status_changed_by: Mapped[str | None] = mapped_column(String(80))
    status_changed_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    #: The simulated dialler's clock: the last calling slot that was run.
    last_slot_at: Mapped[datetime | None] = mapped_column(UTCDateTime())


class CvCampaignContact(Base, TimestampMixin):
    __tablename__ = "cv_campaign_contact"

    contact_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("cv_campaign.campaign_id"), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("account.account_id"), nullable=False, index=True)
    customer_id: Mapped[str] = mapped_column(String(40), nullable=False)
    priority_rank: Mapped[int] = mapped_column(Integer, default=0)
    #: PENDING | CALLBACK | DONE | STOPPED | SUPPRESSED | EXHAUSTED
    status: Mapped[str] = mapped_column(String(16), default="PENDING", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    attempts_on_day: Mapped[int] = mapped_column(Integer, default=0)
    attempts_day: Mapped[date | None] = mapped_column(Date)
    last_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    next_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    numbers_tried: Mapped[int] = mapped_column(Integer, default=0)
    right_party_reached: Mapped[bool] = mapped_column(Boolean, default=False)
    last_disposition: Mapped[str | None] = mapped_column(String(32))
    callback_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    task_id: Mapped[str | None] = mapped_column(String(40))
    ptp_date: Mapped[date | None] = mapped_column(Date)
    ptp_amount_paise: Mapped[int | None] = mapped_column(BigPaise)
    service_request_id: Mapped[str | None] = mapped_column(String(40))
    stop_reason: Mapped[str | None] = mapped_column(String(200))
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    #: Offer campaigns: the offer presented, how often, and the intent captured.
    offer_id: Mapped[str | None] = mapped_column(String(40), index=True)
    presentations: Mapped[int] = mapped_column(Integer, default=0)
    intent: Mapped[str | None] = mapped_column(String(12))


class CvCallAttempt(Base, TimestampMixin):
    __tablename__ = "cv_call_attempt"

    attempt_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("cv_campaign.campaign_id"), nullable=False, index=True)
    contact_id: Mapped[str] = mapped_column(ForeignKey("cv_campaign_contact.contact_id"), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    attempt_no: Mapped[int] = mapped_column(Integer, default=1)
    number_masked: Mapped[str | None] = mapped_column(String(20))
    number_kind: Mapped[str] = mapped_column(String(12), default="PRIMARY")
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    duration_seconds: Mapped[int] = mapped_column(Integer, default=0)
    connected: Mapped[bool] = mapped_column(Boolean, default=False)
    disposition: Mapped[str] = mapped_column(String(32), nullable=False)
    next_action: Mapped[str | None] = mapped_column(String(48))
    action_status: Mapped[str | None] = mapped_column(String(120))
    voice_session_id: Mapped[str | None] = mapped_column(String(40))
    engine: Mapped[str | None] = mapped_column(String(32))
    simulated: Mapped[bool] = mapped_column(Boolean, default=True)
    summary: Mapped[str | None] = mapped_column(Text)


class CvOfferIntent(Base, TimestampMixin):
    """The minimum intent record for an offer call (Accepted / Declined / Deferred).

    Intent is not fulfilment: an Accepted row means the customer asked to proceed to
    the bank's next step. Nothing here changes a limit, converts an EMI or books a loan.
    """

    __tablename__ = "cv_offer_intent"

    intent_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    campaign_id: Mapped[str | None] = mapped_column(String(40), index=True)
    contact_id: Mapped[str | None] = mapped_column(String(40), index=True)
    agent_id: Mapped[str] = mapped_column(String(40), nullable=False)
    agent_version_id: Mapped[str] = mapped_column(String(40), nullable=False)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    customer_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    offer_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    offer_type: Mapped[str] = mapped_column(String(32), nullable=False)
    payload_version: Mapped[str] = mapped_column(String(24), nullable=False)
    offer_valid_until: Mapped[date | None] = mapped_column(Date)
    disclosure_version: Mapped[str | None] = mapped_column(String(40))
    intent: Mapped[str] = mapped_column(String(12), nullable=False)        # ACCEPTED | DECLINED | DEFERRED
    reason: Mapped[str | None] = mapped_column(String(40))
    reason_note: Mapped[str | None] = mapped_column(String(240))
    callback_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    confirmation_quote: Mapped[str | None] = mapped_column(String(400))
    voice_session_id: Mapped[str | None] = mapped_column(String(40))
    task_id: Mapped[str | None] = mapped_column(String(40))
    next_step_action: Mapped[str | None] = mapped_column(String(32))
    next_step_status: Mapped[str | None] = mapped_column(String(160))
    follow_up_id: Mapped[str | None] = mapped_column(String(40))
    write_status: Mapped[str] = mapped_column(String(12), default="RECORDED")   # RECORDED | PENDING | FAILED
    fulfilment_status: Mapped[str] = mapped_column(String(16), default="NOT_INTEGRATED")
    recorded_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class CvFollowUp(Base, TimestampMixin):
    """A bank sales lead or follow-up task created from a voice call."""

    __tablename__ = "cv_follow_up"

    follow_up_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)          # SALES_LEAD | FOLLOW_UP | CALLBACK | OPS_EXCEPTION | HUMAN_SALES
    destination: Mapped[str] = mapped_column(String(32), nullable=False)
    campaign_id: Mapped[str | None] = mapped_column(String(40), index=True)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    offer_id: Mapped[str | None] = mapped_column(String(40))
    intent_id: Mapped[str | None] = mapped_column(String(40))
    note: Mapped[str | None] = mapped_column(String(400))
    due_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    status: Mapped[str] = mapped_column(String(12), default="OPEN")         # OPEN | DONE | CANCELLED
    created_by: Mapped[str] = mapped_column(String(80), default="system")


class CvContactPreference(Base, TimestampMixin):
    """Marketing contact preference / suppression raised from a call or by policy."""

    __tablename__ = "cv_contact_preference"

    preference_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    customer_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    account_id: Mapped[str | None] = mapped_column(String(40))
    preference: Mapped[str] = mapped_column(String(24), nullable=False)    # NO_MARKETING_CALLS | DO_NOT_CONTACT
    source: Mapped[str] = mapped_column(String(24), default="VOICE_CALL")
    voice_session_id: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(12), default="ACTIVE")
    raised_by: Mapped[str] = mapped_column(String(80), default="system")


class CvAppCall(Base, TimestampMixin):
    """A campaign call placed to the customer's consumer app instead of the operator's microphone.

    Voice Footprint rings it; the consumer app shows it as an incoming call. Picking up opens the
    live voice bridge with the campaign's agent; declining, missing or hanging up ends the
    campaign call, so the campaign's outcome rule runs exactly as for any other call."""

    __tablename__ = "cv_app_call"

    app_call_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)               # COLLECTIONS | OFFERS
    call_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)  # the outbound campaign task
    campaign_id: Mapped[str] = mapped_column(String(40), nullable=False)
    contact_id: Mapped[str] = mapped_column(String(40), nullable=False)
    account_id: Mapped[str] = mapped_column(String(40), nullable=False)
    customer_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    #: RINGING | ANSWERED | DECLINED | MISSED | CANCELLED | ENDED
    status: Mapped[str] = mapped_column(String(12), default="RINGING", index=True)
    placed_by: Mapped[str] = mapped_column(String(80), nullable=False)
    ended_by: Mapped[str | None] = mapped_column(String(80))
    voice_session_id: Mapped[str | None] = mapped_column(String(40))
    rang_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    answered_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
