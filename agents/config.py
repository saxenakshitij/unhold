"""Configuration for Google ADK agents and Gemini Live API."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

ADK_APP_NAME = "unhold_voice_agents"
ADK_TEXT_MODEL = os.getenv("ADK_TEXT_MODEL", "gemini-3.5-flash-lite")
ADK_LIVE_MODEL = os.getenv(
    "ADK_LIVE_MODEL", "gemini-3.1-flash-live-preview"
)
ADK_LIVE_LANGUAGE_CODE = os.getenv("ADK_LIVE_LANGUAGE_CODE", "en-IN")
ADK_LIVE_VOICE_NAME = os.getenv("ADK_LIVE_VOICE_NAME", "Kore")


def build_live_speech_config(language_code: str | None = None):
    """Gemini Live SpeechConfig for the call's language (Indian English by default).

    ``language_code`` is a speech locale such as "ta-IN"; see cms.domain.languages.

    Native-audio models pick the language from the audio and reject an explicit
    language code (the Live API closes the call with 1007), so it is left out
    for them.
    """
    from google.genai import types

    language = None if "native-audio" in ADK_LIVE_MODEL else (language_code or ADK_LIVE_LANGUAGE_CODE or None)
    return types.SpeechConfig(
        language_code=language,
        voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(
                voice_name=ADK_LIVE_VOICE_NAME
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
