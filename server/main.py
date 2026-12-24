"""FastAPI WebSocket bridge: Browser mic <-> Gemini Live (gemini-live-1) <-> Browser speaker.

Authoritative backend for:
- Inbound / outbound call direction detection (runtime query param, default inbound)
- Two-stage dynamic language state (provisional vs committed) + raw-script detection
- Mid-session send_context_update steering (TE/HI/TA/EN) preserving full call context
- Customer speech priority / playback-admission gate driven by real voiced frames
- Duplicate booking confirmation guard (one confirmation prompt per slot/turn)
- Transaction-safe booking & Asia/Kolkata date/time validation (server/tools.py)
- Multilingual call termination (end_call tool + backend intent detector)
- Accurate per-turn monotonic telemetry (speech start, last voiced frame, TTFA, played)
- Cross-language leakage & repeated-acknowledgement audit logging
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
from server.call_state import (
    CallState,
    classify_language_intent,
    is_ambiguous_time,
    is_short_acknowledgement,
    is_termination_intent,
    is_wait_request,
)
from server.doctor_search import load_doctors
from server.environment import get_environment_config
from server.gemini_session import DEFAULT_MODEL, build_live_config, create_genai_client
from server.prompt_loader import build_system_prompt, load_business_config
from server.recorder import CallRecorder, compute_pcm16_rms
from server.tenglish import to_roman_display
from server.tools import execute_tool

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
load_doctors()

PHONE_MASK_RE = re.compile(r"\b\d{6,}\b")
FAKE_BOOKING_CLAIM_RE = re.compile(
    r"(?:\bysh[\-\s]*[a-z0-9]{4,}\b|vai[\.\s]*es[\.\s]*hech|వై[\.\s]*ఎస్[\.\s]*హెచ్|"
    r"appointment\s+confirm\s+ayindi|booking\s+confirm\s+ayindi|अपॉइंटमेंट\s+कन्फर्म\s+हो\s+गया|அப்பாயிண்ட்மென்ட்\s+கன்ஃபார்ம்\s+ஆயிடுச்சு)",
    re.IGNORECASE,
)
CONFIRM_PROMPT_RE = re.compile(
    r"(?:confirm\s*(?:chey|ches|cheyy|kar|pann)|కన్ఫర్మ్\s*చేయ|कन्फर्म\s*कर|கன்ஃபர்ம்\s*பண்)",
    re.IGNORECASE,
)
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
        "vad_silence_ms": biz.get("vad", {}).get("silence_duration_ms", 1000),
        **get_environment_config().public_summary(),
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
    call_t0 = time.monotonic()
    state = CallState(call_direction=direction, call_status="CONNECTING")
    recorder = CallRecorder(call_id=call_id, logs_dir=LOGS_DIR)
    health = AudioHealthMonitor(expected_sr=24000)
    recovery_events: list[dict] = []
    language_update_events: list[dict] = []
    turn_metrics: list[dict] = []
    missing_latency_reasons: list[dict] = []
    turn_id = 0
    transcript_log: list[dict] = []
    latency_samples: list[int] = []
    interruption_stop_samples: list[int] = []
    current_turn = {"role": None, "text": "", "raw": ""}
    pending_user_raw = ""
    pending_user_ten = ""
    pending_user_finalized = True
    resumption_handle: str | None = None
    reconnect_count = 0
    caller_ended = False
    greeted = False
    end_after_turn = False
    last_sent_conv_state: str | None = None
    context_update_supported = True

    # Real-time speech / turn ownership telemetry
    customer_voice_active = False
    customer_speech_start_mono: float | None = None
    customer_last_voiced_mono: float | None = None
    user_barge_in_count = 0
    premature_agent_response_count = 0
    agent_speaking_now = False
    confirmation_sent_for_turn: dict[str, str] = {}
    current_turn_metric: dict | None = None

    def _rel_ms(mono_ts: float | None = None) -> int:
        ts = mono_ts if mono_ts is not None else time.monotonic()
        return max(0, round((ts - call_t0) * 1000))

    def _flush_turn(interrupted: bool = False) -> None:
        if current_turn["role"] and current_turn["text"].strip():
            role = current_turn["role"]
            ten_text = current_turn["text"].strip()
            raw_text = current_turn["raw"].strip()
            entry = {
                "role": role,
                "tenglish": ten_text,
                "raw": raw_text,
                "language": state.active_language,
                "turn_id": state.current_customer_turn_id,
            }
            if interrupted:
                entry["interrupted"] = True
                if role == "assistant":
                    state.record_interruption(ten_text)
            elif role == "assistant":
                state.observe_assistant_text(raw_text)
                state.last_audible_agent_response = ten_text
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

    async def emit_conv_state(new_state: str | None = None, *, recommended_wait_ms: int | None = None) -> None:
        nonlocal last_sent_conv_state
        if new_state:
            state.transition(new_state)  # type: ignore[arg-type]
        if state.conversation_state != last_sent_conv_state or recommended_wait_ms is not None:
            last_sent_conv_state = state.conversation_state
            payload: dict = {"type": "conv_state", "state": state.conversation_state}
            if recommended_wait_ms is not None:
                payload["recommended_wait_ms"] = recommended_wait_ms
            await safe_send_json(payload)

    async def push_language_context_update(session, reason: str) -> None:
        nonlocal context_update_supported
        if not state.language_switch_pending or state.termination_requested:
            return
        directive = state.language_directive()
        if context_update_supported:
            try:
                await session.send_context_update(
                    system_instruction=build_system_prompt(
                        biz,
                        call_direction=direction,
                        active_language=state.active_language,
                        state_context=directive,
                    )
                )
                language_update_events.append(
                    {
                        "turn_id": state.current_customer_turn_id,
                        "from": state.previous_language,
                        "to": state.active_language,
                        "reason": reason,
                        "method": "send_context_update",
                        "ok": True,
                    }
                )
            except Exception as exc:
                context_update_supported = False
                language_update_events.append(
                    {
                        "turn_id": state.current_customer_turn_id,
                        "from": state.previous_language,
                        "to": state.active_language,
                        "reason": reason,
                        "method": "send_context_update",
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
        state.acknowledge_language_switch()
        await safe_send_json(
            {
                "type": "language",
                "code": state.active_language,
                "previous": state.previous_language,
                "explicit": state.customer_language_preference == state.active_language,
            }
        )

    async def finalize_pending_user_turn(session, trigger: str) -> None:
        nonlocal pending_user_raw, pending_user_ten, pending_user_finalized, end_after_turn
        nonlocal current_turn_metric, customer_speech_start_mono, customer_last_voiced_mono
        if pending_user_finalized or not pending_user_raw.strip():
            return
        utterance_raw = pending_user_raw.strip()
        pending_user_finalized = True
        pending_user_raw = ""
        pending_user_ten = ""
        prev_lang = state.active_language
        # CRITICAL: pass RAW script (not transliterated!) so తెలుగులో / हिंदी में / தமிழ்ல match!
        assessment = state.observe_user_utterance(utterance_raw)
        await push_language_context_update(session, reason=f"final_{trigger}")
        if state.active_language != prev_lang and not state.language_switch_pending:
            await safe_send_json(
                {
                    "type": "language",
                    "code": state.active_language,
                    "previous": prev_lang,
                    "explicit": state.customer_language_preference == state.active_language,
                }
            )
        if state.termination_requested and not end_after_turn:
            end_after_turn = True
        # Start a new monotonic metric record for this eligible customer turn
        current_turn_metric = {
            "turn_id": state.current_customer_turn_id,
            "customer_speech_start_ms": _rel_ms(customer_speech_start_mono) if customer_speech_start_mono else None,
            "customer_last_voiced_ms": _rel_ms(customer_last_voiced_mono) if customer_last_voiced_mono else None,
            "semantic_endpoint_decision": assessment.status,
            "recommended_window_ms": assessment.recommended_window_ms,
            "first_audio_received_ms": None,
            "first_audio_played_ms": None,
            "tool_execution_ms": 0.0,
            "latency_ms": None,
            "missing_reason": None,
        }
        # Clear turn-scoped voiced timestamps so next turn never reuses stale values (fixes 024339 10.7s outlier)
        customer_speech_start_mono = None
        customer_last_voiced_mono = None
        turn_metrics.append(current_turn_metric)
        await emit_conv_state(recommended_wait_ms=assessment.recommended_window_ms)

    client = create_genai_client(api_key)
    await safe_send_json({"type": "status", "state": "connecting"})

    try:
        while not caller_ended:
            config = build_live_config(
                voice_name=voice,
                resumption_handle=resumption_handle,
                biz=biz,
                call_direction=direction,
                active_language=state.active_language,
                state_context=state.language_directive() if state.user_turn_count > 0 else "",
            )
            model_audio_started_in_turn = False
            needs_reconnect = False
            active_turn_generation = 0

            async with client.aio.live.connect(model=model, config=config) as session:
                state.call_status = "ACTIVE"
                await safe_send_json({"type": "status", "state": "listening"})
                await emit_conv_state("LISTENING")

                if not greeted:
                    greeted = True
                    greeting_prompt = (
                        "Inbound call just connected. Greet naturally in one short sentence without asking permission to speak: 'Hello, Yashoda Hospitals Secunderabad. Sravani maatlaadutunnaanu, cheppandi?'"
                        if direction == "inbound"
                        else "Outbound call just connected. Say warmly: 'Hello, Yashoda Hospitals Secunderabad nunchi Sravani maatlaadutunnaanu. Appointment gurinchi ippudu maatlaadochaa?' Do not assume an existing booking."
                    )
                    await session.send_realtime_input(text=greeting_prompt)

                async def recv_from_gemini() -> None:
                    nonlocal model_audio_started_in_turn, agent_speaking_now, premature_agent_response_count
                    nonlocal resumption_handle, needs_reconnect, caller_ended, end_after_turn, turn_id
                    nonlocal pending_user_raw, pending_user_ten, pending_user_finalized, active_turn_generation
                    nonlocal current_turn_metric, customer_speech_start_mono, customer_last_voiced_mono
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
                                await finalize_pending_user_turn(session, trigger="tool_call")
                                _flush_turn()
                                await emit_conv_state("TOOL_EXECUTION")
                                await safe_send_json({"type": "tool_busy", "busy": True})
                                func_responses = []
                                for fc in response.tool_call.function_calls:
                                    args = dict(fc.args or {})
                                    if (
                                        fc.name in {"get_consultation_fee", "get_doctor_schedule", "get_doctor_details"}
                                        and not str(args.get("doctor_name", "")).strip()
                                        and state.doctor_name
                                    ):
                                        args["doctor_name"] = state.doctor_name
                                    t_tool = time.perf_counter()
                                    result = execute_tool(fc.name, args)
                                    tool_ms = round((time.perf_counter() - t_tool) * 1000, 2)
                                    if current_turn_metric is not None:
                                        current_turn_metric["tool_execution_ms"] = round(
                                            current_turn_metric["tool_execution_ms"] + tool_ms, 2
                                        )
                                    state.observe_tool(fc.name, args, result)
                                    transcript_log.append(
                                        {
                                            "role": "tool",
                                            "name": fc.name,
                                            "argument_fields": sorted(args),
                                            "tool_ms": tool_ms,
                                            "status": result.get("status"),
                                            "language": state.active_language,
                                            "turn_id": state.current_customer_turn_id,
                                        }
                                    )
                                    await safe_send_json(
                                        {"type": "info", "message": f"Checked: {fc.name} ({tool_ms} ms)"}
                                    )
                                    if fc.name == "end_call":
                                        end_after_turn = True
                                        state.termination_requested = True
                                        await emit_conv_state("CALL_ENDING")
                                    func_responses.append(
                                        types.FunctionResponse(
                                            id=fc.id,
                                            name=fc.name,
                                            response={"result": result},
                                        )
                                    )
                                await session.send_tool_response(function_responses=func_responses)
                                await safe_send_json({"type": "tool_busy", "busy": False})
                                if not end_after_turn:
                                    await emit_conv_state("PROCESSING")
                                continue

                            sc = response.server_content
                            if not sc:
                                continue

                            if sc.interrupted:
                                model_audio_started_in_turn = False
                                agent_speaking_now = False
                                active_turn_generation += 1
                                state.stale_responses_discarded += 1
                                recorder.truncate_agent_on_interrupt()
                                _flush_turn(interrupted=True)
                                await emit_conv_state("INTERRUPTED")
                                await safe_send_json({"type": "interrupted", "turn_id": active_turn_generation})
                                await safe_send_json({"type": "status", "state": "listening"})

                            if sc.input_transcription and sc.input_transcription.text:
                                raw = _mask_phones(sc.input_transcription.text.strip())
                                if raw:
                                    ten = to_roman_display(raw)
                                    if pending_user_finalized:
                                        pending_user_raw = raw
                                        pending_user_ten = ten
                                        pending_user_finalized = False
                                    else:
                                        sep = "" if raw.startswith((".", ",", "!", "?")) else " "
                                        pending_user_raw = (pending_user_raw + sep + raw).strip()
                                        pending_user_ten = (pending_user_ten + sep + ten).strip()

                                    prev_lang = state.active_language
                                    # CRITICAL: use RAW script here too!
                                    intent, explicit_target = classify_language_intent(pending_user_raw)
                                    changed = state.update_language_from_text(
                                        pending_user_raw,
                                        is_final=bool(getattr(sc.input_transcription, "finished", False)),
                                    )
                                    if changed or (explicit_target is not None and intent in {"REQUEST", "COMPLAINT", "TRANSLATION"}):
                                        await push_language_context_update(session, reason=f"live_{intent.lower()}")

                                    if is_wait_request(pending_user_raw):
                                        state.silence_state = "WAITING_CALLER"
                                        await emit_conv_state("WAITING_FOR_CUSTOMER", recommended_wait_ms=30000)
                                    elif is_termination_intent(pending_user_raw):
                                        state.termination_requested = True
                                        end_after_turn = True
                                        model_audio_started_in_turn = False
                                        agent_speaking_now = False
                                        recorder.truncate_agent_on_interrupt()
                                        await emit_conv_state("CALL_ENDING", recommended_wait_ms=350)
                                        await safe_send_json({"type": "interrupted", "turn_id": active_turn_generation})
                                        await safe_send_json({"type": "call_ended", "reason": "caller_requested"})
                                    else:
                                        await emit_conv_state("CUSTOMER_SPEAKING")

                                    if is_ambiguous_time(pending_user_raw):
                                        await safe_send_json(
                                            {"type": "info", "message": "Clarify AM vs PM for bare hour."}
                                        )

                                    _append_log("user", raw, ten)

                                    if getattr(sc.input_transcription, "finished", False):
                                        await finalize_pending_user_turn(session, trigger="sdk_finished")

                                    await safe_send_json(
                                        {
                                            "type": "user_transcript",
                                            "text": ten,
                                            "language": state.active_language,
                                            "wait_requested": state.silence_state == "WAITING_CALLER",
                                            "termination_requested": state.termination_requested,
                                        }
                                    )
                                    if state.active_language != prev_lang and not state.language_switch_pending:
                                        await safe_send_json(
                                            {
                                                "type": "language",
                                                "code": state.active_language,
                                                "previous": prev_lang,
                                                "explicit": state.customer_language_preference == state.active_language,
                                            }
                                        )

                            if sc.output_transcription and sc.output_transcription.text:
                                await finalize_pending_user_turn(session, trigger="assistant_output")
                                raw = _mask_phones(sc.output_transcription.text.strip())
                                if raw:
                                    # HARD ANTI-HALLUCINATION GUARD: never allow fake YSH booking ID or confirmed claim
                                    # when authoritative state.booking_status != "CONFIRMED" or booking_reference is missing!
                                    if FAKE_BOOKING_CLAIM_RE.search(raw) and (
                                        state.booking_status != "CONFIRMED" or not state.booking_reference
                                    ):
                                        model_audio_started_in_turn = False
                                        agent_speaking_now = False
                                        active_turn_generation += 1
                                        recorder.truncate_agent_on_interrupt()
                                        _flush_turn(interrupted=True)
                                        recovery_events.append(
                                            {
                                                "turn_id": state.current_customer_turn_id,
                                                "reason": "hallucinated_booking_confirmation_blocked",
                                                "sample": raw[:120],
                                            }
                                        )
                                        await safe_send_json({"type": "interrupted", "turn_id": active_turn_generation})
                                        await session.send_realtime_input(
                                            text=(
                                                "STOP! The booking is NOT confirmed yet (no booking_reference exists). "
                                                "Do NOT invent any YSH booking ID! Say honestly in "
                                                f"{state.active_language} that you are completing the confirmation step now, "
                                                "and call prepare_booking then create_booking with confirmed=true."
                                            )
                                        )
                                        continue

                                    # Duplicate booking confirmation guard within the same turn
                                    if state.pending_confirmation_id and CONFIRM_PROMPT_RE.search(raw):
                                        key = f"{state.current_customer_turn_id}:{state.pending_confirmation_id}"
                                        if key in confirmation_sent_for_turn:
                                            state.duplicate_response_count += 1
                                            state.duplicate_ai_turns_blocked += 1
                                            recovery_events.append(
                                                {
                                                    "turn_id": state.current_customer_turn_id,
                                                    "reason": "duplicate_booking_confirmation",
                                                    "action": "suppressed_duplicate_confirmation",
                                                }
                                            )
                                            await safe_send_json({"type": "interrupted", "turn_id": active_turn_generation})
                                            continue
                                        confirmation_sent_for_turn[key] = raw
                                        state.confirmation_prompted_in_turn = True

                                    ten = to_roman_display(raw)
                                    glitch_reason = health.inspect_transcript(ten, turn_id)
                                    if glitch_reason:
                                        model_audio_started_in_turn = False
                                        agent_speaking_now = False
                                        active_turn_generation += 1
                                        recorder.truncate_agent_on_interrupt()
                                        _flush_turn(interrupted=True)
                                        await safe_send_json({"type": "interrupted", "turn_id": active_turn_generation})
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
                                                f"and clearly in {state.active_language} to the caller's last request without "
                                                "repeating any completed booking action."
                                            )
                                        )
                                        continue
                                    _append_log("assistant", raw, ten)
                                    await safe_send_json(
                                        {"type": "assistant_transcript", "text": ten, "language": state.active_language}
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
                                        # Customer speech priority gate: count premature audio arriving while caller is actively voicing
                                        if not model_audio_started_in_turn and customer_voice_active:
                                            premature_agent_response_count += 1
                                        health.inspect_pcm24k(audio_bytes)
                                        if not model_audio_started_in_turn:
                                            await finalize_pending_user_turn(session, trigger="assistant_audio")
                                            model_audio_started_in_turn = True
                                            agent_speaking_now = True
                                            now_mono = time.monotonic()
                                            latency_ms = None
                                            if current_turn_metric is not None and current_turn_metric["first_audio_received_ms"] is None:
                                                current_turn_metric["first_audio_received_ms"] = _rel_ms(now_mono)
                                                lv_ms = current_turn_metric.get("customer_last_voiced_ms")
                                                if lv_ms is not None:
                                                    delta = current_turn_metric["first_audio_received_ms"] - lv_ms
                                                    if delta >= 100:
                                                        latency_ms = delta
                                                        current_turn_metric["latency_ms"] = latency_ms
                                                        latency_samples.append(latency_ms)
                                                    else:
                                                        reason = f"barge_in_overlap_{delta}ms"
                                                        current_turn_metric["missing_reason"] = reason
                                                        missing_latency_reasons.append(
                                                            {"turn_id": current_turn_metric["turn_id"], "reason": reason}
                                                        )
                                                else:
                                                    current_turn_metric["missing_reason"] = "no_voiced_frame_recorded"
                                                    missing_latency_reasons.append(
                                                        {"turn_id": current_turn_metric["turn_id"], "reason": "no_voiced_frame_recorded"}
                                                    )
                                            await emit_conv_state("AGENT_SPEAKING")
                                            await safe_send_json({"type": "status", "state": "speaking"})
                                            if latency_ms is not None:
                                                await safe_send_json({"type": "latency", "ms": latency_ms})
                                        if end_after_turn:
                                            continue
                                        recorder.add_agent_pcm16(audio_bytes)
                                        await safe_send_bytes(audio_bytes)

                            if sc.turn_complete:
                                await finalize_pending_user_turn(session, trigger="turn_complete")
                                turn_id += 1
                                model_audio_started_in_turn = False
                                agent_speaking_now = False
                                _flush_turn()
                                if end_after_turn:
                                    state.call_status = "ENDED"
                                    caller_ended = True
                                    await emit_conv_state("CALL_ENDING")
                                    await safe_send_json({"type": "call_ended", "reason": "caller_requested"})
                                    return
                                next_conv = (
                                    "WAITING_FOR_CUSTOMER"
                                    if state.silence_state == "WAITING_CALLER"
                                    else "LISTENING"
                                )
                                wait_ms = state.last_turn_assessment.get("recommended_window_ms")
                                await emit_conv_state(next_conv, recommended_wait_ms=wait_ms)
                                await safe_send_json({"type": "turn_complete", "turn_id": turn_id})
                                await safe_send_json({"type": "status", "state": "listening"})

                async def recv_from_browser() -> None:
                    nonlocal caller_ended, customer_voice_active, customer_speech_start_mono, customer_last_voiced_mono
                    nonlocal user_barge_in_count
                    while True:
                        message = await ws.receive()
                        if message.get("type") == "websocket.disconnect":
                            caller_ended = True
                            break
                        if message.get("bytes") is not None:
                            pcm = message["bytes"]
                            if pcm and not end_after_turn:
                                voiced = compute_pcm16_rms(pcm) > 0.025
                                now_m = time.monotonic()
                                if voiced:
                                    if not customer_voice_active:
                                        customer_speech_start_mono = now_m
                                    customer_last_voiced_mono = now_m
                                recorder.add_user_pcm16(pcm, voiced=voiced)
                                await session.send_realtime_input(
                                    audio=types.Blob(data=pcm, mime_type="audio/pcm;rate=16000")
                                )
                        elif message.get("text"):
                            event = json.loads(message["text"])
                            kind = event.get("type")
                            if kind == "vad":
                                speaking = bool(event.get("speaking"))
                                now_m = time.monotonic()
                                if speaking and not customer_voice_active:
                                    customer_voice_active = True
                                    customer_speech_start_mono = now_m
                                    customer_last_voiced_mono = now_m
                                    if agent_speaking_now:
                                        user_barge_in_count += 1
                                elif not speaking and customer_voice_active:
                                    customer_voice_active = False
                                    customer_last_voiced_mono = now_m
                            elif kind == "first_audio_played":
                                if current_turn_metric is not None and current_turn_metric["first_audio_played_ms"] is None:
                                    current_turn_metric["first_audio_played_ms"] = _rel_ms()
                            elif kind == "mute":
                                customer_voice_active = False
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
        if not pending_user_finalized and pending_user_raw.strip():
            state.observe_user_utterance(pending_user_raw.strip())
            pending_user_finalized = True
        _flush_turn()
        state.call_status = "ENDED"
        audio_file: str | None = None
        with contextlib.suppress(Exception):
            audio_file = await asyncio.to_thread(recorder.save_mp3)
        if transcript_log or audio_file:
            eligible = len(turn_metrics)
            coverage_pct = round((len(latency_samples) / eligible) * 100, 1) if eligible > 0 else 0.0
            timeline = recorder.timeline_summary()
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
                                "eligible_turn_count": eligible,
                                "latency_sample_coverage_pct": coverage_pct,
                                "missing_latency_reasons": missing_latency_reasons,
                                "interruption_stop_ms": interruption_stop_samples,
                                "user_barge_in_count": user_barge_in_count,
                                "agent_interruption_count": state.interruption_count,
                                "premature_agent_response_count": premature_agent_response_count,
                                "duplicate_response_count": state.duplicate_response_count,
                                "reconnect_count": reconnect_count,
                                **timeline,
                            },
                            "turn_metrics": turn_metrics,
                            "language_audit": {
                                "current_language": state.current_language,
                                "detected_language": state.detected_language,
                                "active_language": state.active_language,
                                "confirmed_language": state.confirmed_language,
                                "previous_language": state.previous_language,
                                "provisional_language": state.provisional_language,
                                "requested_language": state.requested_language,
                                "pending_language": state.pending_language,
                                "language_confirmation_pending": state.language_confirmation_pending,
                                "customer_language_preference": state.customer_language_preference,
                                "code_switching_preference": state.code_switching_preference,
                                "switches": state.language_switch_history,
                                "preference_history": state.language_preference_history,
                                "context_updates": language_update_events,
                                "leakage_events": state.language_leakage_events,
                                "repeated_ack_events": state.repeated_ack_events,
                            },
                            "environment": get_environment_config().public_summary(),
                            "turn_ownership": {
                                "conversation_state": state.conversation_state,
                                "user_turn_count": state.user_turn_count,
                                "interruption_count": state.interruption_count,
                                "stale_responses_discarded": state.stale_responses_discarded,
                                "duplicate_ai_turns_blocked": state.duplicate_ai_turns_blocked,
                                "last_turn_assessment": state.last_turn_assessment,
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
