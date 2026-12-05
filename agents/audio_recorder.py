"""Call audio recorder for live Gemini Voice Studio and Twilio Media Streams.

Stores chronological 16 kHz mono 16-bit PCM WAV files at
`var/recordings/{voice_session_id}.wav` so human evaluators can replay the
exact call audio alongside the transcript when rating and assessing sessions.
"""
from __future__ import annotations

import array
import logging
import re
import wave
from pathlib import Path

from cms.core.config import VAR_DIR

logger = logging.getLogger(__name__)
RECORDINGS_DIR = VAR_DIR / "recordings"
TARGET_SAMPLE_RATE = 16000


def recording_path(session_id: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9._-]", "_", session_id or "unknown")
    return RECORDINGS_DIR / f"{safe}.wav"


def _resample_pcm16(pcm_bytes: bytes, src_rate: int, dst_rate: int = TARGET_SAMPLE_RATE) -> bytes:
    """Linear-interpolation resampler for signed 16-bit little-endian mono PCM."""
    if not pcm_bytes or src_rate == dst_rate or src_rate <= 0:
        return pcm_bytes
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable < 2:
        return b""
    samples = array.array("h")
    samples.frombytes(pcm_bytes[:usable])
    n_in = len(samples)
    if n_in == 0:
        return b""
    n_out = max(1, int(round(n_in * dst_rate / src_rate)))
    ratio = (n_in - 1) / max(1, n_out - 1) if n_out > 1 else 0.0
    out = array.array("h", [0] * n_out)
    for i in range(n_out):
        pos = i * ratio
        idx = int(pos)
        frac = pos - idx
        s0 = samples[idx]
        s1 = samples[idx + 1] if idx + 1 < n_in else s0
        val = int(round(s0 + (s1 - s0) * frac))
        if val > 32767:
            val = 32767
        elif val < -32768:
            val = -32768
        out[i] = val
    return out.tobytes()


def parse_pcm_rate(mime_type: str | None, default: int = 24000) -> int:
    if not mime_type:
        return default
    m = re.search(r"rate=(\d+)", mime_type)
    return int(m.group(1)) if m else default


class CallAudioRecorder:
    """Accumulates customer + agent PCM chunks with O(1) append (zero event-loop
    blocking) and resamples/writes a 16 kHz mono WAV file on finalize()."""

    def __init__(self, session_id: str):
        self.session_id = session_id
        self._chunks: list[tuple[int, bytes]] = []
        self._total_bytes = 0

    def append_pcm16(self, pcm_bytes: bytes, *, sample_rate: int = TARGET_SAMPLE_RATE) -> None:
        if not pcm_bytes:
            return
        self._chunks.append((sample_rate, pcm_bytes))
        self._total_bytes += len(pcm_bytes)

    def finalize(self) -> Path | None:
        if self._total_bytes <= 0:
            return None
        try:
            RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
            path = recording_path(self.session_id)
            with wave.open(str(path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)  # 16-bit PCM
                wf.setframerate(TARGET_SAMPLE_RATE)
                for src_rate, raw in self._chunks:
                    norm = _resample_pcm16(raw, src_rate, TARGET_SAMPLE_RATE)
                    if norm:
                        wf.writeframes(norm)
            return path
        except Exception as exc:
            logger.warning("Failed to write call recording for %s: %s", self.session_id, exc)
            return None
