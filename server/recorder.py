"""Full-call MP3 recorder mixing caller (16 kHz PCM16) and Sravani (24 kHz PCM16).

- Zero extra Python dependencies (uses stdlib array + wave + installed ffmpeg).
- Preserves real conversation timeline accurately using wall-clock monotonic offsets.
- Prevents _user_cursor from drifting ahead of wall-clock time (fixes false overlap in MP3).
- Schedules agent playback cursor sequentially so streamed 24 kHz chunks never overlap
  each other inside the recording, and trims unplayed agent tail on interruption.
- Tracks synchronized timeline metrics (speech durations, overlap_ms, discarded tail ms).
- Automatically locates ffmpeg on PATH or in Windows WinGet Packages directory.
"""

from __future__ import annotations

import array
import os
import shutil
import subprocess
import tempfile
import time
import wave
from pathlib import Path

MIX_SR = 24000
USER_SR = 16000


def find_ffmpeg() -> str | None:
    on_path = shutil.which("ffmpeg")
    if on_path:
        return on_path
    local_app = os.getenv("LOCALAPPDATA", "")
    if local_app:
        pkg_root = Path(local_app) / "Microsoft" / "WinGet" / "Packages"
        if pkg_root.is_dir():
            for exe in pkg_root.rglob("ffmpeg.exe"):
                return str(exe)
    return None


def _resample_16k_to_24k(pcm_16k: bytes) -> array.array:
    """Fast 2:3 linear resampling from 16 kHz mono int16 PCM to 24 kHz mono int16."""
    src = array.array("h")
    src.frombytes(pcm_16k[: len(pcm_16k) - (len(pcm_16k) % 2)])
    n = len(src)
    if n == 0:
        return array.array("h")
    out_len = (n * 3) // 2
    dst = array.array("h", [0]) * out_len
    for i in range(out_len):
        pos = i * 2.0 / 3.0
        idx = int(pos)
        if idx + 1 < n:
            frac = pos - idx
            val = src[idx] * (1.0 - frac) + src[idx + 1] * frac
        else:
            val = src[n - 1]
        if val > 32767:
            val = 32767
        elif val < -32768:
            val = -32768
        dst[i] = int(val)
    return dst


def compute_pcm16_rms(pcm: bytes) -> float:
    """Compute normalized RMS amplitude [0.0, 1.0] for mono int16 PCM."""
    n = len(pcm) // 2
    if n == 0:
        return 0.0
    src = array.array("h")
    src.frombytes(pcm[: n * 2])
    step = 4 if n >= 64 else 1
    sum_sq = 0.0
    count = 0
    for i in range(0, n, step):
        s = src[i] / 32768.0
        sum_sq += s * s
        count += 1
    return (sum_sq / count) ** 0.5 if count else 0.0


class CallRecorder:
    """Records both sides of a live call and saves a single mixed MP3 file."""

    def __init__(self, call_id: str, logs_dir: Path) -> None:
        self.call_id = call_id
        self.logs_dir = logs_dir
        self._t0 = time.monotonic()
        self._user_segments: list[tuple[int, array.array]] = []
        self._agent_segments: list[tuple[int, array.array]] = []
        self._user_cursor = 0
        self._agent_cursor = 0
        self._has_audio = False
        self.stale_audio_discarded_ms: float = 0.0
        self.customer_voiced_ms: float = 0.0
        self.assistant_played_ms: float = 0.0
        self.user_cursor_resyncs: int = 0

    def _now_sample(self) -> int:
        return max(0, int((time.monotonic() - self._t0) * MIX_SR))

    def add_user_pcm16(self, pcm_16k: bytes, *, voiced: bool | None = None) -> None:
        """Append caller 16 kHz mono PCM16 chunk anchored to wall-clock time.

        Clamps drift so _user_cursor NEVER runs >60 ms ahead of wall-clock `now`.
        This eliminates the false track overlap seen in call-20261225-021847.
        """
        if not pcm_16k or len(pcm_16k) < 2:
            return
        samples = _resample_16k_to_24k(pcm_16k)
        if not samples:
            return
        now = self._now_sample()
        max_jitter_gap = int(0.08 * MIX_SR)  # 80 ms late-jitter tolerance
        max_lead = int(0.06 * MIX_SR)        # 60 ms max lead ahead of wall clock
        if self._user_cursor > now + max_lead:
            start = now
            self.user_cursor_resyncs += 1
        elif self._user_cursor > 0 and 0 <= (now - self._user_cursor) < max_jitter_gap:
            start = self._user_cursor
        else:
            start = now
        self._user_segments.append((start, samples))
        self._user_cursor = start + len(samples)
        self._has_audio = True
        if voiced is True or (voiced is None and compute_pcm16_rms(pcm_16k) > 0.025):
            self.customer_voiced_ms += (len(samples) / MIX_SR) * 1000.0

    def add_agent_pcm16(self, pcm_24k: bytes) -> None:
        """Append Sravani 24 kHz mono PCM16 chunk sequentially (gap-free)."""
        if not pcm_24k or len(pcm_24k) < 2:
            return
        samples = array.array("h")
        samples.frombytes(pcm_24k[: len(pcm_24k) - (len(pcm_24k) % 2)])
        if not samples:
            return
        now = self._now_sample()
        # If cursor is slightly behind/ahead during same stream keep gap-free, else jump to now
        start = self._agent_cursor if self._agent_cursor > now else now
        self._agent_segments.append((start, samples))
        self._agent_cursor = start + len(samples)
        self.assistant_played_ms += (len(samples) / MIX_SR) * 1000.0
        self._has_audio = True

    def truncate_agent_on_interrupt(self) -> float:
        """Trim any unplayed agent audio tail beyond current wall-clock time.

        Returns discarded duration in milliseconds.
        """
        cutoff = self._now_sample()
        if self._agent_cursor <= cutoff:
            return 0.0
        discarded_samples = 0
        trimmed: list[tuple[int, array.array]] = []
        for start, seg in self._agent_segments:
            end = start + len(seg)
            if start >= cutoff:
                discarded_samples += len(seg)
                continue
            if end > cutoff:
                discarded_samples += end - cutoff
                trimmed.append((start, seg[: cutoff - start]))
            else:
                trimmed.append((start, seg))
        self._agent_segments = trimmed
        self._agent_cursor = cutoff
        discarded_ms = round((discarded_samples / MIX_SR) * 1000.0, 1)
        self.stale_audio_discarded_ms += discarded_ms
        self.assistant_played_ms = max(0.0, self.assistant_played_ms - discarded_ms)
        return discarded_ms

    def timeline_summary(self) -> dict:
        return {
            "customer_speech_duration_ms": round(self.customer_voiced_ms),
            "assistant_played_duration_ms": round(self.assistant_played_ms),
            "stale_audio_discarded_ms": round(self.stale_audio_discarded_ms),
            "user_cursor_resyncs": self.user_cursor_resyncs,
        }

    def save_mp3(self) -> str | None:
        """Mix caller + agent tracks into a single 24 kHz MP3 in logs/.

        Returns relative path string on success, or None if no audio / ffmpeg missing.
        """
        if not self._has_audio:
            return None

        total_len = 0
        for start, seg in self._user_segments:
            if start + len(seg) > total_len:
                total_len = start + len(seg)
        for start, seg in self._agent_segments:
            if start + len(seg) > total_len:
                total_len = start + len(seg)
        if total_len == 0:
            return None

        # Mix using signed 32-bit accumulator to prevent clipping
        mix = array.array("i", [0]) * total_len
        for start, seg in self._user_segments:
            for i, s in enumerate(seg):
                mix[start + i] += s
        for start, seg in self._agent_segments:
            for i, s in enumerate(seg):
                mix[start + i] += s

        out_pcm = array.array("h", [0]) * total_len
        for i, val in enumerate(mix):
            if val > 32767:
                out_pcm[i] = 32767
            elif val < -32768:
                out_pcm[i] = -32768
            else:
                out_pcm[i] = val

        self.logs_dir.mkdir(parents=True, exist_ok=True)
        mp3_path = self.logs_dir / f"call-{self.call_id}.mp3"
        ffmpeg = find_ffmpeg()

        with tempfile.TemporaryDirectory() as tmpdir:
            wav_path = Path(tmpdir) / f"call-{self.call_id}.wav"
            with wave.open(str(wav_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(MIX_SR)
                wf.writeframes(out_pcm.tobytes())

            if not ffmpeg:
                fallback = self.logs_dir / f"call-{self.call_id}.wav"
                shutil.copy2(wav_path, fallback)
                return str(fallback.relative_to(self.logs_dir.parent))

            subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(wav_path),
                    "-codec:a",
                    "libmp3lame",
                    "-qscale:a",
                    "4",
                    str(mp3_path),
                ],
                check=True,
                timeout=60,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        return str(mp3_path.relative_to(self.logs_dir.parent))
