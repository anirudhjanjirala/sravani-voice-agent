# Sravani — Multilingual Real-Time AI Hospital Voice Agent

**Yashoda Hospitals, Secunderabad · AI Appointment Desk**

Sravani is a low-latency, real-time speech-to-speech AI receptionist built on **Google Gemini Live (`gemini-live-1`, `v1beta` BidiGenerateContent)**, **FastAPI**, and plain **HTML/CSS/JavaScript with AudioWorklet** (no build step).

She speaks naturally in everyday **code-mixed Indian phone style** across 4 languages:
- **Telugu → Tenglish** (`Telugu + everyday English words`)
- **Hindi → Hinglish** (`Hindi + everyday English words`)
- **Tamil → Tanglish** (`Tamil + everyday English words`)
- **English → Friendly Indian English**

> [!NOTE]
> **Voice & Identity:** Default voice is `te-in-csagent-5` (Telugu-specialist female prebuilt voice). Sravani always maintains transparent AI identity when asked.

> [!IMPORTANT]
> **Disclaimer:** **Yashoda Hospitals** is an existing, independent healthcare organization. This project is an **independent personal/educational application** and is **NOT officially affiliated with, endorsed by, sponsored by, or operated by Yashoda Hospitals**. Only **publicly available information** has been used purely for application development, testing, and demonstration purposes. Do not use this demo for real patient care or actual medical emergencies (call **108** or **112** for emergencies).

---

## Table of Contents

1. [Key Features](#key-features)
2. [System Architecture](#system-architecture)
3. [Consent-Based Language Switching](#consent-based-language-switching)
4. [Conversation & Turn-Ownership State Machine](#conversation--turn-ownership-state-machine)
5. [Transaction-Safe Booking Flow](#transaction-safe-booking-flow)
6. [Environment Separation (`development` / `testing` / `production`)](#environment-separation)
7. [Project Structure](#project-structure)
8. [Detailed Setup Guide](#detailed-setup-guide)
9. [Configuration Reference](#configuration-reference)
10. [Available Tools (16 Function Calls)](#available-tools-16-function-calls)
11. [Audio Specs, Recording & Telemetry](#audio-specs-recording--telemetry)
12. [Testing & Verification](#testing--verification)
13. [Troubleshooting](#troubleshooting)
14. [Known Provider Limitations](#known-provider-limitations)
15. [Security & Privacy](#security--privacy)
16. [License](#license)

---

## Key Features

- **Native Speech-to-Speech (`gemini-live-1`)** — Direct 16 kHz PCM16 uplink and 24 kHz PCM16 downlink over WebSockets with zero separate STT/TTS waterfall delay.
- **Consent-Based Multilingual Switching** — Capability questions (e.g., *"Can you speak Hindi?"*) ask for confirmation first before switching. Direct requests (e.g., *"Hindi mein baat karo"*, *"తెలుగులో మాట్లాడు"*) switch immediately and update the live session via `session.send_context_update()` without resetting booking context.
- **Strict Tenglish / Hinglish / Tanglish Style** — Enforces everyday hospital terminology (`patient`, `doctor`, `appointment`, `slot`, `confirm`, `check`, `booking ID`, `morning`, `evening`) across all languages and bans stiff/textbook words (e.g., `rogi`/`रोगी`/`நோயாளி`).
- **Patient Listening & Barge-In** — Adaptive semantic end-of-turn analysis, sustained RMS noise/sneeze filtering in the browser, `3 ms` barge-in fade-out, stale turn cancellation, and `1000 ms` silence-window VAD (`END_SENSITIVITY_LOW`, `TURN_INCLUDES_ONLY_ACTIVITY`).
- **Authoritative Doctor Search (`< 1 ms` cached)** — Handles exact names, initials, US/British spelling variants (`Paediatrics`/`Pediatrics`, `Gynaecology`/`Gynecology`, `Orthopaedics`/`Orthopedics`), generic queries (`all`, `doctors`), symptom aliases (`skin rashes` → Dermatology, `fracture` → Orthopaedics, `lungs` → Pulmonology), and phonetic safety (`Ramesh != Naresh`).
- **Anti-Hallucination & Strict `NULL ≠ PROHIBITED` Policy** — Hard runtime guard blocks fake `YSH-...` booking IDs if `create_booking` has not returned `CONFIRMED`. Missing fees/schedules are reported honestly as `UNVERIFIED`.
- **Full-Call MP3 Recording & Per-Turn Telemetry** — Mixes caller (16 kHz) and agent (24 kHz) into `logs/call-*.mp3` with anti-drift wall-clock cursor clamping, plus structured JSON logs (`turn_metrics`, `language_audit`, `turn_ownership`, `audio_health`, `environment`).
- **Runtime Environment Separation** — Cleanly isolates `development`, `testing`, and `production`. In `production` without a live hospital booking API, mutations honestly return `PRODUCTION_BACKEND_UNAVAILABLE`.
- **Session Resumption & Safety Escalation** — Auto-reconnects on `GoAway` / transient drops (`SessionResumptionConfig` + `ContextWindowCompressionConfig`). Emergency symptoms direct callers to `108` / `112`; distress routes to Tele-MANAS (`14416`) + `transfer_to_human`.

---

## System Architecture

```mermaid
flowchart LR
    subgraph Browser["Browser Client (web/)"]
        Mic["Mic (16 kHz PCM16 Mono)<br/>AudioWorklet: mic-worklet.js"]
        VAD["Sustained RMS Noise Filter<br/>4-5 frames + 8 quiet hold"]
        Spk["Speaker (24 kHz PCM16)<br/>AudioContext + 0.94 headroom<br/>40 ms pre-roll + 3 ms barge-in fade"]
        UI["UI (index.html / app.js)<br/>Lang badge · Pace · Latency · Transcript"]
    end

    subgraph Server["FastAPI Backend (server/)"]
        WS["WebSocket Bridge (/ws)<br/>main.py"]
        CS["CallState + Language<br/>Consent & Turn Ownership<br/>call_state.py"]
        AG["Anti-Hallucination &<br/>Duplicate Confirm Guard"]
        TL["16 Tools + Doctor Cache<br/>tools.py · doctor_search.py<br/>booking_engine.py · environment.py"]
        TR["Roman Display<br/>TE/HI/TA → Tenglish/Hinglish/Tanglish<br/>tenglish.py"]
        AH["AudioHealthMonitor<br/>audio_health.py"]
        REC["CallRecorder (FFmpeg MP3)<br/>Anti-drift 24 kHz mix<br/>recorder.py"]
    end

    subgraph External["External / Data"]
        GL["Gemini Live API (v1beta)<br/>gemini-live-1 · BidiGenerateContent<br/>Voice: te-in-csagent-5"]
        DB["data/hospital.json<br/>53 Depts · 67 Doctors · 200 Services"]
        LOGS["logs/call-*.mp3 & .json<br/>(Git-ignored)"]
    end

    Mic --> VAD -->|"Binary PCM16 + JSON vad"| WS
    WS -->|"Raw 16 kHz PCM16"| GL
    GL -->|"24 kHz PCM16 + Transcripts"| WS
    GL <-->|"Function Calls / Results"| TL
    TL <--> DB
    WS <--> CS
    WS <--> AG
    WS --> TR --> UI
    WS --> AH
    WS -->|"24 kHz PCM16"| Spk
    WS --> REC --> LOGS
    CS -->|"send_context_update()"| GL
```

---

## Consent-Based Language Switching

```mermaid
stateDiagram-v2
    [*] --> Tenglish: Default (confirmed_language = "te")

    Tenglish --> ConfirmationPending: Capability question<br/>("Can you speak Hindi?" / "Tamil pesuveengala?")
    ConfirmationPending --> ConfirmedNewLang: Affirmative reply<br/>("Haa" / "Yes" / "Okay, continue." / "பேசுங்க.")
    ConfirmationPending --> Tenglish: Negative reply<br/>("No" / "Vaddu" / "Nahi")

    Tenglish --> ConfirmedNewLang: Direct instruction / complaint / translation<br/>("Hindi mein baat karo" / "తెలుగులో మాట్లాడు")

    ConfirmedNewLang --> ConfirmedNewLang: Neutral words, names, dates, numbers,<br/>short acks ("avunu", "yes"), tool outputs
    ConfirmedNewLang --> ConfirmedNewLang: send_context_update()<br/>(Context preserved, zero call reset)
```

---

## Conversation & Turn-Ownership State Machine

```mermaid
stateDiagram-v2
    [*] --> LISTENING
    LISTENING --> CUSTOMER_SPEAKING: Sustained voiced speech
    CUSTOMER_SPEAKING --> CUSTOMER_PAUSED: Trailing open clause<br/>(1000-1250 ms wait)
    CUSTOMER_SPEAKING --> CUSTOMER_THINKING: Hesitation / stammer / ack<br/>(2100-2400 ms wait)
    CUSTOMER_SPEAKING --> WAITING_FOR_CUSTOMER: "Okka nimisham" / "Ek minute"<br/>(30 s silent hold)
    CUSTOMER_SPEAKING --> PROCESSING: Complete utterance<br/>(450-500 ms window)
    PROCESSING --> TOOL_EXECUTION: Tool call received
    TOOL_EXECUTION --> PROCESSING: Tool result sent
    PROCESSING --> AGENT_SPEAKING: First 24 kHz audio chunk
    AGENT_SPEAKING --> INTERRUPTED: Caller barge-in
    INTERRUPTED --> LISTENING: Stop audio + discard stale tail
    AGENT_SPEAKING --> LISTENING: turn_complete
    LISTENING --> CALL_ENDING: Termination intent<br/>(TE/HI/TA/EN)
    AGENT_SPEAKING --> CALL_ENDING: end_call tool
    CALL_ENDING --> [*]
```

---

## Transaction-Safe Booking Flow

```mermaid
sequenceDiagram
    participant C as Caller
    participant S as Sravani (Gemini Live)
    participant B as Backend (main.py / tools.py)
    participant E as Booking Engine / Env

    C->>S: "Cardiology doctor appointment kaavaali"
    S->>B: search_doctors(department="Cardiology")
    B-->>S: AVAILABLE (3 doctors, exact_count_note)
    S-->>C: Lists ALL 3 doctors, asks preference (1 question)

    C->>S: Selects doctor -> date -> time (clarifies AM/PM if bare hour)
    S->>B: get_available_slots(doctor, date, time)
    B->>E: Validate IST date/time + weekday + env check
    E-->>B: AVAILABLE (or PRODUCTION_BACKEND_UNAVAILABLE)
    B-->>S: Structured status + validated_weekday

    C->>S: Gives patient name
    S->>B: prepare_booking(name, doctor, date, time)
    B-->>S: AWAITING_CONFIRMATION + idempotency_key (booking_created=false)
    S-->>C: Reads back details ONCE, asks confirmation

    C->>S: Explicit confirmation ("Confirm" / "Yes")
    S->>B: create_booking(..., confirmed=true, idempotency_key)
    B->>E: Atomic write + post-write verify (blocked if prod w/o API)
    E-->>B: CONFIRMED + YSH-XXXXXX + booking_id_spoken
    B-->>S: Verified result (anti-hallucination guard active)
    S-->>C: Reads booking ID clearly in confirmed language
```

---

## Environment Separation

| Environment (`APP_ENV`) | `booking_mode` | Local Simulation Allowed? | Behaviour Without External Hospital API |
| :--- | :--- | :---: | :--- |
| `development` *(default)* | `DEVELOPMENT_SIMULATION` | Yes | Local JSON store (`data/records.json`), explicitly flagged as simulation |
| `testing` | `TESTING_SIMULATION` | Yes | Local JSON store for automated verification |
| `production` | `PRODUCTION_BACKEND_UNAVAILABLE` / `PRODUCTION_LIVE` | **No** | `check_slot_availability`, `create_booking`, `reschedule_booking`, and `cancel_booking` honestly return `TEMPORARILY_UNAVAILABLE` / `BLOCKED` |

---

## Project Structure

```text
voice-agent/
├── .env.example                       # Environment template (NO real keys)
├── .gitignore                         # Ignores .env, venv, logs/*.mp3, logs/*.json
├── LICENSE                            # MIT License
├── README.md                          # Detailed documentation & diagrams
├── requirements.txt                   # Python dependencies
├── config/
│   └── business.yaml                  # Voice, languages, VAD, contacts, policies
├── prompts/
│   └── system_prompt.txt              # Tenglish/Hinglish/Tanglish receptionist prompt
├── data/
│   └── hospital.json                  # Yashoda Secunderabad (53 depts, 67 docs, 200 services)
├── docs/
│   ├── CAPABILITIES_AND_ARCHITECTURE.md
│   └── DATABASE_AUDIT.md              # Completeness & NULL-field audit report
├── scripts/
│   └── audit_database.py              # Regenerates docs/DATABASE_AUDIT.md
├── server/
│   ├── main.py                        # FastAPI WebSocket bridge, guards & telemetry
│   ├── gemini_session.py              # Gemini Live v1beta LiveConnectConfig builder
│   ├── call_state.py                  # Consent-based language + turn-ownership state machine
│   ├── doctor_search.py               # Cached authoritative search + symptom/spelling aliases
│   ├── booking_engine.py              # IST date/time validation + atomic booking engine
│   ├── environment.py                 # development / testing / production config
│   ├── tools.py                       # 16 tool declarations & structured dispatchers
│   ├── prompt_loader.py               # Builds runtime system prompt + env notice
│   ├── tenglish.py                    # Telugu/Devanagari/Tamil -> Roman display transliterator
│   ├── audio_health.py                # 24 kHz PCM alignment, clipping & glitch monitor
│   └── recorder.py                    # Wall-clock-synced dual-track MP3 recorder
├── web/
│   ├── index.html                     # Incoming/outbound call UI
│   ├── app.js                         # AudioWorklet capture, playback, VAD & silence timer
│   ├── mic-worklet.js                 # 16 kHz mono PCM16 downsampler (32 ms chunks)
│   └── style.css                      # Clean mobile-friendly styling
└── tests/
    ├── test_integration.py            # Data, config, tools, web endpoints (+ --live)
    ├── test_appointment_desk_audit.py # 12 required tools, NULL policy, cache latency
    ├── test_multilingual.py           # Consent switching, termination, relative dates/times
    ├── test_multilingual_turn_ownership.py # 5 switch chains, leakage audit, listening bench
    ├── test_p0_audio_regression.py    # Real-call P0 regressions (language, drift, confirm)
    ├── test_consent_and_production.py # Consent flow & production backend blocker checks
    ├── test_regression_and_100.py     # 129+ regression & edge-case scenarios
    ├── test_adversarial_stress.py     # Adversarial stress checks
    ├── test_red_team.py               # Red-team checks
    └── bench_voices.py                # Voice benchmark helper
```

---

## Detailed Setup Guide

### 1. Prerequisites

- **Python** `3.11+`
- **Node.js** *(optional — only for `node --check web/app.js` syntax verification)*
- **FFmpeg** *(recommended for `.mp3` call recordings; falls back to `.wav` if missing)*
  - Windows: `winget install Gyan.FFmpeg`
  - macOS: `brew install ffmpeg`
  - Ubuntu/Debian: `sudo apt install ffmpeg`
- **Google Gemini API Key** (free tier works on `gemini-live-1` with rate limits) from [Google AI Studio](https://aistudio.google.com/)
- **Modern browser** (Chrome / Edge) with microphone access

### 2. Clone the Repository

```powershell
git clone https://github.com/anirudhjanjirala/sravani-voice-agent.git
cd sravani-voice-agent
```

### 3. Create & Activate a Virtual Environment

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**macOS / Linux:**
```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 4. Install Python Dependencies

```bash
pip install -r requirements.txt
```

### 5. Configure Environment Variables

Copy `.env.example` to `.env` and add your Gemini API key:

**Windows (PowerShell):**
```powershell
Copy-Item .env.example .env
notepad .env
```

**macOS / Linux:**
```bash
cp .env.example .env
nano .env
```

Example `.env`:
```env
GEMINI_API_KEY=your_actual_gemini_api_key
GEMINI_MODEL=gemini-live-1
APP_ENV=development
HOSPITAL_BOOKING_API_URL=
HOSPITAL_BOOKING_API_KEY=
HOST=127.0.0.1
PORT=8000
```

> [!CAUTION]
> **Never commit `.env` or paste `GEMINI_API_KEY` into browser code.** `.gitignore` already excludes `.env` and `logs/*.mp3` / `logs/*.json`.

### 6. Start the Server

```powershell
.\.venv\Scripts\python.exe -m uvicorn server.main:app --host 127.0.0.1 --port 8000
```

### 7. Open in Browser & Place a Test Call

1. Visit **http://127.0.0.1:8000**
2. Click **Answer** (outbound practice call) or **Call hospital** (inbound call)
3. Allow microphone permission when prompted
4. Try speaking:
   - Telugu/Tenglish: *"Cardiology doctor appointment kaavaali"*
   - Consent switch: *"Can you speak in Hindi?"* → *"Haa"* (commits Hinglish!)
   - Direct switch: *"Tamil lo matlaadu"* (switches immediately to Tanglish!)
   - End call: *"Call cut cheyandi"* / *"Call kaat dijiye"* / *"Call cut pannunga"*

---

## Configuration Reference

Key settings in `config/business.yaml`:

| Key | Value | Purpose |
| :--- | :--- | :--- |
| `voice.default` | `te-in-csagent-5` | Locked default female Telugu-specialist voice |
| `supported_languages` | `["te", "hi", "ta", "en"]` | Tenglish, Hinglish, Tanglish, Indian English |
| `vad.silence_duration_ms` | `1000` | Patient end-of-speech silence window |
| `vad.prefix_padding_ms` | `250` | Preserves initial syllables on speech start |
| `custom_vocabulary` | Hospital/dept/doctor names | Improves live audio transcription accuracy |

---

## Available Tools (16 Function Calls)

| Tool | Purpose | Notes |
| :--- | :--- | :--- |
| `get_hospital_info` | Address, contacts, timings, IST time | Grouped spoken phone digits |
| `list_departments` | List/filter 53 departments | Cached in RAM |
| `search_doctors` | Authoritative doctor lookup | `< 1 ms` cached, aliases + spelling |
| `get_doctor_details` | Full profile + NULL status | Marks missing fields `UNVERIFIED` |
| `get_consultation_fee` | In-person / online fee lookup | Never invents missing fees |
| `get_doctor_schedule` | OPD schedule lookup | Explicit `do_not_refuse` when `UNVERIFIED` |
| `get_available_slots` | IST date/time validation + slot check | Returns `validated_weekday` |
| `get_test_prices` | Diagnostic test pricing lookup | Never invents min/max ranges |
| `route_enquiry` | Administrative symptom routing | Not medical diagnosis |
| `prepare_booking` | Creates `AWAITING_CONFIRMATION` draft | `booking_created: false` |
| `create_booking` | Atomic booking with idempotency key | Blocked in `production` without live API |
| `verify_booking` | Verify persistent booking ID | Checks `records.json` |
| `reschedule_booking` | Reschedule after explicit confirmation | Blocked in `production` without live API |
| `cancel_booking` | Cancel after explicit confirmation | Blocked in `production` without live API |
| `transfer_to_human` | Logs follow-up escalation request | Live telephony transfer not connected in v1 |
| `end_call` | Immediate call termination | Triggered cleanly across TE/HI/TA/EN |

---

## Audio Specs, Recording & Telemetry

- **Mic Uplink:** Mono, 16 kHz, signed 16-bit little-endian PCM, ~32 ms chunks (`512` samples = `1024` bytes), `echoCancellation`, `noiseSuppression`, `autoGainControl` enabled.
- **Speaker Downlink:** Mono, 24 kHz, signed 16-bit little-endian PCM, `0.94` peak headroom (avoids harsh clipping), `40 ms` jitter pre-roll, `3 ms` barge-in fade-out, configurable pace (`0.9x` / `1.0x` / `1.08x`).
- **Per-Call Artifacts (git-ignored):**
  - `logs/call-<id>.mp3` — Mixed caller + agent audio anchored to monotonic wall-clock time (`max_lead = 60 ms` drift clamp).
  - `logs/call-<id>.json` — Full transcript (`tenglish` Romanized display + `raw`), `turn_metrics`, `language_audit`, `turn_ownership`, `audio_health`, `environment`, and `recovery_events`.

---

## Testing & Verification

Run all deterministic local suites (no Gemini API quota used):

```powershell
.\.venv\Scripts\python.exe -m compileall -q server tests
node --check web/app.js
node --check web/mic-worklet.js

.\.venv\Scripts\python.exe tests/test_integration.py
.\.venv\Scripts\python.exe tests/test_consent_and_production.py
.\.venv\Scripts\python.exe tests/test_p0_audio_regression.py
.\.venv\Scripts\python.exe tests/test_multilingual_turn_ownership.py --local-only
```

To run the live Gemini suites (be mindful of free-tier `5 RPM` / `20 RPD` limits):

```powershell
.\.venv\Scripts\python.exe tests/test_multilingual_turn_ownership.py
.\.venv\Scripts\python.exe tests/test_integration.py --live
```

Latest verified local baseline: **0 failures across all 7 deterministic test suites** (`compileall`, `node --check`, `test_integration`, `test_appointment_desk_audit` local, `test_multilingual` local, `test_regression_and_100` local, `test_consent_and_production`, `test_p0_audio_regression`, and `test_multilingual_turn_ownership --local-only`).

Latest verified live call telemetry (`call-20261225-032658-f7c85e66ae`):
- **Latency coverage:** `93.8%` (`15/16` turns)
- **Median (P50) latency:** `1171 ms` · **P95 latency:** `1711 ms`
- **Premature responses:** `0` · **Duplicate responses:** `0`
- **Clipped samples:** `0` · **Alignment errors:** `0` · **Reconnects:** `0`

---

## Troubleshooting

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| `Rate limit reached (429)` | Gemini Free Tier limit (`5 RPM` / `20 RPD`) | Wait a minute and retry, or reduce rapid test calls |
| `Invalid GEMINI_API_KEY` | Missing or placeholder key in `.env` | Copy `.env.example` → `.env` and paste a valid key |
| `Microphone permission denied` | Browser blocked mic | Allow mic access in browser site settings and reload |
| `.wav` saved instead of `.mp3` | `ffmpeg` not installed | Install FFmpeg (`winget install Gyan.FFmpeg`) |
| `PRODUCTION_BACKEND_UNAVAILABLE` | `APP_ENV=production` without booking API credentials | Set `HOSPITAL_BOOKING_API_URL` & `HOSPITAL_BOOKING_API_KEY`, or use `APP_ENV=development` for local testing |

---

## Known Provider Limitations

1. **Free-Tier Quotas:** `gemini-live-1` free tier enforces `5 RPM`, `65K TPM`, and `20 RPD`.
2. **Voice Accent Across Languages:** `te-in-csagent-5` is registered as a `te-IN` Telugu-specialist voice; occasional slight Telugu phonetics may appear when speaking Tamil or Hindi.
3. **Production Hospital Integration:** Live hospital EHR/OPD scheduling API credentials are not yet connected — `APP_ENV=production` intentionally blocks simulated bookings.
4. **Database Coverage:** See [docs/DATABASE_AUDIT.md](docs/DATABASE_AUDIT.md) for the exact breakdown of verified vs `NULL` (`UNVERIFIED`) fees and schedules.

---

## Security & Privacy

- API keys live exclusively in `.env` on the server — never in browser code or Git.
- Phone numbers are masked in logs before persistence.
- Free-tier Gemini requests may be used by Google under its terms — use **dummy patient data only** during development/testing.
- Call recordings (`logs/*.mp3`) and call logs (`logs/*.json`) are git-ignored by default.

---

## License

This project is licensed under the **MIT License** — see the [LICENSE](LICENSE) file for details.
