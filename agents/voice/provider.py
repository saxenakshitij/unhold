"""Speech provider interfaces for the voice layer, and the choice of provider.

The harness is text in, text out. Voice wraps it: speech-to-text before a turn, text-to-speech
after it. Both are thin, replaceable providers behind two small interfaces, so the harness never
knows how the words were heard or spoken, and tests plug in fakes.

* STT: ``transcribe(pcm16_16k, language_hint) -> Transcript`` (one finished utterance).
* TTS: ``synthesize(text, language, voice_gender)`` is an async iterator of PCM16 mono 24 kHz
  chunks, so the first audio can leave before the whole sentence is synthesised.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import AsyncIterator, Protocol, runtime_checkable

#: PCM the caller's browser sends (stt=server) and the PCM the server sends back (tts=server).
STT_SAMPLE_RATE = 16000
TTS_SAMPLE_RATE = 24000
#: The agent is masculine (PD-17), so the voice is male.
AGENT_VOICE_GENDER = "MALE"


class ProviderUnavailable(Exception):
    """The provider is not usable here: not configured, package or credentials missing."""


class ProviderFailed(Exception):
    """The provider was reachable but this request failed (timeout, bad answer)."""


@dataclass(frozen=True)
class Transcript:
    text: str
    #: 0.0-1.0, or None when the provider does not report one (Gemini does not).
    confidence: float | None = None
    #: en-IN | hi-IN | hinglish when the provider could tell, else None.
    language: str | None = None


@runtime_checkable
class SttProvider(Protocol):
    name: str

    async def transcribe(self, pcm16_16k: bytes, language_hint: str | None) -> Transcript: ...


@runtime_checkable
class TtsProvider(Protocol):
    name: str

    def synthesize(self, text: str, language: str,
                   voice_gender: str = AGENT_VOICE_GENDER) -> AsyncIterator[bytes]: ...


# ---------------------------------------------------------------------------
# which provider this process uses
# ---------------------------------------------------------------------------
_STT_OVERRIDE: SttProvider | None = None
_TTS_OVERRIDE: TtsProvider | None = None
_UNSET = object()


def set_providers(stt: SttProvider | None | object = _UNSET,
                  tts: TtsProvider | None | object = _UNSET) -> None:
    """Install providers for the process (tests install fakes). ``None`` means "none"; call
    with no arguments to go back to the configured providers."""
    global _STT_OVERRIDE, _TTS_OVERRIDE
    if stt is _UNSET and tts is _UNSET:
        _STT_OVERRIDE = _TTS_OVERRIDE = None
        _OVERRIDE_SET.clear()
        return
    if stt is not _UNSET:
        _STT_OVERRIDE = stt  # type: ignore[assignment]
        _OVERRIDE_SET.add("stt")
    if tts is not _UNSET:
        _TTS_OVERRIDE = tts  # type: ignore[assignment]
        _OVERRIDE_SET.add("tts")


_OVERRIDE_SET: set[str] = set()


def stt_provider() -> SttProvider | None:
    """The configured speech-to-text provider, or None when there is none.
    ``VOICE_STT_PROVIDER``: gemini | google | none; empty means gemini when a key exists."""
    if "stt" in _OVERRIDE_SET:
        return _STT_OVERRIDE
    from agents.config import has_gemini_api_key
    from cms.core import config

    choice = config.settings.voice_stt_provider or ("gemini" if has_gemini_api_key() else "none")
    if choice == "gemini":
        if not has_gemini_api_key():
            return None
        from agents.voice.gemini_stt import GeminiStt

        return GeminiStt()
    if choice == "google":
        from agents.voice.google_cloud import GoogleCloudStt

        return GoogleCloudStt()
    return None


def tts_provider() -> TtsProvider | None:
    """The configured text-to-speech provider (``VOICE_TTS_PROVIDER``: google | none)."""
    if "tts" in _OVERRIDE_SET:
        return _TTS_OVERRIDE
    from cms.core import config

    if config.settings.voice_tts_provider == "google":
        from agents.voice.google_cloud import GoogleCloudTts

        return GoogleCloudTts()
    return None


def wav_from_pcm16(pcm: bytes, sample_rate: int = STT_SAMPLE_RATE) -> bytes:
    """A mono 16-bit WAV around raw PCM (what a model API accepts as audio/wav)."""
    import struct

    header = (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " +
              struct.pack("<IHHIIHH", 16, 1, 1, sample_rate, sample_rate * 2, 2, 16) +
              b"data" + struct.pack("<I", len(pcm)))
    return header + pcm
