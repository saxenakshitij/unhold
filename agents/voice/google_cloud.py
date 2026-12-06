"""Google Cloud Speech-to-Text v2 and Text-to-Speech providers.

UNTESTED HERE: this machine has no Google Cloud credentials and neither client package
(``google-cloud-speech``, ``google-cloud-texttospeech``). Nothing is imported until a provider is
used, so the rest of the voice layer works without them; a missing package or credential raises
``ProviderUnavailable`` with the reason. The code follows the public client APIs and has not been
run: expect to adjust model, voice and region names on the first real call.

Needs: the two packages, application default credentials (``GOOGLE_APPLICATION_CREDENTIALS`` or
``gcloud auth application-default login``) and ``GOOGLE_CLOUD_PROJECT`` for speech-to-text.
"""
from __future__ import annotations

import logging
import os
import re
from typing import AsyncIterator
from xml.sax.saxutils import escape

from agents.harness import locale
from agents.voice.provider import (AGENT_VOICE_GENDER, ProviderFailed, ProviderUnavailable,
                                   STT_SAMPLE_RATE, TTS_SAMPLE_RATE, Transcript)

logger = logging.getLogger(__name__)

#: Languages offered to the recogniser for each language the caller may be speaking.
_STT_LANGUAGES = {"en-IN": ["en-IN"], "hi-IN": ["hi-IN"], "hinglish": ["hi-IN", "en-IN"]}
_STT_DEFAULT = ["en-IN", "hi-IN"]

#: Male voices (PD-17: the agent is masculine). Hinglish uses the Hindi voice. Neural2 B/C are
#: male in hi-IN and en-IN; override with VOICE_GOOGLE_TTS_VOICE_HI / _EN.
_VOICES = {
    "MALE": {"hi-IN": "hi-IN-Neural2-B", "en-IN": "en-IN-Neural2-B"},
    "FEMALE": {"hi-IN": "hi-IN-Neural2-A", "en-IN": "en-IN-Neural2-A"},
}


def _require(module: str, package: str):
    try:
        return __import__(module, fromlist=["_"])
    except ImportError as exc:
        raise ProviderUnavailable(
            f"{package} is not installed (pip install {package})") from exc


class GoogleCloudStt:
    name = "google"

    def __init__(self) -> None:
        self._client = None

    def _get_client(self):
        if self._client is None:
            speech = _require("google.cloud.speech_v2", "google-cloud-speech")
            location = os.getenv("VOICE_GOOGLE_LOCATION", "global")
            options = None
            if location != "global":
                options = {"api_endpoint": f"{location}-speech.googleapis.com"}
            try:
                self._client = speech.SpeechAsyncClient(client_options=options)
            except Exception as exc:                     # DefaultCredentialsError and friends
                raise ProviderUnavailable(f"Google Cloud credentials: {type(exc).__name__}") from exc
        return self._client

    async def transcribe(self, pcm16_16k: bytes, language_hint: str | None = None) -> Transcript:
        if not pcm16_16k:
            return Transcript("", None, None)
        project = os.getenv("GOOGLE_CLOUD_PROJECT", "")
        if not project:
            raise ProviderUnavailable("GOOGLE_CLOUD_PROJECT is not set")
        client = self._get_client()
        from google.cloud.speech_v2.types import cloud_speech

        location = os.getenv("VOICE_GOOGLE_LOCATION", "global")
        config = cloud_speech.RecognitionConfig(
            explicit_decoding_config=cloud_speech.ExplicitDecodingConfig(
                encoding=cloud_speech.ExplicitDecodingConfig.AudioEncoding.LINEAR16,
                sample_rate_hertz=STT_SAMPLE_RATE, audio_channel_count=1),
            language_codes=_STT_LANGUAGES.get(language_hint or "", _STT_DEFAULT),
            model=os.getenv("VOICE_GOOGLE_STT_MODEL", "chirp_2"))
        request = cloud_speech.RecognizeRequest(
            recognizer=f"projects/{project}/locations/{location}/recognizers/_",
            config=config, content=pcm16_16k)
        try:
            response = await client.recognize(request=request)
        except Exception as exc:
            raise ProviderFailed(f"transcription failed: {type(exc).__name__}") from exc
        parts, confidences = [], []
        for result in response.results:
            if result.alternatives:
                best = result.alternatives[0]
                parts.append(best.transcript.strip())
                if best.confidence:
                    confidences.append(float(best.confidence))
        text = " ".join(p for p in parts if p)
        confidence = sum(confidences) / len(confidences) if confidences else None
        return Transcript(text, confidence, locale.locale_for_script(text) if text else None)


_NUMBER_OR_LATIN = re.compile(r"[0-9][0-9,.:/-]*|[A-Za-z][A-Za-z'.-]*")


def ssml_for(text: str, language: str) -> str:
    """The text as SSML. Numbers and dates are read in English even in a Hindi sentence (PD-19),
    so in a Hindi voice every run of digits or Latin letters is wrapped in an English ``<lang>``.
    English text is sent as plain SSML."""
    mode = locale.normalise(language)
    if mode == "en-IN":
        return f"<speak>{escape(text)}</speak>"
    out, last = [], 0
    for m in _NUMBER_OR_LATIN.finditer(text):
        out.append(escape(text[last:m.start()]))
        out.append(f'<lang xml:lang="en-IN">{escape(m.group())}</lang>')
        last = m.end()
    out.append(escape(text[last:]))
    return "<speak>" + "".join(out) + "</speak>"


def _strip_wav(audio: bytes) -> bytes:
    """Google returns LINEAR16 inside a WAV container; the voice protocol sends raw PCM."""
    if audio[:4] == b"RIFF":
        at = audio.find(b"data")
        if at != -1:
            return audio[at + 8:]
    return audio


class GoogleCloudTts:
    name = "google"

    def __init__(self) -> None:
        self._client = None

    def _get_client(self):
        if self._client is None:
            tts = _require("google.cloud.texttospeech", "google-cloud-texttospeech")
            try:
                self._client = tts.TextToSpeechAsyncClient()
            except Exception as exc:
                raise ProviderUnavailable(f"Google Cloud credentials: {type(exc).__name__}") from exc
        return self._client

    def _voice(self, language: str, gender: str) -> tuple[str, str]:
        mode = locale.normalise(language)
        code = "en-IN" if mode == "en-IN" else "hi-IN"       # hinglish speaks with the Hindi voice
        env = os.getenv("VOICE_GOOGLE_TTS_VOICE_" + ("EN" if code == "en-IN" else "HI"))
        voices = _VOICES.get((gender or AGENT_VOICE_GENDER).upper(), _VOICES["MALE"])
        return code, env or voices[code]

    async def synthesize(self, text: str, language: str,
                         voice_gender: str = AGENT_VOICE_GENDER) -> AsyncIterator[bytes]:
        client = self._get_client()
        from google.cloud import texttospeech as tts

        code, name = self._voice(language, voice_gender)
        try:
            response = await client.synthesize_speech(
                input=tts.SynthesisInput(ssml=ssml_for(text, language)),
                voice=tts.VoiceSelectionParams(language_code=code, name=name),
                audio_config=tts.AudioConfig(audio_encoding=tts.AudioEncoding.LINEAR16,
                                             sample_rate_hertz=TTS_SAMPLE_RATE))
        except Exception as exc:
            raise ProviderFailed(f"synthesis failed: {type(exc).__name__}") from exc
        audio = _strip_wav(response.audio_content)
        for at in range(0, len(audio), 8192):
            yield audio[at:at + 8192]
