"""FastAPI WebSocket bridge: Browser mic <-> Gemini Live (gemini-live-1) <-> Browser speaker.

Authoritative backend for:
- Inbound / outbound call direction detection (runtime query param, default inbound)
- Explicit structured CallState (server/call_state.py)
- Transaction-safe booking & Asia/Kolkata date/time validation (server/tools.py)
- Immediate call termination (end_call tool + backend intent detector)
- Accurate end-to-end audible latency measurement (no mid-turn 2 ms artifacts)
- Automatic session resumption reconnect on GoAway or transient WS drops
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import time
import uuid
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from google.genai import types

from server.audio_health import AudioHealthMonitor
from server.call_state import CallState, detect_language, is_short_acknowledgement, is_wait_request
from server.doctor_search import load_doctors
from server.gemini_session import DEFAULT_MODEL, build_live_config, create_genai_client
from server.prompt_loader import load_business_config
from server.recorder import CallRecorder
from server.tenglish import telugu_to_tenglish
from server.tools import execute_tool

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
# Pre-warm doctor index cache at startup so first search_doctors call is <1 ms
load_doctors()

PHONE_MASK_RE = re.compile(r"\b\d{6,}\b")
LOGS_DIR = ROOT / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)
MAX_RECONNECTS = 3

app = FastAPI(title="Sravani · Yashoda Hospitals Secunderabad")


def _mask_phones(text: str) -> str:
    return PHONE_MASK_RE.sub(lambda m: m.group(0)[:2] + "****" + m.group(0)[-2:], text)


def _percentile(samples: list[int], pct: float) -> int | None:
    if not samples:
        return None
    s = sorted(samples)
    idx = min(len(s) - 1, max(0, int(round((pct / 100.0) * (len(s) - 1)))))
    return s[idx]


def _friendly_error(exc: Exception) -> str:
    msg = str(exc)
    if "401" in msg or "API_KEY_INVALID" in msg or "API key" in msg:
        return "Invalid GEMINI_API_KEY. Check voice-agent/.env and restart."
    if "429" in msg or "RESOURCE_EXHAUSTED" in msg or "quota" in msg.lower():
        return "Rate limit reached (429). Wait a few seconds and retry."
    if "404" in msg:
        return "Model not found on v1beta. Check GEMINI_MODEL in .env."
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "Connection timed out reaching Gemini Live. Check internet and click Start again."
    return f"Connection error: {type(exc).__name__}"


@app.get("/api/config")
async def get_config():
    biz = load_business_config()
    voice_cfg = biz.get("voice", {})
    return {
        "agent_name": biz.get("agent_name", "Sravani"),
        "company": biz.get("company", "Yashoda Hospitals, Secunderabad"),
        "default_voice": voice_cfg.get("default", "te-in-csagent-5"),
        "voices": voice_cfg.get("options", ["te-in-csagent-5"]),
        "model": os.getenv("GEMINI_MODEL", DEFAULT_MODEL),
        "default_direction": "inbound",
        "supported_languages": biz.get("supported_languages", ["te", "hi", "ta", "en"]),
        "vad_silence_ms": biz.get("vad", {}).get("silence_duration_ms", 600),
    }


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        await ws.send_json(
            {"type": "error", "message": "GEMINI_API_KEY missing in voice-agent/.env"}
        )
        await ws.close()
        return

    voice = ws.query_params.get("voice") or None
    direction = "outbound" if ws.query_params.get("direction", "inbound").lower() == "outbound" else "inbound"
    model = os.getenv("GEMINI_MODEL", DEFAULT_MODEL).strip()
    biz = load_business_config()

    call_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:10]
    state = CallState(call_direction=direction, call_status="CONNECTING")
    recorder = CallRecorder(call_id=call_id, logs_dir=LOGS_DIR)
    health = AudioHealthMonitor(expected_sr=24000)
    recovery_events: list[dict] = []
    turn_id = 0
    transcript_log: list[dict] = []
    latency_samples: list[int] = []
    interruption_stop_samples: list[int] = []
    current_turn = {"role": None, "text": "", "raw": ""}
    resumption_handle: str | None = None
    reconnect_count = 0
    caller_ended = False
    greeted = False
    end_after_turn = False

    def _flush_turn(interrupted: bool = False) -> None:
        if current_turn["role"] and current_turn["text"].strip():
            entry = {
                "role": current_turn["role"],
                "tenglish": current_turn["text"].strip(),
                "raw": current_turn["raw"].strip(),
            }
            if interrupted:
                entry["interrupted"] = True
                if current_turn["role"] == "assistant":
                    state.record_interruption(current_turn["text"])
            elif current_turn["role"] == "assistant":
                state.last_audible_agent_response = current_turn["text"].strip()
            transcript_log.append(entry)
        current_turn["role"] = None
        current_turn["text"] = ""
        current_turn["raw"] = ""

    def _append_log(role: str, raw_text: str, ten_text: str) -> None:
        if current_turn["role"] == role:
            sep = "" if raw_text.startswith((".", ",", "!", "?")) else " "
            current_turn["text"] += sep + ten_text
            current_turn["raw"] += sep + raw_text
        else:
            _flush_turn()
            current_turn["role"] = role
            current_turn["text"] = ten_text
            current_turn["raw"] = raw_text

    async def safe_send_json(payload: dict) -> None:
        with contextlib.suppress(Exception):
            await ws.send_json(payload)

    async def safe_send_bytes(data: bytes) -> None:
        with contextlib.suppress(Exception):
            await ws.send_bytes(data)

    client = create_genai_client(api_key)
    await safe_send_json({"type": "status", "state": "connecting"})

    try:
        while not caller_ended:
            config = build_live_config(
                voice_name=voice,
                resumption_handle=resumption_handle,
                biz=biz,
                call_direction=direction,
            )
            # Latency tracking fixed: only record latency for a NEW model turn after user speech
            awaiting_new_model_audio = False
            user_last_speech_at: float | None = None
            model_audio_started_in_turn = False
            needs_reconnect = False

            async with client.aio.live.connect(model=model, config=config) as session:
                state.call_status = "ACTIVE"
                await safe_send_json({"type": "status", "state": "listening"})

                if not greeted:
                    greeted = True
                    greeting_prompt = (
                        "Inbound call just connected. Greet naturally in one short sentence without asking permission to speak: 'Hello, Yashoda Hospitals Secunderabad. Sravani maatlaadutunnaanu, cheppandi?'"
                        if direction == "inbound"
                        else "Outbound call just connected. Say warmly: 'Hello, Yashoda Hospitals Secunderabad nunchi Sravani maatlaadutunnaanu. Appointment gurinchi ippudu maatlaadochaa?' Do not assume an existing booking."
                    )
                    await session.send_realtime_input(text=greeting_prompt)

                async def recv_from_gemini() -> None:
                    nonlocal awaiting_new_model_audio, user_last_speech_at, model_audio_started_in_turn
                    nonlocal resumption_handle, needs_reconnect, caller_ended, end_after_turn, turn_id
                    while True:
                        async for response in session.receive():
                            if response.session_resumption_update:
                                upd = response.session_resumption_update
                                if upd.new_handle:
                                    resumption_handle = upd.new_handle

                            if response.go_away:
                                needs_reconnect = True
                                await safe_send_json(
                                    {"type": "info", "message": "Refreshing connection seamlessly..."}
                                )
                                return

                            if response.tool_call and response.tool_call.function_calls:
                                # Notify client to pause silence timers while tool executes
                                await safe_send_json({"type": "tool_busy", "busy": True})
                                func_responses = []
                                for fc in response.tool_call.function_calls:
                                    args = dict(fc.args or {})
                                    # Fill active doctor from authoritative CallState if omitted
                                    if (
                                        fc.name in {"get_consultation_fee", "get_doctor_schedule", "get_doctor_details"}
                                        and not str(args.get("doctor_name", "")).strip()
                                        and state.doctor_name
                                    ):
                                        args["doctor_name"] = state.doctor_name
                                    t_tool = time.perf_counter()
                                    result = execute_tool(fc.name, args)
                                    tool_ms = round((time.perf_counter() - t_tool) * 1000, 2)
                                    state.observe_tool(fc.name, args, result)
                                    transcript_log.append(
                                        {
                                            "role": "tool",
                                            "name": fc.name,
                                            "argument_fields": sorted(args),
                                            "tool_ms": tool_ms,
                                            "status": result.get("status"),
                                        }
                                    )
                                    await safe_send_json(
                                        {"type": "info", "message": f"Checked: {fc.name} ({tool_ms} ms)"}
                                    )
                                    if fc.name == "end_call":
                                        end_after_turn = True
                                        state.termination_requested = True
                                    func_responses.append(
                                        types.FunctionResponse(
                                            id=fc.id,
                                            name=fc.name,
                                            response={"result": result},
                                        )
                                    )
                                await session.send_tool_response(function_responses=func_responses)
                                await safe_send_json({"type": "tool_busy", "busy": False})
                                continue

                            sc = response.server_content
                            if not sc:
                                continue

                            if sc.interrupted:
                                model_audio_started_in_turn = False
                                recorder.truncate_agent_on_interrupt()
                                _flush_turn(interrupted=True)
                                await safe_send_json({"type": "interrupted"})
                                await safe_send_json({"type": "status", "state": "listening"})

                            if sc.input_transcription and sc.input_transcription.text:
                                raw = _mask_phones(sc.input_transcription.text.strip())
                                if raw:
                                    ten = telugu_to_tenglish(raw)
                                    prev_lang = state.active_language
                                    if getattr(sc.input_transcription, "finished", False):
                                        state.observe_user_utterance((current_turn["text"] + " " + ten).strip() if current_turn["role"] == "user" else ten)
                                    else:
                                        state.active_language = detect_language(raw, current=state.active_language)
                                        if is_wait_request(ten):
                                            state.silence_state = "WAITING_CALLER"
                                    _append_log("user", raw, ten)
                                    if not is_short_acknowledgement(ten):
                                        user_last_speech_at = time.perf_counter()
                                        awaiting_new_model_audio = True
                                    await safe_send_json(
                                        {
                                            "type": "user_transcript",
                                            "text": ten,
                                            "language": state.active_language,
                                            "wait_requested": state.silence_state == "WAITING_CALLER",
                                            "termination_requested": state.termination_requested,
                                        }
                                    )
                                    if state.active_language != prev_lang:
                                        await safe_send_json(
                                            {"type": "language", "code": state.active_language}
                                        )
                                    # Backend safety net: if caller asked to cut call, terminate after short farewell
                                    if state.termination_requested and not end_after_turn and getattr(sc.input_transcription, "finished", False):
                                        end_after_turn = True

                            if sc.output_transcription and sc.output_transcription.text:
                                raw = _mask_phones(sc.output_transcription.text.strip())
                                if raw:
                                    ten = telugu_to_tenglish(raw)
                                    glitch_reason = health.inspect_transcript(ten, turn_id)
                                    if glitch_reason:
                                        # Immediately flush corrupted playback & recover cleanly
                                        model_audio_started_in_turn = False
                                        recorder.truncate_agent_on_interrupt()
                                        _flush_turn(interrupted=True)
                                        await safe_send_json({"type": "interrupted"})
                                        await safe_send_json(
                                            {"type": "info", "message": "Audio glitch detected — recovering..."}
                                        )
                                        recovery_events.append(
                                            {
                                                "turn_id": turn_id,
                                                "reason": glitch_reason,
                                                "action": "flush_and_recover",
                                                "result": "sent_recovery_prompt",
                                            }
                                        )
                                        await session.send_realtime_input(
                                            text=(
                                                "Your previous audio output glitched. Stop and respond briefly "
                                                "and clearly in the caller's current language to their last request without "
                                                "repeating any completed booking action."
                                            )
                                        )
                                        continue
                                    _append_log("assistant", raw, ten)
                                    await safe_send_json(
                                        {"type": "assistant_transcript", "text": ten}
                                    )

                            if sc.model_turn and sc.model_turn.parts:
                                for part in sc.model_turn.parts:
                                    if part.inline_data and part.inline_data.data:
                                        audio_bytes = part.inline_data.data
                                        if (
                                            not model_audio_started_in_turn
                                            and len(audio_bytes) <= 4
                                            and all(b == 0 for b in audio_bytes)
                                        ):
                                            continue
                                        health.inspect_pcm24k(audio_bytes)
                                        if not model_audio_started_in_turn:
                                            model_audio_started_in_turn = True
                                            latency_ms = None
                                            if awaiting_new_model_audio and user_last_speech_at is not None:
                                                raw_ms = round(
                                                    (time.perf_counter() - user_last_speech_at) * 1000
                                                )
                                                # Ignore impossible <50 ms overlaps caused by streaming chunk race
                                                if raw_ms >= 50:
                                                    latency_ms = raw_ms
                                                    latency_samples.append(latency_ms)
                                                awaiting_new_model_audio = False
                                                user_last_speech_at = None
                                            await safe_send_json(
                                                {"type": "status", "state": "speaking"}
                                            )
                                            if latency_ms is not None:
                                                await safe_send_json(
                                                    {"type": "latency", "ms": latency_ms}
                                                )
                                        recorder.add_agent_pcm16(audio_bytes)
                                        await safe_send_bytes(audio_bytes)

                            if sc.turn_complete:
                                turn_id += 1
                                model_audio_started_in_turn = False
                                _flush_turn()
                                if end_after_turn:
                                    state.call_status = "ENDED"
                                    caller_ended = True
                                    await safe_send_json({"type": "call_ended", "reason": "caller_requested"})
                                    return
                                await safe_send_json({"type": "turn_complete"})
                                await safe_send_json({"type": "status", "state": "listening"})

                async def recv_from_browser() -> None:
                    nonlocal caller_ended
                    while True:
                        message = await ws.receive()
                        if message.get("type") == "websocket.disconnect":
                            caller_ended = True
                            break
                        if message.get("bytes") is not None:
                            pcm = message["bytes"]
                            if pcm and not end_after_turn:
                                recorder.add_user_pcm16(pcm)
                                await session.send_realtime_input(
                                    audio=types.Blob(data=pcm, mime_type="audio/pcm;rate=16000")
                                )
                        elif message.get("text"):
                            event = json.loads(message["text"])
                            kind = event.get("type")
                            if kind == "mute":
                                await session.send_realtime_input(audio_stream_end=True)
                            elif kind == "end":
                                state.call_status = "ENDED"
                                caller_ended = True
                                break
                            elif kind == "interruption_metric":
                                ms = event.get("stop_ms")
                                if isinstance(ms, (int, float)) and 0 <= ms <= 5000:
                                    interruption_stop_samples.append(round(ms))
                            elif kind == "prompt" and not state.termination_requested and not end_after_turn:
                                text = str(event.get("text", "")).strip()
                                if text:
                                    await session.send_realtime_input(text=text)

                t_gemini = asyncio.create_task(recv_from_gemini())
                t_browser = asyncio.create_task(recv_from_browser())
                done, pending = await asyncio.wait(
                    {t_gemini, t_browser}, return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
                for task in done:
                    exc = task.exception()
                    if exc and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                        print(f"[WS {call_id}] Error in task: {type(exc).__name__}: {exc}", flush=True)
                        # Only reconnect on network/API errors, never swallow Python bugs
                        if isinstance(exc, (TypeError, NameError, UnboundLocalError, AttributeError, KeyError)):
                            raise exc
                        if resumption_handle and reconnect_count < MAX_RECONNECTS and not caller_ended:
                            needs_reconnect = True
                        else:
                            raise exc

            if needs_reconnect and not caller_ended and resumption_handle and reconnect_count < MAX_RECONNECTS:
                reconnect_count += 1
                await asyncio.sleep(0.3)
                continue
            break

    except WebSocketDisconnect:
        pass
    except Exception as exc:
        await safe_send_json({"type": "error", "message": _friendly_error(exc)})
    finally:
        _flush_turn()
        state.call_status = "ENDED"
        audio_file: str | None = None
        with contextlib.suppress(Exception):
            audio_file = await asyncio.to_thread(recorder.save_mp3)
        if transcript_log or audio_file:
            log_path = LOGS_DIR / f"call-{call_id}.json"
            with contextlib.suppress(Exception):
                log_path.write_text(
                    json.dumps(
                        {
                            "call_id": call_id,
                            "audio_file": audio_file,
                            "model": model,
                            "voice": voice or biz.get("voice", {}).get("default", "te-in-csagent-5"),
                            "metrics": {
                                "avg_response_ms": (
                                    round(sum(latency_samples) / len(latency_samples))
                                    if latency_samples
                                    else None
                                ),
                                "p50_response_ms": _percentile(latency_samples, 50),
                                "p95_response_ms": _percentile(latency_samples, 95),
                                "min_response_ms": min(latency_samples) if latency_samples else None,
                                "max_response_ms": max(latency_samples) if latency_samples else None,
                                "samples_ms": latency_samples,
                                "interruption_stop_ms": interruption_stop_samples,
                                "reconnect_count": reconnect_count,
                            },
                            "state": state.snapshot(),
                            "audio_health": health.summary(),
                            "recovery_events": recovery_events,
                            "has_resumption_handle": bool(resumption_handle),
                            "transcript": transcript_log,
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
        with contextlib.suppress(Exception):
            await ws.close()


web_dir = ROOT / "web"
app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")


@app.get("/")
async def index():
    return FileResponse(str(web_dir / "index.html"))
