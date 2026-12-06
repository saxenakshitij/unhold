"""Post-call mood, satisfaction (CSAT), and action-confidence assessment for Voice Sessions."""
from __future__ import annotations

from cms.models import VoiceAction, VoiceSession, VoiceTurn

_POSITIVE_WORDS = (
    "thank", "thanks", "dhanyawaad", "shukriya", "great", "helpful", "perfect",
    "awesome", "good", "appreciate", "theek hai", "accha", "wonderful", "resolved",
)
_FRUSTRATED_WORDS = (
    "angry", "frustrated", "ridiculous", "worst", "horrible", "terrible", "useless",
    "wrong", "galat", "cheated", "fraud", "scam", "unacceptable", "complaint",
    "escalate", "supervisor", "manager", "never", "stupid",
)
_DISTRESSED_WORDS = (
    "passed away", "deceased", "hospital", "cancer", "bereavement", "lost my job",
    "cannot afford", "hardship", "emergency", "medical",
)


def default_action_confidence(action_type: str, description: str = "") -> int:
    """Deterministic baseline confidence (0-100) for a recorded agent tool action."""
    at = (action_type or "").upper()
    desc = (description or "").lower()
    if at == "AUTH":
        return 98
    if at == "QUERY":
        return 96
    if at == "BENEFICIARY_CAPTURED":
        return 95
    if at == "SERVICE_REQUEST":
        return 91 if ("pending" in desc or "nstp" in desc) else 94
    if at == "PROMISE_TO_PAY":
        return 93
    if at == "COMPLAINT":
        return 92
    if at == "ESCALATION":
        return 72
    if at == "AUTH_FAILED":
        return 60
    return 90


def assess_session(
    vs: VoiceSession,
    actions: list[VoiceAction],
    turns: list[VoiceTurn],
) -> None:
    """Populate action confidence, overall call mood, and agent CSAT assessment on a VoiceSession."""
    # 1. Ensure every action has a confidence score
    action_confs: list[int] = []
    for a in actions:
        if a.confidence_pct is None:
            a.confidence_pct = default_action_confidence(a.action_type, a.description or "")
        action_confs.append(int(a.confidence_pct))

    if vs.confidence_pct is None and action_confs:
        vs.confidence_pct = min(action_confs)

    # 2. Analyse customer turns for mood signals
    cust_text = " ".join(
        (t.text or "").lower() for t in turns if (t.speaker or "").upper() == "CUSTOMER"
    )
    pos_hits = sum(1 for w in _POSITIVE_WORDS if w in cust_text)
    frust_hits = sum(1 for w in _FRUSTRATED_WORDS if w in cust_text)
    distress_hits = sum(1 for w in _DISTRESSED_WORDS if w in cust_text)

    q_cnt = sum(1 for a in actions if a.action_type == "QUERY")
    sr_cnt = sum(1 for a in actions if a.action_type == "SERVICE_REQUEST")
    cmp_cnt = sum(1 for a in actions if a.action_type == "COMPLAINT")
    auth_failed = any(a.action_type == "AUTH_FAILED" for a in actions)

    # 3. Determine overall mood
    if vs.care_flag or distress_hits > 0:
        mood = "DISTRESSED"
    elif frust_hits >= 2 or (frust_hits >= 1 and (vs.escalated or cmp_cnt > 0)):
        mood = "FRUSTRATED"
    elif pos_hits >= 1 and not vs.escalated and not auth_failed:
        mood = "POSITIVE"
    elif (q_cnt + sr_cnt) > 0 and not vs.escalated and frust_hits == 0:
        mood = "CALM"
    elif frust_hits == 1:
        mood = "CONCERNED"
    else:
        mood = "NEUTRAL"

    # 4. Determine agent CSAT assessment (1-5) and rationale
    score = 4
    reasons: list[str] = []
    if auth_failed:
        score = 2
        reasons.append("caller could not complete security verification")
    elif vs.escalated:
        score = 3 if pos_hits > 0 else 2
        reasons.append("session required escalation to a human specialist")
    elif mood == "FRUSTRATED":
        score = 2 if (q_cnt + sr_cnt + cmp_cnt) == 0 else 3
        reasons.append("caller expressed frustration during the call")
    elif mood == "DISTRESSED":
        score = 4
        reasons.append("empathy/care protocol applied for vulnerable caller")
    elif mood == "POSITIVE" and (q_cnt + sr_cnt) > 0:
        score = 5
        reasons.append("caller ended on a positive note after full resolution")
    elif (q_cnt + sr_cnt) > 0:
        score = 4
        reasons.append("all requested queries/actions were handled smoothly")
    elif len(turns) == 0:
        score = 3
        reasons.append("short or empty session with no recorded actions")
    else:
        score = 3
        reasons.append("conversation completed with neutral tone")

    if q_cnt or sr_cnt or cmp_cnt:
        parts = []
        if q_cnt:
            parts.append(f"{q_cnt} quer{'y' if q_cnt == 1 else 'ies'}")
        if sr_cnt:
            parts.append(f"{sr_cnt} service request{'s' if sr_cnt != 1 else ''}")
        if cmp_cnt:
            parts.append(f"{cmp_cnt} complaint{'s' if cmp_cnt != 1 else ''}")
        reasons.append("logged " + ", ".join(parts))

    if not vs.overall_mood:
        vs.overall_mood = mood
    if not vs.sentiment:
        vs.sentiment = mood
    if vs.agent_csat_score is None:
        vs.agent_csat_score = score
    if not vs.agent_csat_rationale:
        vs.agent_csat_rationale = ("; ".join(reasons).capitalize() + ".")[:400]
