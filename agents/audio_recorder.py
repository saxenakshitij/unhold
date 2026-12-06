"""Call audio recorder for live Gemini Voice Studio and Twilio Media Streams.

Records caller and agent audio on two independent time-stamped tracks with O(1)
append (zero event-loop blocking), then resamples and mixes both tracks onto a
shared 16 kHz mono 16-bit PCM timeline on finalize() so playback is one smooth,
continuous audio stream without mic/agent interleaving stutter.
"""
from __future__ import annotations

import array
import logging
import re
import time
import wave
from pathlib import Path

from cms.core.config import VAR_DIR

logger = logging.getLogger(__name__)
RECORDINGS_DIR = VAR_DIR / "recordings"
TARGET_SAMPLE_RATE = 16000
# Within a single speaker track, chunks arriving within this jitter window of the
# previous chunk's end are placed back-to-back seamlessly (no micro-gaps/clicks).
_CONTIGUOUS_GAP_SAMPLES = int(TARGET_SAMPLE_RATE * 0.20)
# Guardrail cap (60 minutes @ 16 kHz) to prevent runaway memory on rogue timestamps.
_MAX_RECORDING_SAMPLES = TARGET_SAMPLE_RATE * 3600


def recording_path(session_id: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9._-]", "_", session_id or "unknown")
    return RECORDINGS_DIR / f"{safe}.wav"


def _resample_pcm16_array(
    pcm_bytes: bytes, src_rate: int, dst_rate: int = TARGET_SAMPLE_RATE
) -> array.array:
    """Linear-interpolation resampler returning a signed 16-bit mono array."""
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable < 2 or src_rate <= 0:
        return array.array("h")
    samples = array.array("h")
    samples.frombytes(pcm_bytes[:usable])
    if src_rate == dst_rate:
        return samples
    n_in = len(samples)
    if n_in == 0:
        return array.array("h")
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
    return out


def _resample_pcm16(pcm_bytes: bytes, src_rate: int, dst_rate: int = TARGET_SAMPLE_RATE) -> bytes:
    """Backward-compatible bytes wrapper around _resample_pcm16_array."""
    return _resample_pcm16_array(pcm_bytes, src_rate, dst_rate).tobytes()


def parse_pcm_rate(mime_type: str | None, default: int = 24000) -> int:
    if not mime_type:
        return default
    m = re.search(r"rate=(\d+)", mime_type)
    return int(m.group(1)) if m else default


class CallAudioRecorder:
    """Two-track (caller + agent) wall-clock audio recorder.

    append_pcm16() is O(1) (no resampling on the event loop). finalize() places
    each track contiguously along the call timeline and mixes both into a single
    smooth 16 kHz mono WAV file.
    """

    def __init__(self, session_id: str):
        self.session_id = session_id
        self._t0: float | None = None
        self._tracks: dict[str, list[tuple[float, int, bytes]]] = {
            "caller": [],
            "agent": [],
        }
        self._total_bytes = 0

    def append_pcm16(
        self,
        pcm_bytes: bytes,
        *,
        sample_rate: int = TARGET_SAMPLE_RATE,
        track: str = "caller",
    ) -> None:
        if not pcm_bytes:
            return
        now = time.monotonic()
        if self._t0 is None:
            self._t0 = now
        offset_s = max(0.0, now - self._t0)
        bucket = self._tracks.setdefault(track, [])
        bucket.append((offset_s, sample_rate, pcm_bytes))
        self._total_bytes += len(pcm_bytes)

    def _build_mixed_samples(self) -> array.array:
        # Place each track's resampled chunks onto its own contiguous timeline.
        placed: list[tuple[int, array.array]] = []
        total_len = 0

        for chunks in self._tracks.values():
            if not chunks:
                continue
            cursor = 0
            started = False
            for offset_s, src_rate, raw in chunks:
                samples = _resample_pcm16_array(raw, src_rate, TARGET_SAMPLE_RATE)
                if not samples:
                    continue
                wall_pos = int(round(offset_s * TARGET_SAMPLE_RATE))
                if not started:
                    pos = wall_pos
                    started = True
                elif wall_pos > cursor + _CONTIGUOUS_GAP_SAMPLES:
                    # Real conversational pause on this track
                    pos = wall_pos
                else:
                    # Continuous speech stream: place strictly back-to-back
                    # so network/packet jitter never introduces gaps or stutter.
                    pos = cursor
                if pos >= _MAX_RECORDING_SAMPLES:
                    break
                end_pos = min(pos + len(samples), _MAX_RECORDING_SAMPLES)
                if end_pos < pos + len(samples):
                    samples = samples[: end_pos - pos]
                placed.append((pos, samples))
                cursor = end_pos
                if end_pos > total_len:
                    total_len = end_pos

        if total_len <= 0:
            return array.array("h")

        # Mix all tracks into a 32-bit accumulator, then clamp cleanly to int16.
        mix = array.array("i", [0] * total_len)
        for start, samples in placed:
            for idx, val in enumerate(samples):
                mix[start + idx] += val

        out = array.array("h", [0] * total_len)
        for i, val in enumerate(mix):
            if val > 32767:
                out[i] = 32767
            elif val < -32768:
                out[i] = -32768
            else:
                out[i] = val
        return out

    def finalize(self) -> Path | None:
        if self._total_bytes <= 0:
            return None
        try:
            RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
            path = recording_path(self.session_id)
            mixed = self._build_mixed_samples()
            if not mixed:
                return None
            with wave.open(str(path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)  # 16-bit PCM
                wf.setframerate(TARGET_SAMPLE_RATE)
                wf.writeframes(mixed.tobytes())
            return path
        except Exception as exc:
            logger.warning("Failed to write call recording for %s: %s", self.session_id, exc)
            return None
