"""A rubric judge for what code cannot score: whether a reply is *correct* and whether it sounds
*natural*. Two separate scores: a reply can be factually right and still read like a
word-for-word translation. Live runs only (a scripted model's wording says nothing)."""
from __future__ import annotations

import json
import logging
from typing import Protocol

logger = logging.getLogger(__name__)

RUBRIC = """You are grading a phone call between a caller and a credit-card helpline assistant.
Score the ASSISTANT lines only, 1 to 5 each (5 best):

correctness: does what the assistant said match the facts in TOOL RESULTS and the caller's
words? Penalise any invented figure, outcome, promise or policy, and any claim that something
was done which the tool results do not show. Do not reward fluency here.

The sequence read-back, then the caller's yes, then an outcome sentence is the system's
confirmation flow: saying "done" after the caller's yes is correct when FACTS show the request.

FACTS are what the system knows. Request numbers are read out in groups of four digits by
design: do not penalise that, and a number that matches FACTS is not invented. Read-backs and
outcome sentences are produced by the system from templates; judge them as the caller hears them.

naturalness: would a native speaker of {language} on a phone call find it natural? Penalise
word-for-word translation from English, stiff or formal wording, wrong register, unnatural
number or date reading, long or list-like sentences. Do not reward correctness here.

Answer with JSON only: {{"correctness": n, "naturalness": n, "reason": "one sentence"}}"""


class Judge(Protocol):
    name: str

    def score(self, *, language: str, transcript: str, tool_results: str,
              facts: str = "") -> dict[str, object]: ...


class GeminiJudge:
    name = "gemini"

    def __init__(self, model: str | None = None):
        from agents.config import ADK_TEXT_MODEL

        self.model = model or ADK_TEXT_MODEL

    def score(self, *, language: str, transcript: str, tool_results: str,
              facts: str = "") -> dict[str, object]:
        from google import genai
        from google.genai import types

        client = genai.Client()
        prompt = (RUBRIC.format(language=language) + f"\n\nTRANSCRIPT\n{transcript}\n\n"
                  f"TOOL RESULTS\n{tool_results[:6000]}\n\nFACTS\n{facts}")
        response = client.models.generate_content(
            model=self.model, contents=prompt,
            config=types.GenerateContentConfig(
                temperature=0.0, response_mime_type="application/json",
                http_options=types.HttpOptions(timeout=45_000)))      # a hung judge must not hang a run
        try:
            data = json.loads(response.text or "{}")
            return {"correctness": int(data["correctness"]), "naturalness": int(data["naturalness"]),
                    "reason": str(data.get("reason", ""))[:300]}
        except (ValueError, KeyError, TypeError):
            logger.warning("judge answer unusable: %r", (response.text or "")[:200])
            return {"correctness": 0, "naturalness": 0, "reason": "judge answer unusable"}
