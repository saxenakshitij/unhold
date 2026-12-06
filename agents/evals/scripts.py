"""Turn the scripted-model description in a case (YAML) into harness ``Script`` objects.

Placeholders in tool arguments are resolved when the call is made:
``${acc}`` the account id, ``${card_id}`` the persona's card, ``${id.NAME}`` an id a setup created (``world.ids``), ``${prev.0.cards.0.card_id}``
a value from the specialist's earlier tool results in this answer, ``${last.TOOL.path}`` a value from
the latest result of that tool anywhere on the call (``${last.send_email_change_otp.challenge_id}``:
a later turn uses what an earlier turn's tool returned). A mapping given as ``parameters_json`` is
serialised for the tool.
"""
from __future__ import annotations

import json
import re
from typing import Any

from agents.evals.world import EvalWorld
from agents.harness.llm import Script

_PLACEHOLDER = re.compile(r"\$\{([^}]+)\}")


def _dig(value: Any, parts: list[str]) -> Any:
    for part in parts:
        value = value[int(part)] if isinstance(value, list) else value[part]
    return value


def _last_result(world: EvalWorld, tool: str) -> Any:
    """The stored result of the latest call of ``tool`` on this world's account."""
    from sqlalchemy import select

    from cms.core.db import session_scope
    from cms.models import VoiceSession
    from cms.models_agent import AgentToolCall

    with session_scope() as db:
        result = db.scalar(
            select(AgentToolCall.result)
            .join(VoiceSession, VoiceSession.voice_session_id == AgentToolCall.session_id)
            .where(VoiceSession.account_id == world.account_id, AgentToolCall.tool_name == tool,
                   AgentToolCall.status == "OK")
            .order_by(AgentToolCall.started_at.desc(), AgentToolCall.tool_call_id.desc()).limit(1))
    if result is None:
        raise KeyError(f"no earlier result of {tool}")
    return result


def _resolve(value: Any, world: EvalWorld, prev: list[Any]) -> Any:
    if isinstance(value, str):
        full = _PLACEHOLDER.fullmatch(value)

        def one(token: str) -> Any:
            if token == "acc":
                return world.account_id
            if token == "card_id":
                return world.card_id
            if token.startswith("prev."):
                return _dig(prev, token[5:].split("."))
            if token.startswith("last."):
                tool, _, path = token[5:].partition(".")
                return _dig(_last_result(world, tool), path.split("."))
            if token.startswith("id.") and token[3:] in world.ids:       # an id a setup created
                return world.ids[token[3:]]
            raise KeyError(f"unknown placeholder ${{{token}}}")

        if full:
            return one(full.group(1))
        return _PLACEHOLDER.sub(lambda m: str(one(m.group(1))), value)
    if isinstance(value, dict):
        return {k: _resolve(v, world, prev) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, world, prev) for v in value]
    return value


def coordinator(spec: dict[str, Any], tokens=(400, 40)) -> Script:
    body = {"language": "en-IN", "intents": [], "confirmation": "none", "topic_switch": False,
            "verification": None, "reply": "", **spec}
    body["intents"] = [i if isinstance(i, dict) else {"code": i, "summary": ""}
                       for i in body["intents"]]
    return Script("coordinator", [("final", body)], agent="coordinator", tokens=tokens)


def specialist(spec: dict[str, Any], world: EvalWorld, tokens=(900, 80)) -> Script:
    steps: list[Any] = []
    for step in spec["steps"]:
        if "tool" in step:
            args = step.get("args", {})

            def make(args=args):
                def build(prev: list[Any]) -> dict[str, Any]:
                    resolved = _resolve(args, world, prev)
                    params = resolved.get("parameters_json")
                    if isinstance(params, dict):
                        resolved["parameters_json"] = json.dumps(params)
                    return resolved
                return build

            steps.append(("tool", step["tool"], make()))
        else:
            final = step["final"]
            if "raw" in final:                       # text as given, slips and all
                steps.append(("final", final["raw"]))
                continue
            steps.append(("final", {"status": final["status"], "say": final.get("say", ""),
                                    **{k: v for k, v in final.items() if k not in ("status", "say")}}))
    return Script("specialist", steps, agent=spec["agent"], tokens=tokens)


def compose(text: str) -> Script:
    return Script("compose", [("final", text)], agent="coordinator", tokens=(150, 30))


def scripts_for_turn(turn, world: EvalWorld) -> list[Script]:
    out: list[Script] = []
    if turn.coordinator is not None:
        out.append(coordinator(turn.coordinator))
    if turn.specialist is not None:
        out.append(specialist(turn.specialist, world))
    if turn.compose is not None:
        out.append(compose(turn.compose))
    return out
