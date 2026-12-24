"""Benchmark all 8 configured Gemini Live voices on identical Telugu hospital prompts.

Saves real playable MP3 clips into logs/voice_bench/<voice>.mp3 and reports
measured TTFA (ms), audio duration (s), byte size, and transcript.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
load_dotenv(ROOT / ".env")

from google.genai import types

from server.gemini_session import DEFAULT_MODEL, build_live_config, create_genai_client
from server.prompt_loader import load_business_config
from server.recorder import find_ffmpeg
from server.tenglish import telugu_to_tenglish

OUT_DIR = ROOT / "logs" / "voice_bench"
OUT_DIR.mkdir(parents=True, exist_ok=True)

TEST_LINE = (
    "Speak this exact sentence naturally like a calm Hyderabad hospital receptionist, "
    "with no extra words: 'Hello, Yashoda Hospitals Secunderabad. Padi nimishalu mundu raandi, "
    "registration ki easy ga untundhi.'"
)


def save_pcm24k_mp3(pcm_bytes: bytes, out_path: Path) -> None:
    ffmpeg = find_ffmpeg()
    with tempfile.TemporaryDirectory() as tmp:
        wav_path = Path(tmp) / "clip.wav"
        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(24000)
            wf.writeframes(pcm_bytes)
        if ffmpeg:
            subprocess.run(
                [ffmpeg, "-y", "-loglevel", "error", "-i", str(wav_path), "-codec:a", "libmp3lame", "-qscale:a", "4", str(out_path)],
                check=True,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            shutil.copy2(wav_path, out_path.with_suffix(".wav"))


async def bench_one(client, voice: str) -> dict:
    config = build_live_config(voice_name=voice, call_direction="inbound")
    pcm = bytearray()
    chunks: list[str] = []
    t0 = time.perf_counter()
    ttfa_ms = None
    try:
        async with client.aio.live.connect(model=DEFAULT_MODEL, config=config) as session:
            await session.send_realtime_input(text=TEST_LINE)
            async for resp in session.receive():
                sc = resp.server_content
                if not sc:
                    continue
                if sc.output_transcription and sc.output_transcription.text:
                    chunks.append(sc.output_transcription.text.strip())
                if sc.model_turn and sc.model_turn.parts:
                    for p in sc.model_turn.parts:
                        if p.inline_data and p.inline_data.data:
                            data = p.inline_data.data
                            if ttfa_ms is None and len(data) > 4:
                                ttfa_ms = round((time.perf_counter() - t0) * 1000)
                            pcm.extend(data)
                if sc.turn_complete:
                    break
        out_file = OUT_DIR / f"{voice}.mp3"
        save_pcm24k_mp3(bytes(pcm), out_file)
        dur_s = round(len(pcm) / (24000 * 2), 2)
        return {
            "voice": voice,
            "ok": True,
            "ttfa_ms": ttfa_ms,
            "audio_s": dur_s,
            "file": str(out_file.relative_to(ROOT)),
            "transcript": telugu_to_tenglish(" ".join(chunks)),
        }
    except Exception as exc:
        return {"voice": voice, "ok": False, "error": f"{type(exc).__name__}: {exc}"}


async def main() -> int:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("ERROR: GEMINI_API_KEY missing")
        return 1
    biz = load_business_config()
    voices = biz.get("voice", {}).get("options", ["te-in-techagent-7"])
    client = create_genai_client(api_key)

    print(f"Benchmarking {len(voices)} voices on {DEFAULT_MODEL}...\n")
    print(f"{'Voice':22s} | {'TTFA (ms)':9s} | {'Dur (s)':7s} | Status | Transcript")
    print("-" * 100)
    for v in voices:
        r = await bench_one(client, v)
        if r["ok"]:
            print(f"{v:22s} | {str(r['ttfa_ms']):>9s} | {r['audio_s']:>7.2f} | OK     | {r['transcript'][:55]}")
        else:
            print(f"{v:22s} | {'—':>9s} | {'—':>7s} | FAIL   | {r['error'][:55]}")
    print(f"\nSaved MP3 clips in: {OUT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
