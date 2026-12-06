"""A REAL text-mode check of the Gemini Live relay agent. NOT part of the test suite.

It runs the relay agent (``agents/voice/live_relay.py``) through the ADK Runner in text mode
(``run_async`` with ``ADK_TEXT_MODEL``: the Live model itself cannot be driven by text), over the
real harness and the real Gemini engine, on a throwaway database. For each language it prints the
caller's line, the exact message the agent passed to ``harness_turn`` (and whether it equals the
caller's words), the harness's reply and what the agent says. Needs GEMINI_API_KEY in .env. It
cannot test audio, the Live model's own tool calling, barge-in or latency.

    .venv/bin/python scripts/relay_text_check.py                 # English, Hindi, Hinglish
    .venv/bin/python scripts/relay_text_check.py Tamil Marathi   # any of the names below

Caller verification is switched off for the run (the owner's local setting); pass --verify to keep it on.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["CMS_DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/relay.db"
os.environ["CMS_REQUIRE_CALLER_VERIFICATION"] = "1" if "--verify" in sys.argv else "0"

SCENARIOS = {
    "English": ["What is my total outstanding balance?", "I lost my card, it ends 4242.", "Yes, go ahead."],
    "Hindi": ["मेरा कुल बकाया कितना है?", "मेरा कार्ड खो गया है, उसके आखिरी चार अंक 4242 हैं।", "हाँ, कर दीजिए।"],
    "Hinglish": ["Mera card kho gaya hai, last four 4242, please block kar do.", "Haan kar do."],
    "Tamil": ["என் மொத்த நிலுவைத் தொகை எவ்வளவு?", "என் கார்டு தொலைந்துவிட்டது, கடைசி நான்கு எண்கள் 4242."],
    "Marathi": ["माझी एकूण थकबाकी किती आहे?", "माझे कार्ड हरवले आहे, शेवटचे चार अंक 4242 आहेत."],
}


async def run_scenario(label: str, lines: list[str]) -> None:
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.genai import types
    from sqlalchemy import func, select

    from agents.config import ADK_TEXT_MODEL, VOICE_PERSONAS
    from agents.evals.cases import Persona
    from agents.evals.world import make_world
    from agents.runtime import _ensure_voice_session, _relay_kickoff
    from agents.voice.live_relay import build_relay_agent
    from cms.core.db import session_scope
    from cms.models import ServiceRequest

    print(f"\n===== {label} =====")
    world = make_world(Persona())
    vs_id, _ = _ensure_voice_session(world.account_id, session_id=None, mode="INBOUND", channel="VOICE")
    agent = build_relay_agent(world.account_id, vs_id, persona=VOICE_PERSONAS[0], model=ADK_TEXT_MODEL,
                              opening_language=label)
    sessions = InMemorySessionService()
    await sessions.create_session(app_name="relay_text", user_id="u", session_id="s")
    runner = Runner(agent=agent, app_name="relay_text", session_service=sessions)

    async def say(text: str):
        calls, spoken = [], []
        async for ev in runner.run_async(user_id="u", session_id="s", new_message=types.Content(
                role="user", parts=[types.Part(text=text)])):
            for part in (ev.content.parts if ev.content and ev.content.parts else []):
                if part.function_call is not None:
                    calls.append(("CALL", dict(part.function_call.args or {})))
                elif part.function_response is not None:
                    calls.append(("RESULT", part.function_response.response))
                elif part.text and ev.is_final_response():
                    spoken.append(part.text)
        return calls, " ".join(spoken).strip()

    _, greeting = await say(_relay_kickoff(vs_id))
    print(f"AGENT (greeting): {greeting}")
    for words in lines:
        calls, spoken = await say(words)
        print(f"\nCALLER: {words}")
        for kind, payload in calls:
            if kind == "CALL":
                print(f"   harness_turn(message={payload.get('message')!r})  exact-words={payload.get('message') == words}")
            else:
                print(f"   harness replied: {payload.get('reply')!r}  state={payload.get('state')} "
                      f"lang={payload.get('language')} confirmation_pending={payload.get('confirmation_pending')}")
        print(f"AGENT SAYS: {spoken}")
    with session_scope() as db:
        n = db.scalar(select(func.count()).select_from(ServiceRequest)
                      .where(ServiceRequest.account_id == world.account_id))
    print(f"\nservice requests on the account: {n}")


async def main() -> None:
    from agents.config import has_gemini_api_key
    from cms.core.db import reset_db, session_scope
    from cms.seed import seed_catalog, seed_voice_platform

    if not has_gemini_api_key():
        raise SystemExit("needs GEMINI_API_KEY in .env")
    reset_db()
    with session_scope() as db:
        seed_catalog(db)
        seed_voice_platform(db)
    names = [a for a in sys.argv[1:] if not a.startswith("--")] or ["English", "Hindi", "Hinglish"]
    for name in names:
        try:
            await run_scenario(name, SCENARIOS[name])
        except Exception as exc:                                  # a failed scenario is a result
            print(f"SCENARIO {name} FAILED: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    asyncio.run(main())
