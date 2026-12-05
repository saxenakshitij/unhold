"""Configuration for Google ADK agents and Gemini Live API."""
from __future__ import annotations

import os
import random
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

ADK_APP_NAME = "unhold_voice_agents"
ADK_TEXT_MODEL = os.getenv("ADK_TEXT_MODEL", "gemini-2.5-flash")
ADK_LIVE_MODEL = os.getenv(
    "ADK_LIVE_MODEL", "gemini-3.1-flash-live-preview"
)
ADK_LIVE_LANGUAGE_CODE = os.getenv("ADK_LIVE_LANGUAGE_CODE", "en-IN")
ADK_LIVE_VOICE_NAME = os.getenv("ADK_LIVE_VOICE_NAME", "Kore")


@dataclass(frozen=True)
class VoicePersona:
    name: str
    voice_name: str
    gender: str  # "FEMALE" | "MALE"


# 4 Female voices + 4 Female names, and 4 Male voices + 4 Male names for natural call variation.
VOICE_PERSONAS: tuple[VoicePersona, ...] = (
    # Female personas
    VoicePersona(name="Priya", voice_name="Kore", gender="FEMALE"),
    VoicePersona(name="Ananya", voice_name="Aoede", gender="FEMALE"),
    VoicePersona(name="Meera", voice_name="Leda", gender="FEMALE"),
    VoicePersona(name="Kavya", voice_name="Zephyr", gender="FEMALE"),
    # Male personas
    VoicePersona(name="Aarav", voice_name="Puck", gender="MALE"),
    VoicePersona(name="Rohan", voice_name="Charon", gender="MALE"),
    VoicePersona(name="Vikram", voice_name="Fenrir", gender="MALE"),
    VoicePersona(name="Kabir", voice_name="Orus", gender="MALE"),
)


def choose_voice_persona() -> VoicePersona:
    """Randomly pick one of the 8 (4 female, 4 male) voice personas for a call."""
    return random.choice(VOICE_PERSONAS)


def persona_instruction_block(persona: VoicePersona) -> str:
    """Build the dynamic persona, salutation, and gendered grammar instructions for this call."""
    if persona.gender == "FEMALE":
        grammar_rule = (
            f"Your voice is FEMALE and your name is {persona.name}. Whenever speaking Hindi, Hinglish, "
            "Marathi, Punjabi, or any gendered Indian language, you MUST ALWAYS refer to yourself using "
            f"strictly FEMININE first-person grammar (e.g., 'मैं {persona.name} बोल रही हूँ', "
            "'मैं आपकी मदद कर सकती हूँ', 'मैं आपका अकाउंट देख रही हूँ', 'मैं आपको बताती हूँ', 'करूँगी') — "
            "NEVER use masculine verbs ('बोल रहा हूँ', 'कर सकता हूँ', 'देख रहा हूँ', 'बताता हूँ', 'करूँगा')."
        )
        hi_greeting = (
            f"नमस्ते, मैं {persona.name} बोल रही हूँ, सनराइज़ बैंक में कॉल करने के लिए धन्यवाद, "
            "मैं आपकी किस प्रकार सहायता कर सकती हूँ?"
        )
    else:
        grammar_rule = (
            f"Your voice is MALE and your name is {persona.name}. Whenever speaking Hindi, Hinglish, "
            "Marathi, Punjabi, or any gendered Indian language, you MUST ALWAYS refer to yourself using "
            f"strictly MASCULINE first-person grammar (e.g., 'मैं {persona.name} बोल रहा हूँ', "
            "'मैं आपकी मदद कर सकता हूँ', 'मैं आपका अकाउंट देख रहा हूँ', 'मैं आपको बताता हूँ', 'करूँगा') — "
            "NEVER use feminine verbs ('बोल रही हूँ', 'कर सकती हूँ', 'देख रही हूँ', 'बताती हूँ', 'करूँगी')."
        )
        hi_greeting = (
            f"नमस्ते, मैं {persona.name} बोल रहा हूँ, सनराइज़ बैंक में कॉल करने के लिए धन्यवाद, "
            "मैं आपकी किस प्रकार सहायता कर सकता हूँ?"
        )
    en_greeting = (
        f"Hello, I'm {persona.name}, thank you for calling Sunrise Bank, how may I assist you?"
    )
    return (
        "\n--- ACTIVE CALL PERSONA, SALUTATION & GRAMMATICAL GENDER ---\n"
        f"Agent Name: {persona.name} | Gender: {persona.gender} | Voice: {persona.voice_name}\n"
        f"1. MANDATORY NAME-FIRST SALUTATION: ALWAYS state your name ({persona.name}) FIRST in the opening "
        f"greeting and NEVER say 'from Unhold': in English say '{en_greeting}' or in Hindi say '{hi_greeting}', "
        "followed immediately by the security verification question if verification is required.\n"
        f"2. GRAMMATICAL GENDER (STRICT): {grammar_rule}\n"
        "3. INDIAN ACCENT ONLY (STRICT): Every language you speak — including English before OR after "
        "switching from Hindi or any Indian language — MUST be spoken in a natural, warm Indian accent "
        "(NEVER American, British, or Australian accent)."
    )


def build_live_speech_config(
    language_code: str | None = None,
    voice_name: str | None = None,
):
    """Gemini Live SpeechConfig for the chosen voice persona.

    Intentionally omits ``language_code`` on native-audio Gemini Live models so
    the voice synthesizer is NOT locked to a single locale and can adapt
    seamlessly mid-call whenever the caller speaks or requests another language.
    """
    from google.genai import types

    _ = language_code  # Kept in signature for caller compatibility; do not pin locale.
    return types.SpeechConfig(
        voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(
                voice_name=voice_name or ADK_LIVE_VOICE_NAME
            )
        ),
    )


def get_gemini_api_key() -> str | None:
    key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
    if key and not os.getenv("GOOGLE_API_KEY"):
        os.environ["GOOGLE_API_KEY"] = key
    return key or None


def has_gemini_api_key() -> bool:
    return bool(get_gemini_api_key())
