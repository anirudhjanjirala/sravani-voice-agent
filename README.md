# Sravani — Yashoda Hospitals Secunderabad AI Voice Agent

Real-time **Tenglish (Telugu + English)** hospital appointment desk voice agent built with **FastAPI**, **WebSockets**, **AudioWorklet**, and **Gemini Live API (`gemini-live-1`, `v1beta`)**.

## Features
- **Speech-to-speech live calls** with natural Telugu-English (`te-in-csagent-5` native Andhra Pradesh female voice)
- **Authoritative Yashoda Hospitals Secunderabad dataset** (`data/hospital.json` — 53 departments, 67 doctors, 200 services/facilities, contacts, timings, routing)
- **16 structured function-calling tools** (`server/tools.py`), including:
  - `search_doctors` (exact, partial, initial, phonetic skeleton, spelling variations, branch/department filter, ambiguity flag)
  - `get_doctor_details`, `get_consultation_fee`, `get_doctor_schedule`, `get_available_slots`, `get_test_prices`
  - `prepare_booking`, `create_booking` (transaction-safe state machine, `Asia/Kolkata` runtime validation, idempotency keys, atomic file lock, post-write verification, spoken booking ID formatting)
  - `verify_booking`, `reschedule_booking`, `cancel_booking`, `transfer_to_human`, `end_call`
- **Strict safety & no-hallucination rules**:
  - `NULL` values strictly treated as `UNVERIFIED` / unavailable (never prohibited, confidential, or free)
  - Emergency escalation (`108` / `112`) and self-harm crisis support (`Tele-MANAS 14416` + `112`)
  - Refuses OTP / PIN / CVV / passwords and prompt injections
- **Full-call `.mp3` recorder** (`server/recorder.py`) — mixes caller (`16 kHz`) + agent (`24 kHz`) seamlessly with jitter-free cursors using `ffmpeg` into `logs/call-*.mp3` (excluded from git)
- **Audio health monitor** (`server/audio_health.py`) — validates raw `24 kHz` PCM alignment/clipping and detects/recovers from non-speech/music glitches automatically
- **Live Roman Tenglish transcript** (`server/tenglish.py`) with masked phone numbers in call logs

## Project Structure
```text
voice-agent/
  .env.example              # Copy to .env and add GEMINI_API_KEY
  .gitignore                # Excludes .env, .venv/, logs/*.mp3, logs/*.json
  requirements.txt
  check_setup.py
  config/business.yaml      # Voice, VAD, contacts, timings, policies
  prompts/system_prompt.txt # Sravani persona & tool rules
  data/
    hospital.json           # Yashoda Hospitals Secunderabad dataset
    records.json            # Local demo bookings & escalation requests
  docs/
    CAPABILITIES_AND_ARCHITECTURE.md
    DATABASE_AUDIT.md
  scripts/
    audit_database.py
  server/
    main.py                 # FastAPI WebSocket bridge
    gemini_session.py       # Gemini Live config builder
    prompt_loader.py        # Renders system_prompt.txt with IST runtime date
    tools.py                # Tool declarations & handlers
    booking_engine.py       # Asia/Kolkata validator & atomic booking engine
    doctor_search.py        # Precomputed cached doctor search
    call_state.py           # Structured CallState & termination detection
    audio_health.py         # PCM integrity & glitch detector
    recorder.py             # Full-call MP3 recorder (ffmpeg)
    tenglish.py             # Telugu -> Roman Tenglish transliterator
  web/
    index.html  app.js  mic-worklet.js  style.css
  tests/
    test_integration.py
    test_regression_and_100.py
    test_appointment_desk_audit.py
    test_adversarial_stress.py
    test_red_team.py
    bench_voices.py
```

## Quick Start (Windows PowerShell)

1. **Create virtual environment & install dependencies**
   ```powershell
   cd voice-agent
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. **Add your free Gemini API key**
   ```powershell
   Copy-Item .env.example .env
   ```
   Edit `.env` and set `GEMINI_API_KEY=<your-key>` (get one at https://aistudio.google.com/apikey).

3. **Verify setup**
   ```powershell
   python check_setup.py
   ```

4. **Start the server**
   ```powershell
   python -m uvicorn server.main:app --host 127.0.0.1 --port 8000
   ```

5. **Open the app**
   Go to **http://127.0.0.1:8000**, click **Answer** and allow microphone access. For the reception flow, decline and choose **Call hospital**. Both are browser simulations. Audio streams to Gemini and is recorded locally. Use fictional patient details. Use headphones to reduce speaker echo.

## Running Tests
```powershell
python tests/test_integration.py  # add --live for provider test
python tests/test_regression_and_100.py
python tests/test_appointment_desk_audit.py
python tests/test_adversarial_stress.py
python tests/test_red_team.py
```

## Notes & Limitations
- `.env` and call recordings (`logs/*.mp3`, `logs/*.json`) are git-ignored for privacy and security.
- Bookings are persisted locally in `data/records.json` (no live hospital HMS/CRM API connected).
- Live telephony call transfer is not connected in version 1 (`transfer_to_human` logs a follow-up request).
- Free-tier Gemini Live API rate limits: `5 RPM` / `20 RPD`.
