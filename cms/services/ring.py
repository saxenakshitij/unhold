"""In-memory incoming call ring queue for outbound campaign -> Consumer App calls.

When an operator clicks "Test Campaign Call" / "Ring Consumer" from the Offers,
Collections, or Outbound Voice screens, a RINGING entry (90s TTL) is queued for
that customer's relationship. The logged-in Consumer App (/app) polls
GET /api/app/v1/support/incoming and pops a WhatsApp-style incoming call screen;
accepting connects directly to the live Gemini outbound voice WebSocket.
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

RING_TTL_SECONDS = 90.0


@dataclass
class IncomingRing:
    ring_id: str
    relationship_id: str
    customer_id: str
    account_id: str
    customer_name: str
    mobile: str
    mode: str
    task_id: str | None = None
    offer_id: str | None = None
    caller_label: str = "Sunrise Bank"
    campaign_title: str = "Outbound Call"
    subtitle: str = ""
    status: str = "RINGING"  # RINGING | ACCEPTED | DECLINED | EXPIRED
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ring_id": self.ring_id,
            "relationship_id": self.relationship_id,
            "customer_id": self.customer_id,
            "account_id": self.account_id,
            "customer_name": self.customer_name,
            "mobile": self.mobile,
            "mode": self.mode,
            "task_id": self.task_id,
            "offer_id": self.offer_id,
            "caller_label": self.caller_label,
            "campaign_title": self.campaign_title,
            "subtitle": self.subtitle,
            "status": self.status,
            "created_at": self.created_at,
        }


_LOCK = threading.Lock()
_RINGS: dict[str, IncomingRing] = {}


def _prune_locked(now: float) -> None:
    stale = [
        rid for rid, r in _RINGS.items()
        if (now - r.created_at) > RING_TTL_SECONDS
    ]
    for rid in stale:
        _RINGS.pop(rid, None)


def create_ring(
    *,
    relationship_id: str,
    customer_id: str,
    account_id: str,
    customer_name: str,
    mobile: str,
    mode: str,
    task_id: str | None = None,
    offer_id: str | None = None,
    caller_label: str = "Sunrise Bank",
    campaign_title: str = "Outbound Call",
    subtitle: str = "",
) -> IncomingRing:
    now = time.time()
    with _LOCK:
        _prune_locked(now)
        # Supersede any older still-ringing call for the same relationship
        for existing in _RINGS.values():
            if existing.relationship_id == relationship_id and existing.status == "RINGING":
                existing.status = "EXPIRED"
        ring = IncomingRing(
            ring_id=f"ring_{uuid.uuid4().hex[:16]}",
            relationship_id=relationship_id,
            customer_id=customer_id,
            account_id=account_id,
            customer_name=customer_name,
            mobile=mobile,
            mode=mode,
            task_id=task_id,
            offer_id=offer_id,
            caller_label=caller_label,
            campaign_title=campaign_title,
            subtitle=subtitle,
            created_at=now,
        )
        _RINGS[ring.ring_id] = ring
        return ring


def pending_for_relationship(relationship_id: str) -> IncomingRing | None:
    now = time.time()
    with _LOCK:
        _prune_locked(now)
        matches = [
            r for r in _RINGS.values()
            if r.relationship_id == relationship_id and r.status == "RINGING"
        ]
        if not matches:
            return None
        matches.sort(key=lambda r: r.created_at, reverse=True)
        return matches[0]


def respond_ring(ring_id: str, relationship_id: str, action: str) -> IncomingRing | None:
    now = time.time()
    act = (action or "").strip().upper()
    with _LOCK:
        _prune_locked(now)
        ring = _RINGS.get(ring_id)
        if not ring or ring.relationship_id != relationship_id:
            return None
        if act == "ACCEPT":
            ring.status = "ACCEPTED"
        elif act == "DECLINE":
            ring.status = "DECLINED"
        return ring


def get_ring(ring_id: str) -> IncomingRing | None:
    now = time.time()
    with _LOCK:
        _prune_locked(now)
        return _RINGS.get(ring_id)
