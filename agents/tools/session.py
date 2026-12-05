"""Session tools: caller verification and handing the call to a human."""
from __future__ import annotations

from typing import Any

from agents.gateway import DEFAULT_GATEWAY
from agents.tools.context import current_context
from agents.tools.registry import tool
from cms.domain.catalogue import TEAMS

TEAM_CODES = frozenset(code for code, _name, _desc in TEAMS)


@tool("verify_caller")
def verify_caller(dob: str, card_last4: str = "", mobile_last4: str = "") -> dict[str, Any]:
    """Verify the caller: date of birth (YYYY-MM-DD) plus the last four digits of a
    card on the account OR of the registered mobile. For a lost or stolen card, ask
    for the mobile's last four. Never say which detail did not match. Three attempts
    per call; after that, hand the call to a human."""
    ctx = current_context()
    if not (ctx.session_id and ctx.account_id):
        return {"ok": False, "error": "NO_SESSION", "message": "Verification needs an active call."}
    outcome = DEFAULT_GATEWAY.verify_caller(
        ctx.session_id, ctx.account_id, dob=dob, card_last4=card_last4 or None,
        mobile_last4=mobile_last4 or None, agent_code=ctx.agent_code)
    return {"ok": True, **outcome}


def _hand_off(reason: str, target_team: str = "") -> dict[str, Any]:
    team = target_team.strip().upper()
    if team and team not in TEAM_CODES:
        return {"ok": False, "error": "INVALID_TEAM",
                "message": f"Unknown team {team!r}; use one of {sorted(TEAM_CODES)}."}
    ctx = current_context()
    DEFAULT_GATEWAY.mark_session_escalated(ctx.session_id, reason, team or None)
    where = f" to {team}" if team else ""
    DEFAULT_GATEWAY.record_voice_action(
        ctx.session_id, action_type="ESCALATION", reference_type="VOICE_SESSION",
        reference_id=ctx.session_id, description=f"Handed to a human{where}: {reason}")
    return {"ok": True, "escalated": True, "reason": reason, "target_team": team or None}


@tool("handoff_to_human")
def handoff_to_human(reason: str, target_team: str = "") -> dict[str, Any]:
    """Hand the call to a human, with the reason and (if known) the owning team:
    CARD_OPS, LOAN_OPS, DISPUTES, COLLECTIONS or SERVICE_QUALITY."""
    return _hand_off(reason, target_team)


@tool("escalate_to_human_agent")
def escalate_to_human_agent(reason: str) -> dict[str, Any]:
    """Escalate the active session to a human specialist and mark the session escalated."""
    return _hand_off(reason)
