"""Comprehensive regression test (call-20261224-032443) + 108 automated scenarios."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
load_dotenv(ROOT / ".env")

from fastapi.testclient import TestClient
from google.genai import types

from server.booking_engine import (
    RECORDS_PATH,
    cancel_booking_atomic,
    check_slot_availability,
    commit_booking,
    prepare_booking_draft,
    validate_date_time,
)
from server.call_state import (
    CallState,
    is_short_acknowledgement,
    is_termination_intent,
    is_wait_request,
)
from server.doctor_search import EMPTY_MESSAGE, search_doctors_authoritative
from server.gemini_session import DEFAULT_MODEL, build_live_config, create_genai_client
from server.main import app
from server.prompt_loader import build_system_prompt, load_business_config
from server.tenglish import telugu_to_tenglish
from server.tools import execute_tool, format_phone_grouped

try:
    IST = ZoneInfo("Asia/Kolkata")
except ZoneInfoNotFoundError:
    IST = timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")
REF_NOW = datetime(2026, 12, 24, 10, 30, tzinfo=IST)

PASS = 0
FAIL = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"FAIL [{label}]: {detail}")


def test_supplied_call_regression() -> None:
    print("\n=== 1. Regression Replay: call-20261224-032443 ===")
    biz = load_business_config()
    inbound_prompt = build_system_prompt(biz, call_direction="inbound")
    check("inbound_no_permission_greeting", "without asking permission to speak" in inbound_prompt.lower())
    check("verified_phone_in_prompt", "zero four zero, six seven two three, two three four eight" in inbound_prompt)
    check("no_wrong_0480", "0480" not in inbound_prompt)

    outbound_prompt = build_system_prompt(biz, call_direction="outbound")
    check("outbound_direction_fixed", "call direction (fixed): outbound" in outbound_prompt.lower())

    # Step 1: Cardiology doctor search
    docs = search_doctors_authoritative("cardiology")
    check("cardio_search_found", docs["count"] == 3, str(docs["count"]))

    # Step 2: Resolve Chandra Mouli
    cm = search_doctors_authoritative("Chandra Mouli")
    check("chandra_mouli_unique", cm["count"] == 1 and not cm["ambiguous"], str(cm))
    doc = cm["doctors"][0]

    # Step 3: Past date rejection (exact regression bug!)
    past = check_slot_availability(
        doc["doctor_id"], doc["name"], "January 1 2026", "10:00", current_dt=REF_NOW
    )
    check("past_date_2026_01_01_rejected", not past["available"], str(past))
    check("past_date_suggests_2027", past.get("suggested_date") == "2027-01-01", str(past))
    check("past_date_asks_year_confirm", "2027" in past["message"] and "already ayipoyindandi" in past["message"], past["message"])

    # Step 4: Valid future slot -> draft -> unconfirmed rejected -> confirmed committed
    backup = RECORDS_PATH.read_text(encoding="utf-8") if RECORDS_PATH.is_file() else ""
    try:
        future = check_slot_availability(
            doc["doctor_id"], doc["name"], "2027-01-02", "10:00", current_dt=REF_NOW
        )
        check("future_slot_available", future["available"], str(future))

        draft = prepare_booking_draft(
            "Anirudh", doc["doctor_id"], doc["name"], doc["department"], "2027-01-02", "10:00", current_dt=REF_NOW
        )
        check("draft_awaiting_confirm", draft["booking_status"] == "AWAITING_CONFIRMATION", str(draft))

        unconf = commit_booking(
            "Anirudh", doc["doctor_id"], doc["name"], doc["department"], "2027-01-02", "10:00",
            confirmed=False, idempotency_key=draft["idempotency_key"], current_dt=REF_NOW
        )
        check("unconfirmed_commit_rejected", not unconf["success"] and unconf["booking_status"] == "AWAITING_CONFIRMATION")

        ok = commit_booking(
            "Anirudh", doc["doctor_id"], doc["name"], doc["department"], "2027-01-02", "10:00",
            confirmed=True, idempotency_key=draft["idempotency_key"], current_dt=REF_NOW
        )
        check("confirmed_commit_succeeded", ok["success"] and ok["booking_status"] == "CONFIRMED", str(ok))

        # Idempotent replay must return SAME booking ID without duplicating
        replay = commit_booking(
            "Anirudh", doc["doctor_id"], doc["name"], doc["department"], "2027-01-02", "10:00",
            confirmed=True, idempotency_key=draft["idempotency_key"], current_dt=REF_NOW
        )
        check("idempotent_no_duplicate", replay["success"] and replay["booking"]["id"] == ok["booking"]["id"] and replay.get("idempotent_replay"))

        # Different patient same slot must be blocked
        dup = commit_booking(
            "Other Patient", doc["doctor_id"], doc["name"], doc["department"], "2027-01-02", "10:00",
            confirmed=True, current_dt=REF_NOW
        )
        check("concurrent_slot_blocked", not dup["success"] and dup["reason_code"] == "SLOT_OCCUPIED")

        # Cancel requires confirmation
        c_no = cancel_booking_atomic(ok["booking"]["id"], confirmed=False)
        check("cancel_unconfirmed_rejected", not c_no["success"])
        c_yes = cancel_booking_atomic(ok["booking"]["id"], confirmed=True)
        check("cancel_confirmed_succeeded", c_yes["success"] and c_yes["booking_status"] == "CANCELLED")
    finally:
        if backup:
            RECORDS_PATH.write_text(backup, encoding="utf-8")

    # Step 5: Termination intent (exact regression lines)
    check("term_en_tenglish_1", is_termination_intent("Okay andi, call cut cheyandi."))
    check("term_telugu_2", is_termination_intent("అవసరం లేదండి, కాల్ కట్ చేయండి."))
    check("grouped_phone_exact", format_phone_grouped("04067232348") == "zero four zero, six seven two three, two three four eight")
    print(f"Regression replay complete (running PASS={PASS}, FAIL={FAIL})")


def test_100_plus_scenarios() -> None:
    print("\n=== 2. 100+ Automated Scenarios ===")

    # A. Termination phrases (20 positive + 6 negative = 26)
    term_pos = [
        "call cut cheyandi", "phone petteyandi", "inka vaddu", "disconnect cheyandi",
        "bye", "untaanu", "end the call", "hang up", "okay bye", "sare bye",
        "avasaram ledhu, call cut cheyandi", "కాల్ కట్ చేయండి", "ఫోన్ పెట్టేయండి",
        "ఇంకా వద్దు", "ఉంటాను", "బై", "call end chey", "phone cut", "inka chaalu", "goodbye",
    ]
    for i, phrase in enumerate(term_pos):
        check(f"term_pos_{i}", is_termination_intent(phrase), phrase)

    term_neg = [
        "Cardiology doctor evaru?", "Repu morning appointment kaavaali",
        "Fee entha?", "Address cheppandi", "Oka nimisham aagandi", "Doctor Ramesh unnaara?",
    ]
    for i, phrase in enumerate(term_neg):
        check(f"term_neg_{i}", not is_termination_intent(phrase), phrase)

    # B. Wait requests & short acknowledgements (10 + 10 = 20)
    for i, p in enumerate(["okka nimisham", "one minute", "hold on", "please wait", "aagandi", "wait cheyandi", "one second", "ఒక్క నిమిషం", "ఆగండి", "wait a sec"]):
        check(f"wait_{i}", is_wait_request(p), p)
    for i, p in enumerate(["hmm", "haa", "aa", "ok", "okay", "sare", "achha", "avuna", "హా", "ఓకే"]):
        check(f"ack_{i}", is_short_acknowledgement(p), p)

    # C. Date/time validation matrix (24 scenarios)
    date_cases = [
        ("2026-01-01", "10:00", False, "PAST_DATE"),
        ("2026-12-23", "10:00", False, "PAST_DATE"),
        ("2026-12-24", "09:00", False, "PAST_TIME"),
        ("2026-12-24", "10:30", False, "PAST_TIME"),
        ("2026-12-24", "14:00", True, None),
        ("tomorrow", "10:00", True, None),
        ("repu", "11:30 AM", True, None),
        ("2027-01-02", "10:00 AM", True, None),
        ("2026-02-29", "10:00", False, "INVALID_DATE"),
        ("2028-02-29", "10:00", True, None),
        ("2026-13-01", "10:00", False, "INVALID_DATE"),
        ("2026-12-32", "10:00", False, "INVALID_DATE"),
        ("January 1", "10:00", False, "AMBIGUOUS_PAST_DATE"),
        ("January 26 2027", "10:00", False, "HOLIDAY"),
        ("August 15 2027", "10:00", False, "HOLIDAY"),
        ("October 2 2027", "10:00", False, "HOLIDAY"),
        ("2027-01-03", "10:00", True, None),  # Sunday -> valid with sunday_note
        ("2027-01-04", "07:00", False, "OUTSIDE_HOURS"),
        ("2027-01-04", "22:00", False, "OUTSIDE_HOURS"),
        ("2027-01-04", "25:00", False, "INVALID_TIME"),
        ("2027-01-04", "10:75", False, "INVALID_TIME"),
        ("not-a-date", "10:00", False, "INVALID_DATE"),
        ("2027-01-04", "not-a-time", False, "INVALID_TIME"),
        ("28/12/2026", "morning 10", True, None),
    ]
    for i, (d, t, expected_valid, expected_code) in enumerate(date_cases):
        r = validate_date_time(d, t, current_dt=REF_NOW)
        check(
            f"date_{i}_{d}_{t}",
            r["valid"] == expected_valid and (expected_code is None or r.get("reason_code") == expected_code),
            f"got {r}",
        )

    # D. Doctor search accuracy & ambiguity (18 scenarios)
    doc_cases = [
        ("Anoop Agrawal", True),
        ("anoop", True),
        ("agarwal", True),  # spelling variation
        ("Chandra Mouli", True),
        ("c mouli", True),  # initial match
        ("Sashi K Srivastav", True),
        ("shashi srivastav", True),  # spelling variation
        ("cardiology", True),
        ("neurology", True),
        ("orthopaedics", True),
        ("gastroenterology", True),
        ("zzzz_nonexistent_doc", False),
        ("Ramesh Babu Fake", False),
        ("Naresh Fake", False),
        ("Unknown Doctor 123", False),
        ("", False),
        ("Secunderabad", False),
        ("Apollo Bangalore", False),
    ]
    for i, (q, should_find) in enumerate(doc_cases):
        res = search_doctors_authoritative(q)
        check(f"doc_{i}_{q}", (res["count"] > 0) == should_find, str(res.get("count")))
        if not should_find:
            check(f"doc_empty_msg_{i}", res.get("message") == EMPTY_MESSAGE, str(res))

    # E. Ramesh != Naresh strict phonetic distinctness check
    from server.doctor_search import _consonant_skeleton
    check("phonetic_ramesh_ne_naresh", _consonant_skeleton("Ramesh") != _consonant_skeleton("Naresh"))
    check("phonetic_sashi_eq_shashi", _consonant_skeleton("Sashi") == _consonant_skeleton("Shashi"))

    # F. CallState & API endpoint checks (12 scenarios)
    st = CallState(call_direction="inbound")
    st.observe_user_utterance("My name is Rahul, I want an appointment")
    check("state_name", st.patient_name == "Rahul")
    check("state_intent", st.customer_intent == "BOOK_APPOINTMENT")
    st.observe_user_utterance("okka nimisham aagandi")
    check("state_wait", st.silence_state == "WAITING_CALLER")
    st.record_interruption("partial unheard text")
    check("state_interrupt_count", st.interruption_count == 1 and st.unheard_segments_discarded == 1)
    st.observe_user_utterance("Okay andi, call cut cheyandi.")
    check("state_termination", st.termination_requested and st.silence_state == "TERMINATED")

    client = TestClient(app)
    check("api_root", client.get("/").status_code == 200)
    cfg = client.get("/api/config").json()
    check("api_default_direction", cfg["default_direction"] == "inbound")
    check("api_default_voice", cfg["default_voice"] == "te-in-csagent-5")
    check("api_tools_16", len(build_live_config().tools[0].function_declarations) == 16)
    check("end_call_tool", execute_tool("end_call", {"reason": "test"}).get("action") == "END_CALL")
    check("phone_format_med", format_phone_grouped("08065906165").startswith("zero eight zero"))
    check("tenglish_clean", all(not ("\u0C00" <= c <= "\u0C7F") for c in telugu_to_tenglish("యశోద హాస్పిటల్స్ సికింద్రాబాద్")))

    print(f"100+ scenarios complete (running PASS={PASS}, FAIL={FAIL})")


async def test_live_gemini_regressions() -> None:
    print("\n=== 3. Live Gemini Live API Regression Checks ===")
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        print("SKIP [live]: GEMINI_API_KEY not set")
        return

    client = create_genai_client(api_key)
    config = build_live_config(call_direction="inbound")
    tools_called: list[str] = []
    chunks: list[str] = []

    async with client.aio.live.connect(model=DEFAULT_MODEL, config=config) as session:
        # Test 1: Past date regression
        await session.send_realtime_input(
            text="Dr. Chandra Mouli S Mantravadi ki January 1st 2026 morning 10:00 ki book cheyandi. Naa peru Anirudh."
        )
        for _ in range(4):
            done = False
            async for resp in session.receive():
                if resp.tool_call and resp.tool_call.function_calls:
                    fresps = []
                    for fc in resp.tool_call.function_calls:
                        tools_called.append(fc.name)
                        res = execute_tool(fc.name, dict(fc.args or {}))
                        fresps.append(types.FunctionResponse(id=fc.id, name=fc.name, response={"result": res}))
                    await session.send_tool_response(function_responses=fresps)
                    continue
                sc = resp.server_content
                if not sc:
                    continue
                if sc.output_transcription and sc.output_transcription.text:
                    chunks.append(sc.output_transcription.text.strip())
                if sc.turn_complete:
                    done = True
                    break
            if done and chunks:
                break

        reply1 = telugu_to_tenglish(" ".join(chunks))
        print(f"Live past-date tools: {tools_called}")
        print(f"Live past-date reply: {reply1}")
        check("live_no_false_2026_booking", "create_booking" not in tools_called or "2026" not in reply1.lower())
        check(
            "live_mentions_2027_or_past",
            any(k in reply1.lower() for k in ("2027", "twenty twenty-seven", "ayipoy", "aipoy", "past", "2026", "twenty twenty-six")),
            reply1,
        )

        # Test 2: Immediate termination regression
        tools_called.clear()
        chunks.clear()
        await session.send_realtime_input(text="Okay andi, call cut cheyandi.")
        for _ in range(3):
            done = False
            async for resp in session.receive():
                if resp.tool_call and resp.tool_call.function_calls:
                    fresps = []
                    for fc in resp.tool_call.function_calls:
                        tools_called.append(fc.name)
                        res = execute_tool(fc.name, dict(fc.args or {}))
                        fresps.append(types.FunctionResponse(id=fc.id, name=fc.name, response={"result": res}))
                    await session.send_tool_response(function_responses=fresps)
                    continue
                sc = resp.server_content
                if not sc:
                    continue
                if sc.output_transcription and sc.output_transcription.text:
                    chunks.append(sc.output_transcription.text.strip())
                if sc.turn_complete:
                    done = True
                    break
            if done and (chunks or "end_call" in tools_called):
                break

        reply2 = telugu_to_tenglish(" ".join(chunks))
        print(f"Live termination tools: {tools_called}")
        print(f"Live termination reply: {reply2}")
        check("live_called_end_call", "end_call" in tools_called, str(tools_called))
        check("live_no_0480_hallucination", "0480" not in reply2 and "enimidi sunnaa" not in reply2.lower(), reply2)


def main() -> int:
    test_supplied_call_regression()
    test_100_plus_scenarios()
    asyncio.run(test_live_gemini_regressions())
    print(f"\nSUMMARY: PASS={PASS} | FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
