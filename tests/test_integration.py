"""Comprehensive integration test suite for Yashoda Hospitals Secunderabad voice agent."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
load_dotenv(ROOT / ".env")

import os
from fastapi.testclient import TestClient
from google.genai import types

from server.gemini_session import DEFAULT_MODEL, build_live_config, create_genai_client
from server.main import app
from server.prompt_loader import build_system_prompt, load_business_config
from server.tenglish import telugu_to_tenglish
from server.tools import execute_tool
from server import booking_engine
from datetime import timedelta
import tempfile


def assert_eq(label: str, actual, expected):
    if actual != expected:
        raise AssertionError(f"FAIL [{label}]: expected {expected!r}, got {actual!r}")
    print(f"PASS [{label}]: {actual!r}")


def assert_true(label: str, cond: bool, detail: str = ""):
    if not cond:
        raise AssertionError(f"FAIL [{label}]: {detail}")
    print(f"PASS [{label}]" + (f" -> {detail}" if detail else ""))


def test_data_and_config():
    print("\n=== 1. Data & Config ===")
    h = json.loads((ROOT / "data" / "hospital.json").read_text(encoding="utf-8"))
    info = h["1_hospital_information"]
    assert_eq("hospital.name", info["name"], "Yashoda Hospitals")
    assert_eq("hospital.branch", info["branch"], "Secunderabad")
    assert_eq("appointments_phone", info["appointments"], "04067232348")
    assert_eq("departments_count", len(h["2_departments"]), 53)
    assert_eq("doctors_count", len(h["3_doctors"]), 67)
    assert_eq("services_count", len(h["5_services_and_facilities"]), 200)

    biz = load_business_config()
    assert_eq("default_voice", biz["voice"]["default"], "te-in-csagent-5")
    prompt = build_system_prompt(biz)
    assert_true("prompt_has_yashoda", "Yashoda Hospitals, Secunderabad" in prompt)
    assert_true("prompt_has_no_sai", "sai hospital" not in prompt.lower() and "vijayawada" not in prompt.lower())

    cfg = build_live_config(biz=biz)
    assert_eq("live_voice", cfg.speech_config.voice_config.prebuilt_voice_config.voice_name, "te-in-csagent-5")
    assert_eq("vad_silence_ms", cfg.realtime_input_config.automatic_activity_detection.silence_duration_ms, 1000)
    assert_eq("tools_count", len(cfg.tools[0].function_declarations), 16)
    assert_true("no_thinking_config", cfg.thinking_config is None)
    assert_true("has_resumption", cfg.session_resumption is not None)
    assert_true("has_compression", cfg.context_window_compression is not None)


def test_tools():
    print("\n=== 2. Tools (Read + Write + Validation) ===")
    info = execute_tool("get_hospital_info", {})
    assert_eq("get_hospital_info.branch", info["hospital"]["branch"], "Secunderabad")

    depts = execute_tool("list_departments", {"query": "cardio"})
    assert_true("list_departments(cardio)", depts["count"] >= 2, str(depts["departments"]))

    docs = execute_tool("search_doctors", {"query": "cardiology"})
    assert_true("search_doctors(cardiology)", docs["count"] >= 1, str([d["name"] for d in docs["doctors"]]))

    no_docs = execute_tool("search_doctors", {"query": "zzzz_not_a_doctor"})
    assert_eq("search_doctors(missing)", no_docs["count"], 0)

    svcs = execute_tool("search_services", {"query": "mri"})
    assert_true("search_services(mri)", svcs["count"] >= 1, str([s["name"] for s in svcs["tests"]]))

    route = execute_tool("route_enquiry", {"enquiry": "fever"})
    assert_true("route_enquiry(fever)", len(route["matches"]) >= 1, str(route["matches"][0]))

    temp = tempfile.TemporaryDirectory()
    original = booking_engine.RECORDS_PATH
    RECORDS_PATH = booking_engine.RECORDS_PATH = Path(temp.name) / "records.json"
    # Backup records.json so test leaves workspace clean
    backup = RECORDS_PATH.read_text(encoding="utf-8") if RECORDS_PATH.is_file() else '{"records":[],"bookings":[],"human_requests":[]}'
    try:
        # Invalid create
        bad = execute_tool("create_booking", {"name": "", "doctor_or_department": "Cardiology", "date": "2026-12-25", "time": "10:00"})
        assert_eq("create_booking(invalid)", bad["success"], False)

        # Valid create -> lookup -> unconfirmed cancel (must fail) -> confirmed cancel (must pass)
        doctor = docs["doctors"][0]["name"]
        date = (booking_engine.now_ist().date() + timedelta(days=8)).isoformat()
        args = dict(name="Test User", doctor_or_department=doctor, date=date, time="10:00", confirmed=True)
        assert_eq("no draft", execute_tool("create_booking", args)["success"], False)
        draft = execute_tool("prepare_booking", dict(name="Test User", doctor_name=doctor, date=date, time="10:00"))
        args["idempotency_key"] = draft["idempotency_key"]
        created = execute_tool("create_booking", args)
        assert_eq("create_booking(valid)", created["success"], True)
        bid = created["booking"]["id"]

        found = execute_tool("lookup_record", {"record_id": bid})
        assert_eq("lookup_record(valid)", found["found"], True)

        unconf = execute_tool("cancel_booking", {"record_id": bid, "confirmed": False})
        assert_eq("cancel_booking(unconfirmed_rejected)", unconf["success"], False)

        canc = execute_tool("cancel_booking", {"record_id": bid, "confirmed": True})
        assert_eq("cancel_booking(confirmed)", canc["success"], True)

        human = execute_tool("request_human", {"reason": "Test callback request"})
        assert_eq("request_human(valid)", human["success"], True)
    finally:
        booking_engine.RECORDS_PATH = original
        temp.cleanup()


def test_tenglish_and_web():
    print("\n=== 3. Tenglish Transliterator & Web Endpoints ===")
    ten = telugu_to_tenglish("హలో అండి, యశోద హాస్పిటల్స్ సికింద్రాబాద్ నుంచి శ్రావణిని.")
    assert_true("tenglish_no_telugu_chars", all(not ("\u0C00" <= ch <= "\u0C7F") for ch in ten), ten)

    client = TestClient(app)
    assert_eq("GET /", client.get("/").status_code, 200)
    assert_eq("GET /static/app.js", client.get("/static/app.js").status_code, 200)
    assert_eq("GET /static/mic-worklet.js", client.get("/static/mic-worklet.js").status_code, 200)
    assert_eq("GET /static/style.css", client.get("/static/style.css").status_code, 200)
    cfg = client.get("/api/config")
    assert_eq("GET /api/config status", cfg.status_code, 200)
    assert_eq("GET /api/config company", cfg.json()["company"], "Yashoda Hospitals, Secunderabad")
    assert_eq("GET /api/config default_voice", cfg.json()["default_voice"], "te-in-csagent-5")


async def test_live_gemini_tool_call():
    print("\n=== 4. Live Gemini Live API Tool-Call Test ===")
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        print("SKIP [live_gemini]: GEMINI_API_KEY not set")
        return

    client = create_genai_client(api_key)
    config = build_live_config()
    tools_called: list[str] = []
    reply_chunks: list[str] = []
    audio_bytes_total = 0

    async with client.aio.live.connect(model=DEFAULT_MODEL, config=config) as session:
        await session.send_realtime_input(
            text="Yashoda Hospitals Secunderabad lo Cardiology doctors evaru unnaaru? fee entha?"
        )
        # Allow up to 2 turn loops (tool call -> tool response -> final spoken answer)
        for _ in range(3):
            turn_done = False
            async for response in session.receive():
                if response.tool_call and response.tool_call.function_calls:
                    fresps = []
                    for fc in response.tool_call.function_calls:
                        tools_called.append(fc.name)
                        res = execute_tool(fc.name, dict(fc.args or {}))
                        fresps.append(
                            types.FunctionResponse(id=fc.id, name=fc.name, response={"result": res})
                        )
                    await session.send_tool_response(function_responses=fresps)
                    continue
                sc = response.server_content
                if not sc:
                    continue
                if sc.output_transcription and sc.output_transcription.text:
                    reply_chunks.append(sc.output_transcription.text.strip())
                if sc.model_turn and sc.model_turn.parts:
                    for p in sc.model_turn.parts:
                        if p.inline_data and p.inline_data.data:
                            audio_bytes_total += len(p.inline_data.data)
                if sc.turn_complete:
                    turn_done = True
                    break
            if turn_done and reply_chunks:
                break

    full_reply = telugu_to_tenglish(" ".join(reply_chunks))
    print(f"Tools called: {tools_called}")
    print(f"Audio bytes received: {audio_bytes_total}")
    print(f"Reply (Tenglish): {full_reply}")
    assert_true("live_called_tool", "search_doctors" in tools_called, str(tools_called))
    assert_true("live_audio_received", audio_bytes_total > 1000, f"{audio_bytes_total} bytes")
    assert_true("live_reply_nonempty", len(full_reply) > 10, full_reply)


def main() -> int:
    test_data_and_config()
    test_tools()
    test_tenglish_and_web()
    if "--live" in sys.argv:
        asyncio.run(test_live_gemini_tool_call())
    print("\nALL INTEGRATION TESTS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
