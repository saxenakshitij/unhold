"""Speech-to-text through the Gemini API, with the audio sent inline.

One finished utterance (PCM16, mono, 16 kHz) goes to ``ADK_TEXT_MODEL`` as a WAV with a
"transcribe exactly what the caller said" prompt; the answer is the text only. Gemini reports no
transcription confidence, so ``Transcript.confidence`` is None. Nothing is masked here: the text
goes straight into the harness, which masks what it stores. The audio is never kept.
"""
from __future__ import annotations

import asyncio
import logging

from agents.config import ADK_TEXT_MODEL, get_gemini_api_key
from agents.harness import locale
from agents.voice.provider import (ProviderFailed, ProviderUnavailable, STT_SAMPLE_RATE, Transcript,
                                   wav_from_pcm16)

logger = logging.getLogger(__name__)

TIMEOUT_S = 8.0

PROMPT = (
    "Transcribe exactly what the caller said in this audio, word for word. "
    "Write Hindi in Devanagari script, English in Latin script, and Hinglish (Hindi spoken in a "
    "mix with English) in Latin script. Write numbers and digits as the caller said them. "
    "Do not translate, summarise, correct, or add anything. Answer with the transcribed text "
    "only, nothing else. If there is no speech, answer with an empty reply.")

_HINTS = {"en-IN": "The caller is probably speaking Indian English.",
          "hi-IN": "The caller is probably speaking Hindi.",
          "hinglish": "The caller is probably speaking Hinglish: write every word, the Hindi "
                      "words too, in Latin letters (for example: mera card block kar do)."}


def _clean(text: str) -> str:
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.strip("`").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text


class GeminiStt:
    name = "gemini"

    def __init__(self, model: str | None = None, timeout_s: float = TIMEOUT_S):
        self.model = model or ADK_TEXT_MODEL
        self.timeout_s = timeout_s
        self._client = None

    def _get_client(self):
        if self._client is None:
            key = get_gemini_api_key()
            if not key:
                raise ProviderUnavailable("GEMINI_API_KEY is not set")
            from google import genai

            self._client = genai.Client(api_key=key)
        return self._client

    async def transcribe(self, pcm16_16k: bytes, language_hint: str | None = None) -> Transcript:
        if not pcm16_16k:
            return Transcript("", None, None)
        from google.genai import types

        client = self._get_client()
        prompt = PROMPT + (" " + _HINTS[language_hint] if language_hint in _HINTS else "")
        contents = [prompt, types.Part.from_bytes(
            data=wav_from_pcm16(pcm16_16k, STT_SAMPLE_RATE), mime_type="audio/wav")]
        config = types.GenerateContentConfig(temperature=0.0)
        try:
            response = await asyncio.wait_for(
                client.aio.models.generate_content(model=self.model, contents=contents,
                                                   config=config),
                timeout=self.timeout_s)
        except asyncio.TimeoutError:
            raise ProviderFailed(f"transcription timed out after {self.timeout_s:.0f}s") from None
        except ProviderUnavailable:
            raise
        except Exception as exc:
            # the message can hold request details: keep only the type
            raise ProviderFailed(f"transcription failed: {type(exc).__name__}") from exc
        text = _clean(response.text or "")
        return Transcript(text, None, locale.locale_for_script(text) if text else None)
