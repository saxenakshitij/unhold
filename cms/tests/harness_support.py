"""Shared helpers for the harness tests: scripts, a seeded call, and a turn runner."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

from sqlalchemy import select

from agents.harness import orchestrator as orch
from agents.harness.llm import Script, ScriptedEngine
from cms.core.db import session_scope
from cms.models import VoiceSession, VoiceTurn
from cms.models_agent import AgentSpan, AgentToolCall, ToolConfirmation

DOB = "1990-04-12"          # the test account's date of birth
MOBILE_LAST4 = "9999"       # its registered mobile ends 9999; its card ends 4242


def intent(spec) -> dict:
    code, summary = spec if isinstance(spec, tuple) else (spec, "")
    return {"code": code, "summary": summary}


def coord(*, lang: str = "en-IN", intents=(), confirmation: str = "none", switch: bool = False,
          verification: dict | None = None, reply: str = "", tokens=(100, 20)) -> Script:
    return Script("coordinator", [("final", {
        "language": lang, "intents": [intent(i) for i in intents], "confirmation": confirmation,
        "topic_switch": switch, "verification": verification, "reply": reply})],
        agent="coordinator", tokens=tokens)


def verify_details(dob: str = DOB, **kw) -> dict:
    return {"dob": dob, **({"mobile_last4": MOBILE_LAST4} if not kw else kw)}


def spec(agent: str, *steps, tokens=(300, 60)) -> Script:
    return Script("specialist", list(steps), agent=agent, tokens=tokens)


def comp(text: str, tokens=(120, 30)) -> Script:
    return Script("compose", [("final", text)], agent="coordinator", tokens=tokens)


def done(status: str, say: str = "", **extra) -> tuple:
    return ("final", {"status": status, "say": say, **extra})


def tool(name: str, args) -> tuple:
    return ("tool", name, args)


@dataclass
class World:
    acc: str
    customer: str
    card_id: str
    sid: str | None = None


def run(world: World, engine: ScriptedEngine, text: str, *, new_session: bool = False,
        lang: str | None = None) -> orch.TurnResult:
    result = asyncio.run(orch.run_turn(
        world.acc, text, session_id=None if new_session else world.sid, engine=engine))
    world.sid = result.session_id
    return result


def session_row(sid: str) -> VoiceSession:
    with session_scope() as db:
        row = db.get(VoiceSession, sid)
        db.expunge(row)
        return row


def turns(sid: str) -> list[VoiceTurn]:
    with session_scope() as db:
        rows = list(db.scalars(select(VoiceTurn).where(VoiceTurn.session_id == sid)
                               .order_by(VoiceTurn.sequence_no)))
        db.expunge_all()
        return rows


def tool_calls(sid: str, name: str | None = None) -> list[AgentToolCall]:
    with session_scope() as db:
        stmt = select(AgentToolCall).where(AgentToolCall.session_id == sid)
        if name:
            stmt = stmt.where(AgentToolCall.tool_name == name)
        rows = list(db.scalars(stmt.order_by(AgentToolCall.started_at)))
        db.expunge_all()
        return rows


def spans(sid: str) -> list[AgentSpan]:
    with session_scope() as db:
        rows = list(db.scalars(select(AgentSpan).where(AgentSpan.session_id == sid)
                               .order_by(AgentSpan.started_at)))
        db.expunge_all()
        return rows


def confirmations(sid: str) -> list[ToolConfirmation]:
    with session_scope() as db:
        rows = list(db.scalars(select(ToolConfirmation).where(ToolConfirmation.session_id == sid)
                               .order_by(ToolConfirmation.created_at)))
        db.expunge_all()
        return rows


def block_card_script(world: World, *, say: str = "Shall I block the Visa card ending 4242?") -> Script:
    """The card specialist finding the card and asking to confirm a block."""
    return spec(
        "card_specialist",
        tool("list_cards", {"account_id": world.acc, "last4": "4242"}),
        tool("log_service_request", lambda prev: {
            "account_id": world.acc, "service_request_code": "CARD_BLOCK", "reason": "lost card",
            "parameters_json": json.dumps({"card_id": prev[0]["cards"][0]["card_id"],
                                           "reason_code": "OTHER"})}),      # OTHER: no replacement offered
        done("NEEDS_CONFIRMATION", say))
