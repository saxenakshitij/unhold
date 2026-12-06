"""Check Gemini speech-to-text on real speech samples.

NOT part of the test suite (it needs GEMINI_API_KEY in .env and spends a fraction of a cent per
sample).

    .venv/bin/python scripts/voice_stt_check.py                  # the built-in macOS samples
    .venv/bin/python scripts/voice_stt_check.py a.wav b.wav      # your own 16 kHz mono 16-bit WAVs
    .venv/bin/python scripts/voice_stt_check.py --hint hi-IN h.wav

The built-in samples use the macOS ``say`` voices (English: Samantha, Hindi and Hinglish: Lekha)
and ``afconvert``; they are synthetic speech, a smoke test of the path and not of accuracy on
real callers. Each sample goes through the same ``GeminiStt`` provider the voice WebSocket uses
(inline WAV audio to ``ADK_TEXT_MODEL``); the script prints the transcript and the latency.
"""
from __future__ import annotations

import argparse
import asyncio
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agents.config import ADK_TEXT_MODEL, has_gemini_api_key  # noqa: E402
from agents.voice.gemini_stt import GeminiStt  # noqa: E402
from agents.voice.provider import ProviderFailed, ProviderUnavailable  # noqa: E402

#: (label, say voice, text, language hint)
SAMPLES = [
    ("english", "Samantha", "What is my total amount due", "en-IN"),
    ("hindi", "Lekha", "मेरा कुल बकाया कितना है", "hi-IN"),
    ("hinglish", "Lekha", "mera card block kar do please", "hinglish"),
]


def make_sample(voice: str, text: str, directory: Path, name: str) -> Path:
    """Speech with macOS ``say``, converted to 16 kHz mono 16-bit little-endian WAV."""
    aiff, wav = directory / f"{name}.aiff", directory / f"{name}.wav"
    subprocess.run(["say", "-v", voice, "-o", str(aiff), text], check=True)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(aiff), str(wav)],
                   check=True)
    return wav


def read_pcm(path: Path) -> bytes:
    with wave.open(str(path), "rb") as handle:
        if (handle.getframerate(), handle.getnchannels(), handle.getsampwidth()) != (16000, 1, 2):
            raise SystemExit(f"{path}: needs 16 kHz, mono, 16-bit (afconvert -f WAVE -d LEI16@16000 -c 1)")
        return handle.readframes(handle.getnframes())


async def check(label: str, pcm: bytes, hint: str | None, expected: str | None) -> None:
    stt = GeminiStt()
    started = time.monotonic()
    try:
        heard = await stt.transcribe(pcm, hint)
    except (ProviderUnavailable, ProviderFailed) as exc:
        print(f"{label:9} FAILED  {exc}")
        return
    ms = int((time.monotonic() - started) * 1000)
    seconds = len(pcm) / 32000
    print(f"{label:9} {ms:5d} ms  audio {seconds:4.1f}s  hint={hint}  heard={heard.text!r}"
          + (f"\n{'':9} said ={expected!r}" if expected else ""))


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("wavs", nargs="*", type=Path, help="16 kHz mono 16-bit WAV files")
    parser.add_argument("--hint", default=None, help="language hint: en-IN | hi-IN | hinglish")
    args = parser.parse_args()
    if not has_gemini_api_key():
        raise SystemExit("GEMINI_API_KEY is not set (put it in .env)")
    print(f"model: {ADK_TEXT_MODEL}")
    if args.wavs:
        for path in args.wavs:
            await check(path.name, read_pcm(path), args.hint, None)
        return
    with tempfile.TemporaryDirectory() as tmp:
        for label, voice, text, hint in SAMPLES:
            wav = make_sample(voice, text, Path(tmp), label)
            await check(label, read_pcm(wav), hint, text)


if __name__ == "__main__":
    asyncio.run(main())
