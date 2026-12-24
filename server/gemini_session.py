"""Gemini Live BidiGenerateContent session builder (google-genai >= 3.11, v1beta)."""

from __future__ import annotations

import os

from google import genai
from google.genai import types

from server.call_state import LanguageCode
from server.prompt_loader import build_system_prompt, load_business_config
from server.tools import get_tool_declarations

DEFAULT_MODEL = os.getenv("GEMINI_MODEL", "gemini-live-1")


def create_genai_client(api_key: str) -> genai.Client:
    """Create a v1beta client for Gemini Live API."""
    return genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})


def build_live_config(
    voice_name: str | None = None,
    resumption_handle: str | None = None,
    biz: dict | None = None,
    call_direction: str = "inbound",
    *,
    active_language: LanguageCode = "te",
    state_context: str = "",
) -> types.LiveConnectConfig:
    """Build LiveConnectConfig following project requirements.

    - response_modalities: ["AUDIO"]
    - No language_code set (supports runtime TE / HI / TA / EN switching)
    - No thinking_config set
    - Patient VAD: END_SENSITIVITY_LOW, silence_duration_ms & prefix_padding_ms from business.yaml
    - TURN_INCLUDES_ONLY_ACTIVITY so background noise doesn't trigger false turns
    - START_OF_ACTIVITY_INTERRUPTS so caller always owns the floor
    - Input & output audio transcription enabled with custom_vocabulary
    - Context window compression & session resumption enabled
    """
    data = biz if biz is not None else load_business_config()
    voice_cfg = data.get("voice", {})
    selected_voice = (voice_name or voice_cfg.get("default") or "te-in-csagent-5").strip()
    vad_cfg = data.get("vad", {})
    silence_ms = int(vad_cfg.get("silence_duration_ms", 1000))
    prefix_padding_ms = int(vad_cfg.get("prefix_padding_ms", 250))
    custom_vocab = [str(w) for w in data.get("custom_vocabulary", []) if str(w).strip()]

    input_transcription = types.AudioTranscriptionConfig(
        custom_vocabulary=custom_vocab if custom_vocab else None,
    )

    return types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=selected_voice)
            )
        ),
        system_instruction=build_system_prompt(
            data,
            call_direction=call_direction,
            active_language=active_language,
            state_context=state_context,
        ),
        tools=get_tool_declarations(),
        input_audio_transcription=input_transcription,
        output_audio_transcription=types.AudioTranscriptionConfig(),
        realtime_input_config=types.RealtimeInputConfig(
            activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
            turn_coverage=types.TurnCoverage.TURN_INCLUDES_ONLY_ACTIVITY,
            automatic_activity_detection=types.AutomaticActivityDetection(
                start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_HIGH,
                end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_LOW,
                prefix_padding_ms=prefix_padding_ms,
                silence_duration_ms=silence_ms,
            ),
        ),
        context_window_compression=types.ContextWindowCompressionConfig(
            sliding_window=types.SlidingWindow(),
        ),
        session_resumption=types.SessionResumptionConfig(
            handle=resumption_handle,
        ),
    )
