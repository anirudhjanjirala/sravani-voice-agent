# Voice Agent Architecture & Verified Provider Capabilities

## Active Stack
- **Model:** `gemini-live-1` (`v1beta`, `BidiGenerateContent` WebSocket)
- **Voice:** `te-in-csagent-5` *(native Andhra Pradesh female voice, 27-yr support agent persona — preserved as default)*
- **Hospital Data:** `data/hospital.json` (Yashoda Hospitals, Secunderabad — 53 departments, 67 doctors, 200 services/facilities, contacts, timings, routing)
- **Backend:** FastAPI + `google-genai 3.12.0` (`server/main.py`, `server/gemini_session.py`, `server/tools.py`, `server/call_state.py`, `server/tenglish.py`)
- **Frontend:** Plain HTML/CSS/JS + AudioWorklet (`web/mic-worklet.js`, 16 kHz PCM16 LE 32 ms chunks; 24 kHz PCM playback with 40 ms jitter buffer & 3 ms click-free barge-in fade-out)

## Verified Provider Capability Matrix (`gemini-live-1` + `te-in-csagent-5`)

| Capability | Status | Implementation |
| :--- | :---: | :--- |
| Native speech-to-speech streaming | Supported | Bidirectional PCM (`16 kHz` in / `24 kHz` out) |
| Native Telugu / Tenglish pronunciation | Supported | `te-in-csagent-5` preset voice |
| Input & output audio transcription | Supported | Enabled; `custom_vocabulary` set for Yashoda Secunderabad terms |
| VAD tuning | Supported | `START_SENSITIVITY_HIGH`, `END_SENSITIVITY_LOW`, `prefix_padding_ms=150`, `silence_duration_ms=600` |
| Interruption / barge-in cancellation | Supported | `sc.interrupted` → 3 ms fade-out, queue clear, unheard text flagged in `CallState` |
| Context window compression | Supported | `ContextWindowCompressionConfig(sliding_window=SlidingWindow())` |
| Session resumption & `GoAway` reconnect | Supported | Automatic seamless reconnect up to 3x in `server/main.py` |
| Function calling (16 Yashoda tools) | Supported | Verified live (`search_doctors` called & grounded) |
| Numeric `pitch` / `speaking_rate` per turn | **Not supported** | Steered naturally via system prompt instead (no fake params invented) |
| SSML `<prosody>` / `<break>` tags | **Not supported** | Not sent to Live API |
| Browser AEC / NS / AGC | Supported | Enabled in `getUserMedia` constraints |

## What Was Measured (Real Run Only)
- Historical run with the previous voice and tools. Live tool-call test (`tests/test_integration.py`): **34/34 assertions passed** (`search_doctors` invoked, `721,920 bytes` 24 kHz audio returned, zero hallucinated fees).
- Real MOS, P50/P95/P99 latency, false interruption rate, and blind native Telugu listening evaluation **have not yet been run on 100 real live audio calls** — do NOT treat this prototype as MOS >= 4.5 production-ready until evaluated with native Telugu speakers.
