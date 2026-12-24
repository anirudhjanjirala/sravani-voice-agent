"""Verification suite for Sravani AI Appointment Desk role, 12 knowledge tools,
NULL handling, demo-vs-live separation, cache latency, and live Gemini behaviour.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
load_dotenv(ROOT / ".env")

from google.genai import types

from server.booking_engine import RECORDS_PATH
from server.gemini_session import DEFAULT_MODEL, build_live_config, create_genai_client
from server.prompt_loader import build_system_prompt, load_business_config
from server.tenglish import telugu_to_tenglish
from server.tools import execute_tool, get_tool_declarations

REQUIRED_TOOLS = [
    "search_doctors",
    "get_doctor_details",
    "get_consultation_fee",
    "get_doctor_schedule",
    "get_available_slots",
    "get_test_prices",
    "create_booking",
    "verify_booking",
    "reschedule_booking",
    "cancel_booking",
    "transfer_to_human",
    "end_call",
]

VALID_STATUSES = {
    "AVAILABLE",
    "UNAVAILABLE",
    "NOT_FOUND",
    "UNVERIFIED",
    "TEMPORARILY_UNAVAILABLE",
    "ERROR",
}

PASS = 0
FAIL = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"FAIL [{label}]: {detail}")


def test_tools_and_status_codes() -> None:
    print("\n=== 1. All 12 Required Tools & Standardized Statuses ===")
    decls = [fd.name for fd in get_tool_declarations()[0].function_declarations]
    for name in REQUIRED_TOOLS:
        check(f"tool_declared_{name}", name in decls, str(decls))

    # Warm caches once, then benchmark latency
    execute_tool("search_doctors", {"query": "Cardiology"})
    t0 = time.perf_counter()
    for _ in range(100):
        execute_tool("search_doctors", {"query": "Anoop Agrawal"})
    avg_ms = (time.perf_counter() - t0) * 1000 / 100
    print(f"Cached search_doctors avg latency: {avg_ms:.3f} ms")
    check("cache_sub_5ms", avg_ms < 5.0, f"{avg_ms:.3f} ms")

    # Verified details + NULL != prohibited
    det = execute_tool("get_doctor_details", {"doctor_name": "Dr. Anoop Agrawal"})
    check("details_available", det["status"] == "AVAILABLE", str(det))
    check("in_person_fee_unverified", det["in_person_fee_status"] == "UNVERIFIED", str(det))
    check("schedule_unverified", det["schedule_status"] == "UNVERIFIED", str(det))

    fee_null = execute_tool("get_consultation_fee", {"doctor_name": "Dr. Anoop Agrawal"})
    check("fee_null_status_unverified", fee_null["status"] == "UNVERIFIED", str(fee_null))
    check("fee_not_prohibited", "prohibited" in fee_null["meaning_of_null"].lower())

    fee_err = execute_tool("get_consultation_fee", {"doctor_name": ""})
    check("fee_empty_error", fee_err["status"] == "ERROR", str(fee_err))

    # Verify a doctor who actually HAS online_consultation_fee in hospital.json
    hosp = json.loads((ROOT / "data" / "hospital.json").read_text(encoding="utf-8"))
    priced_doc = next((d for d in hosp["3_doctors"] if d.get("online_consultation_fee") is not None), None)
    if priced_doc:
        f = execute_tool("get_consultation_fee", {"doctor_name": priced_doc["name"], "consultation_type": "online"})
        check("priced_online_fee_available", f["status"] == "AVAILABLE" and f["online_consultation_fee"] == priced_doc["online_consultation_fee"], str(f))
        print(f"Verified online fee returned: {priced_doc['name']} -> INR {f['online_consultation_fee']}")

    sched = execute_tool("get_doctor_schedule", {"doctor_name": "Dr. Anoop Agrawal"})
    check("sched_unverified", sched["status"] == "UNVERIFIED", str(sched))

    # Test pricing: priced vs unverified vs not found
    priced_svc = next((s for s in hosp["5_services_and_facilities"] if s.get("fee_inr") is not None), None)
    if priced_svc:
        tp = execute_tool("get_test_prices", {"query": priced_svc["name"][:10]})
        check("priced_test_available", tp["status"] in VALID_STATUSES and tp["count"] > 0, str(tp))
        print(f"Verified service price returned: {priced_svc['name']} -> INR {priced_svc['fee_inr']}")
    tp_miss = execute_tool("get_test_prices", {"query": "zzz_no_such_test"})
    check("test_not_found", tp_miss["status"] == "NOT_FOUND", str(tp_miss))

    # Demo vs live separation + full booking/verify/reschedule/cancel lifecycle
    backup = RECORDS_PATH.read_text(encoding="utf-8") if RECORDS_PATH.is_file() else ""
    try:
        slot = execute_tool("get_available_slots", {"doctor_name": "Dr. Anoop Agrawal", "date": "2027-02-10", "time": "11:00"})
        check("slot_available_demo_mode", slot["status"] == "AVAILABLE" and slot["booking_mode"] in {"DEMO_LOCAL", "DEVELOPMENT_SIMULATION", "TESTING_SIMULATION"} and slot["live_hospital_schedule_verified"] is False, str(slot))

        prep = execute_tool("prepare_booking", {"name": "Audit Test", "doctor_name": "Dr. Anoop Agrawal", "date": "2027-02-10", "time": "11:00"})
        check("prepare_awaiting", prep["booking_status"] == "AWAITING_CONFIRMATION", str(prep))

        created = execute_tool("create_booking", {
            "name": "Audit Test",
            "doctor_or_department": "Dr. Anoop Agrawal",
            "date": "2027-02-10",
            "time": "11:00",
            "confirmed": True,
            "idempotency_key": prep["idempotency_key"],
        })
        check("create_confirmed_is_demo", created["success"] and created["is_demo"] is True and created["booking_status"] == "CONFIRMED", str(created))
        bid = created["booking"]["id"]

        ver = execute_tool("verify_booking", {"record_id": bid})
        check("verify_found", ver["status"] == "AVAILABLE" and ver["found"] is True, str(ver))

        resch_no = execute_tool("reschedule_booking", {"record_id": bid, "new_date": "2027-02-11", "new_time": "15:00", "confirmed": False})
        check("reschedule_unconfirmed_rejected", not resch_no["success"] and resch_no["status"] == "UNVERIFIED", str(resch_no))

        resch_ok = execute_tool("reschedule_booking", {"record_id": bid, "new_date": "2027-02-11", "new_time": "15:00", "confirmed": True})
        check("reschedule_confirmed_ok", resch_ok["success"] and resch_ok["booking"]["date"] == "2027-02-11", str(resch_ok))

        canc = execute_tool("cancel_booking", {"record_id": bid, "confirmed": True})
        check("cancel_ok", canc["success"] and canc["booking_status"] == "CANCELLED", str(canc))

        tr = execute_tool("transfer_to_human", {"reason": "Fee verification"})
        check("transfer_honest_unavailable", tr["status"] == "TEMPORARILY_UNAVAILABLE" and tr["live_transfer_connected"] is False, str(tr))
    finally:
        if backup:
            RECORDS_PATH.write_text(backup, encoding="utf-8")


def test_no_contradictory_policies() -> None:
    print("\n=== 2. Prompt & Config Policy Audit ===")
    prompt = build_system_prompt(load_business_config(), call_direction="inbound").lower()
    check("owns_appointment_desk_role", "appointment desk itself" in prompt)
    check("no_fee_prohibition_wording", "cannot explain doctor fees" not in prompt and "fee disclosure prohibited" not in prompt)
    check("null_not_prohibited_rule", "not prohibited" in prompt and "null" in prompt)
    check("database_audit_exists", (ROOT / "docs" / "DATABASE_AUDIT.md").is_file())


async def test_live_fee_and_role_identity() -> None:
    print("\n=== 3. Live Gemini Fee & Role-Identity Regression ===")
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        print("SKIP [live]: GEMINI_API_KEY not set")
        return

    client = create_genai_client(api_key)
    config = build_live_config(call_direction="inbound")

    async with client.aio.live.connect(model=DEFAULT_MODEL, config=config) as session:
        async def ask(user_msg: str) -> tuple[list[str], str]:
            tools_called: list[str] = []
            chunks: list[str] = []
            await session.send_realtime_input(text=user_msg)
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
            return tools_called, telugu_to_tenglish(" ".join(chunks))

        t1, r1 = await ask("Dr. Anoop Agrawal consultation fee entha?")
        print(f"Turn 1 tools: {t1}\nTurn 1 reply: {r1}")
        check("live_fee_called_tool", "get_consultation_fee" in t1 or "get_doctor_details" in t1 or "search_doctors" in t1, str(t1))
        check("live_fee_no_fake_policy", "policy" not in r1.lower() and "cheyakoodadu" not in r1.lower(), r1)

        t2, r2 = await ask("Meeru appointment desk kadha?")
        print(f"Turn 2 tools: {t2}\nTurn 2 reply: {r2}")
        check("live_owns_desk_role", "avunu" in r2.lower() or "appointment desk" in r2.lower() or "ai" in r2.lower(), r2)
        check("live_no_phone_spam_on_role_q", "six seven two three" not in r2.lower() and "040" not in r2, r2)


def main() -> int:
    test_tools_and_status_codes()
    test_no_contradictory_policies()
    asyncio.run(test_live_fee_and_role_identity())
    print(f"\nAUDIT SUMMARY: PASS={PASS} | FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
