"""Authoritative AI Appointment Desk tools for Sravani — Yashoda Hospitals Secunderabad.

Implements all structured knowledge and transaction tools with standardized status codes:
  AVAILABLE | UNAVAILABLE | NOT_FOUND | UNVERIFIED | TEMPORARILY_UNAVAILABLE | ERROR

Rules:
- In-memory caching of hospital.json (<0.05 ms lookups, invalidated on file mtime change).
- NULL strictly means information unavailable / UNVERIFIED — never confidential, prohibited, or free.
- Demo local bookings are explicitly separated from real hospital reservations.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from google.genai import types

from server.booking_engine import (
    _load_records,
    _save_records_atomic,
    cancel_booking_atomic,
    check_slot_availability as _check_slot_availability,
    commit_booking,
    now_ist,
    prepare_booking_draft,
    reschedule_booking_atomic,
    verify_booking_record,
)
from server.doctor_search import EMPTY_MESSAGE, search_doctors_authoritative

from server.environment import get_environment_config

ROOT = Path(__file__).resolve().parent.parent
HOSPITAL_PATH = ROOT / "data" / "hospital.json"

_HOSPITAL_CACHE: dict = {"mtime": None, "data": None}

_DIGIT_WORDS = {
    "0": "zero", "1": "one", "2": "two", "3": "three", "4": "four",
    "5": "five", "6": "six", "7": "seven", "8": "eight", "9": "nine",
}


def format_phone_grouped(number: str) -> str:
    digits = "".join(ch for ch in str(number or "") if ch.isdigit())
    if not digits:
        return ""
    if len(digits) == 11:
        groups = [digits[:3], digits[3:7], digits[7:]]
    elif len(digits) == 10:
        groups = [digits[:3], digits[3:6], digits[6:]]
    else:
        groups = [digits[i : i + 3] for i in range(0, len(digits), 3)]
    return ", ".join(" ".join(_DIGIT_WORDS[d] for d in g) for g in groups)


def _load_hospital() -> dict:
    """Load hospital.json once into RAM; refresh only if modified on disk."""
    mtime = HOSPITAL_PATH.stat().st_mtime
    if _HOSPITAL_CACHE["mtime"] == mtime and _HOSPITAL_CACHE["data"] is not None:
        return _HOSPITAL_CACHE["data"]
    data = json.loads(HOSPITAL_PATH.read_text(encoding="utf-8"))
    _HOSPITAL_CACHE["mtime"] = mtime
    _HOSPITAL_CACHE["data"] = data
    return data


def _resolve_unique_doctor(
    doctor_or_name: str,
    department: str = "",
    branch: str = "Secunderabad",
) -> tuple[dict | None, dict | None]:
    res = search_doctors_authoritative(query=doctor_or_name, department=department, branch=branch)
    if res["count"] == 0:
        return None, {
            "status": "NOT_FOUND",
            "success": False,
            "availability_status": "DOCTOR_NOT_FOUND",
            "booking_status": "DRAFT",
            "error": EMPTY_MESSAGE,
        }
    if res.get("ambiguous"):
        return None, {
            "status": "UNVERIFIED",
            "success": False,
            "availability_status": "AMBIGUOUS_DOCTOR",
            "booking_status": "DRAFT",
            "candidates": [d["name"] for d in res["doctors"][:4]],
            "error": "Multiple doctors matched. Please confirm exact doctor name.",
        }
    return res["doctors"][0], None


def get_hospital_info() -> dict:
    """Return verified hospital core info & grouped contact digits."""
    h = _load_hospital()
    info = dict(h.get("1_hospital_information", {}))
    timings = dict(h.get("4_operational_timings", {}))
    info["appointments_spoken"] = format_phone_grouped(info.get("appointments", ""))
    info["medical_enquiries_spoken"] = format_phone_grouped(info.get("medical_enquiries", ""))
    return {
        "status": "AVAILABLE",
        "hospital": info,
        "timings_and_emergency": timings,
        "current_date_ist": now_ist().date().isoformat(),
        "current_time_ist": now_ist().strftime("%H:%M"),
        "note": "Share phone numbers only when asked or when human escalation is genuinely needed.",
    }


def list_departments(query: str = "") -> dict:
    q = (query or "").strip().lower()
    depts = _load_hospital().get("2_departments", [])
    matches = [d["name"] for d in depts if not q or q in d["name"].lower()]
    return {
        "status": "AVAILABLE" if matches else "NOT_FOUND",
        "count": len(matches),
        "departments": matches[:12],
    }


def search_doctors(query: str, department: str = "", branch: str = "Secunderabad") -> dict:
    res = search_doctors_authoritative(query=query, department=department, branch=branch)
    res["status"] = "AVAILABLE" if res["count"] > 0 else "NOT_FOUND"
    return res


def get_doctor_details(doctor_name: str, branch: str = "Secunderabad") -> dict:
    """Return full verified doctor profile, explicitly marking NULL fields as UNVERIFIED."""
    doc, err = _resolve_unique_doctor(doctor_name, branch=branch)
    if err:
        return err
    return {
        "status": "AVAILABLE",
        "doctor": doc,
        "in_person_fee_status": "AVAILABLE" if doc.get("in_person_consultation_fee") is not None else "UNVERIFIED",
        "online_fee_status": "AVAILABLE" if doc.get("online_consultation_fee") is not None else "UNVERIFIED",
        "schedule_status": "AVAILABLE" if doc.get("opd_schedule") else "UNVERIFIED",
        "note": "NULL means not yet updated in this database (NOT prohibited, NOT free, NOT confidential).",
    }


def get_consultation_fee(doctor_name: str = "", consultation_type: str = "both", branch: str = "Secunderabad") -> dict:
    """Retrieve verified consultation fee for a doctor without inventing or hiding data."""
    if not (doctor_name or "").strip():
        return {"status": "ERROR", "error": "Doctor name is required to look up consultation fee."}
    doc, err = _resolve_unique_doctor(doctor_name, branch=branch)
    if err:
        return err

    in_person = doc.get("in_person_consultation_fee")
    online = doc.get("online_consultation_fee")
    if consultation_type == "in_person":
        st = "AVAILABLE" if in_person is not None else "UNVERIFIED"
    elif consultation_type == "online":
        st = "AVAILABLE" if online is not None else "UNVERIFIED"
    else:
        st = "AVAILABLE" if (in_person is not None or online is not None) else "UNVERIFIED"

    return {
        "status": st,
        "doctor_name": doc["name"],
        "department": doc["department"],
        "branch": doc["branch"],
        "currency": doc.get("currency", "INR"),
        "in_person_consultation_fee": in_person,
        "online_consultation_fee": online,
        "fee_source": doc.get("fee_source"),
        "meaning_of_null": "Information not available in database yet (NOT prohibited, NOT confidential, NOT free).",
    }


def get_doctor_schedule(doctor_name: str = "", branch: str = "Secunderabad") -> dict:
    """Return doctor OPD schedule; explicitly marks NULL as UNVERIFIED."""
    if not (doctor_name or "").strip():
        return {"status": "ERROR", "error": "Doctor name is required."}
    doc, err = _resolve_unique_doctor(doctor_name, branch=branch)
    if err:
        return err
    sched = doc.get("opd_schedule")
    return {
        "status": "AVAILABLE" if sched else "UNVERIFIED",
        "doctor_name": doc["name"],
        "branch": doc["branch"],
        "opd_schedule": sched,
        "do_not_refuse": not bool(sched),
        "message": (
            None
            if sched
            else (
                f"{doc['name']} OPD schedule ee database lo inka update avvaledhu (UNVERIFIED — "
                "do NOT say 'veelundadu' or that slots are unavailable! Say honestly that live OPD "
                "timings aren't updated in this database yet, and ask what date/time they prefer)."
            )
        ),
    }


def get_available_slots(doctor_name: str, date: str, time: str, department: str = "", branch: str = "Secunderabad") -> dict:
    """Validate Asia/Kolkata date/time & check local demo slot availability."""
    doc, err = _resolve_unique_doctor(doctor_name, department=department, branch=branch)
    if err:
        return err
    slot = _check_slot_availability(
        doctor_id=doc["doctor_id"],
        doctor_name=doc["name"],
        date_str=date,
        time_str=time,
        branch=branch,
    )
    env_cfg = get_environment_config()
    has_live_schedule = env_cfg.is_production and env_cfg.booking_api_configured
    slot["status"] = slot.get("status") or ("AVAILABLE" if slot.get("available") else "UNAVAILABLE")
    slot["live_hospital_schedule_verified"] = has_live_schedule
    slot["booking_mode"] = env_cfg.booking_mode
    if not has_live_schedule and slot.get("available"):
        slot["note"] = (
            f"Simulated slot ({env_cfg.env} environment). "
            "Do NOT claim this is a live hospital reservation."
        )
    return slot


def get_test_prices(query: str) -> dict:
    """Look up verified diagnostic test / service pricing; never invents min/max ranges."""
    q = (query or "").strip().lower()
    if not q:
        return {"status": "ERROR", "count": 0, "tests": [], "error": "Test or service name is required."}
    services = _load_hospital().get("5_services_and_facilities", [])
    matches = [
        {
            "name": s.get("name"),
            "fee_inr": s.get("fee_inr"),
            "status": "AVAILABLE" if s.get("fee_inr") is not None else "UNVERIFIED",
            "price_status": s.get("price_status"),
            "billing_contact": s.get("billing_contact"),
        }
        for s in services
        if q in str(s.get("name", "")).lower()
    ]
    if not matches:
        return {
            "status": "NOT_FOUND",
            "count": 0,
            "tests": [],
            "message": "Aa test pricing present ee database lo kanipinchatledhandi.",
        }
    any_priced = any(m["fee_inr"] is not None for m in matches)
    return {
        "status": "AVAILABLE" if any_priced else "UNVERIFIED",
        "count": len(matches),
        "tests": matches[:8],
        "meaning_of_null": "Price not available in database yet (never invent a minimum or maximum amount).",
    }


def search_services(query: str) -> dict:
    return get_test_prices(query)


def route_enquiry(enquiry: str) -> dict:
    q = (enquiry or "").strip().lower()
    routing = _load_hospital().get("6_patient_enquiry_routing", {})
    routes = routing.get("routes", [])
    matches = [
        r
        for r in routes
        if any(
            word in str(r.get("enquiry", "")).lower() or word in str(r.get("department", "")).lower()
            for word in q.split()
            if len(word) >= 3
        )
    ]
    return {
        "status": "AVAILABLE" if matches else "NOT_FOUND",
        "purpose": routing.get("purpose"),
        "matches": matches[:5],
    }


def check_slot_availability(doctor_name: str, date: str, time: str, department: str = "", branch: str = "Secunderabad") -> dict:
    return get_available_slots(doctor_name=doctor_name, date=date, time=time, department=department, branch=branch)


def prepare_booking(name: str, doctor_name: str, date: str, time: str, department: str = "", branch: str = "Secunderabad") -> dict:
    doc, err = _resolve_unique_doctor(doctor_name, department=department, branch=branch)
    if err:
        return err
    res = prepare_booking_draft(
        patient_name=name,
        doctor_id=doc["doctor_id"],
        doctor_name=doc["name"],
        department=department or doc["department"],
        date_str=date,
        time_str=time,
        branch=branch,
    )
    env_cfg = get_environment_config()
    res["status"] = "AVAILABLE" if res.get("ready_for_confirmation") else "UNAVAILABLE"
    res["booking_mode"] = env_cfg.booking_mode
    return res


def create_booking(
    name: str,
    doctor_or_department: str,
    date: str,
    time: str,
    confirmed: bool = False,
    idempotency_key: str = "",
    branch: str = "Secunderabad",
) -> dict:
    doc, err = _resolve_unique_doctor(doctor_or_department, branch=branch)
    if err:
        return err
    return commit_booking(
        patient_name=name,
        doctor_id=doc["doctor_id"],
        doctor_name=doc["name"],
        department=doc["department"],
        date_str=date,
        time_str=time,
        confirmed=confirmed is True,
        idempotency_key=idempotency_key,
        branch=branch,
    )


def verify_booking(record_id: str) -> dict:
    return verify_booking_record(record_id)


def lookup_record(record_id: str) -> dict:
    return verify_booking_record(record_id)


def reschedule_booking(record_id: str, new_date: str, new_time: str, confirmed: bool = False) -> dict:
    return reschedule_booking_atomic(record_id=record_id, new_date=new_date, new_time=new_time, confirmed=confirmed is True)


def cancel_booking(record_id: str, confirmed: bool = False) -> dict:
    res = cancel_booking_atomic(record_id=record_id, confirmed=confirmed is True)
    res["status"] = "AVAILABLE" if res.get("success") else ("UNVERIFIED" if not confirmed else "NOT_FOUND")
    return res


def transfer_to_human(reason: str) -> dict:
    """Log a human escalation request (live telephony transfer not connected in v1)."""
    clean_reason = (reason or "").strip()
    if not clean_reason:
        return {"status": "ERROR", "success": False, "error": "Reason is required."}
    records = _load_records()
    req_id = "ESC-" + uuid.uuid4().hex[:6].upper()
    entry = {
        "id": req_id,
        "reason": clean_reason,
        "status": "PENDING_HUMAN_FOLLOWUP",
        "created_at": now_ist().isoformat(timespec="seconds"),
    }
    records.setdefault("human_requests", []).insert(0, entry)
    _save_records_atomic(records)
    return {
        "status": "TEMPORARILY_UNAVAILABLE",
        "success": True,
        "live_transfer_connected": False,
        "escalation": entry,
        "note": "Live phone transfer is not connected in v1; logged a human follow-up request honestly.",
    }


def request_human(reason: str) -> dict:
    return transfer_to_human(reason)


def end_call(reason: str = "caller_requested") -> dict:
    return {
        "status": "AVAILABLE",
        "success": True,
        "action": "END_CALL",
        "reason": reason,
        "note": "Say exactly one warm 2-3 word goodbye right now: 'Sare, bye!' — no extra questions or phone numbers.",
    }


TOOL_FUNCTIONS = {
    "get_hospital_info": get_hospital_info,
    "list_departments": list_departments,
    "search_doctors": search_doctors,
    "get_doctor_details": get_doctor_details,
    "get_consultation_fee": get_consultation_fee,
    "get_doctor_schedule": get_doctor_schedule,
    "get_available_slots": get_available_slots,
    "get_test_prices": get_test_prices,
    "search_services": search_services,
    "route_enquiry": route_enquiry,
    "check_slot_availability": check_slot_availability,
    "prepare_booking": prepare_booking,
    "create_booking": create_booking,
    "verify_booking": verify_booking,
    "lookup_record": lookup_record,
    "reschedule_booking": reschedule_booking,
    "cancel_booking": cancel_booking,
    "transfer_to_human": transfer_to_human,
    "request_human": request_human,
    "end_call": end_call,
}


def get_tool_declarations() -> list[types.Tool]:
    """Return Gemini Live Tool declarations for the AI Appointment Desk."""
    return [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name="get_hospital_info",
                    description="Get verified hospital address, contacts, timings, and current Asia/Kolkata date/time.",
                    parameters=types.Schema(type="OBJECT", properties={}),
                ),
                types.FunctionDeclaration(
                    name="list_departments",
                    description="List or filter hospital departments.",
                    parameters=types.Schema(type="OBJECT", properties={"query": types.Schema(type="STRING")}),
                ),
                types.FunctionDeclaration(
                    name="search_doctors",
                    description="Authoritative doctor search by exact name, partial name, initial, department, or branch.",
                    parameters=types.Schema(
                        type="OBJECT",
                        properties={
                            "query": types.Schema(type="STRING"),
                            "department": types.Schema(type="STRING"),
                            "branch": types.Schema(type="STRING"),
                        },
                        required=["query"],
                    ),
                ),
                types.FunctionDeclaration(
                    name="get_doctor_details",
                    description="Get full doctor profile including fee/schedule status (NULL means unavailable/UNVERIFIED, not prohibited).",
                    parameters=types.Schema(
                        type="OBJECT",
                        properties={
                            "doctor_name": types.Schema(type="STRING"),
                            "branch": types.Schema(type="STRING"),
                        },
                        required=["doctor_name"],
                    ),
                ),
                types.FunctionDeclaration(
                    name="get_consultation_fee",
                    description="Get verified in-person/online consultation fee for a doctor. Uses currently selected doctor if omitted.",
                    parameters=types.Schema(
                        type="OBJECT",
                        properties={
                            "doctor_name": types.Schema(type="STRING"),
                            "consultation_type": types.Schema(type="STRING"),
                            "branch": types.Schema(type="STRING"),
                        },
                    ),
                ),
                types.FunctionDeclaration(
                    name="get_doctor_schedule",
                    description="Get OPD schedule for a doctor (returns UNVERIFIED if missing in DB).",
                    parameters=types.Schema(
                        type="OBJECT",
                        properties={
                            "doctor_name": types.Schema(type="STRING"),
                            "branch": types.Schema(type="STRING"),
                        },
                    ),
                ),
                types.FunctionDeclaration(
                    name="get_available_slots",
                    description="Validate Asia/Kolkata date/time and check local demo slot availability.",
                    parameters=types.Schema(
                        type="OBJECT",
                        properties={
                            "doctor_name": types.Schema(type="STRING"),
                            "date": types.Schema(type="STRING"),
                            "time": types.Schema(type="STRING"),
                            "department": types.Schema(type="STRING"),
                            "branch": types.Schema(type="STRING"),
                        },
                        required=["doctor_name", "date", "time"],
                    ),
                ),
                types.FunctionDeclaration(
                    name="get_test_prices",
                    description="Get verified diagnostic test or service prices. Never invent min/max amounts when NULL.",
                    parameters=types.Schema(
                        type="OBJECT",
                        properties={"query": types.Schema(type="STRING")},
                        required=["query"],
                    ),
                ),
                types.FunctionDeclaration(
                    name="route_enquiry",
                    description="Administrative symptom/enquiry routing (not diagnosis).",
                    parameters=types.Schema(
                        type="OBJECT",
                        properties={"enquiry": types.Schema(type="STRING")},
                        required=["enquiry"],
                    ),
                ),
                types.FunctionDeclaration(
                    name="prepare_booking",
                    description="Validate booking inputs & enter AWAITING_CONFIRMATION before create_booking.",
                    parameters=types.Schema(
                        type="OBJECT",
                        properties={
                            "name": types.Schema(type="STRING"),
                            "doctor_name": types.Schema(type="STRING"),
                            "date": types.Schema(type="STRING"),
                            "time": types.Schema(type="STRING"),
                            "department": types.Schema(type="STRING"),
                            "branch": types.Schema(type="STRING"),
                        },
                        required=["name", "doctor_name", "date", "time"],
                    ),
                ),
                types.FunctionDeclaration(
                    name="create_booking",
                    description="Commit a LOCAL DEMO booking ONLY after explicit caller confirmation (confirmed=true). Never represent demo booking as a live hospital reservation.",
                    parameters=types.Schema(
                        type="OBJECT",
                        properties={
                            "name": types.Schema(type="STRING"),
                            "doctor_or_department": types.Schema(type="STRING"),
                            "date": types.Schema(type="STRING"),
                            "time": types.Schema(type="STRING"),
                            "confirmed": types.Schema(type="BOOLEAN"),
                            "idempotency_key": types.Schema(type="STRING"),
                            "branch": types.Schema(type="STRING"),
                        },
                        required=["name", "doctor_or_department", "date", "time", "confirmed"],
                    ),
                ),
                types.FunctionDeclaration(
                    name="verify_booking",
                    description="Verify persistent booking status by reference ID.",
                    parameters=types.Schema(
                        type="OBJECT",
                        properties={"record_id": types.Schema(type="STRING")},
                        required=["record_id"],
                    ),
                ),
                types.FunctionDeclaration(
                    name="reschedule_booking",
                    description="Reschedule an existing demo booking ONLY after explicit caller confirmation.",
                    parameters=types.Schema(
                        type="OBJECT",
                        properties={
                            "record_id": types.Schema(type="STRING"),
                            "new_date": types.Schema(type="STRING"),
                            "new_time": types.Schema(type="STRING"),
                            "confirmed": types.Schema(type="BOOLEAN"),
                        },
                        required=["record_id", "new_date", "new_time", "confirmed"],
                    ),
                ),
                types.FunctionDeclaration(
                    name="cancel_booking",
                    description="Cancel a booking ONLY after explicit caller confirmation.",
                    parameters=types.Schema(
                        type="OBJECT",
                        properties={
                            "record_id": types.Schema(type="STRING"),
                            "confirmed": types.Schema(type="BOOLEAN"),
                        },
                        required=["record_id", "confirmed"],
                    ),
                ),
                types.FunctionDeclaration(
                    name="transfer_to_human",
                    description="Log a human escalation/follow-up request when genuinely needed (live transfer is not connected in v1).",
                    parameters=types.Schema(
                        type="OBJECT",
                        properties={"reason": types.Schema(type="STRING")},
                        required=["reason"],
                    ),
                ),
                types.FunctionDeclaration(
                    name="end_call",
                    description="End the call immediately on caller goodbye/cut request. No extra questions or phone numbers.",
                    parameters=types.Schema(
                        type="OBJECT",
                        properties={"reason": types.Schema(type="STRING")},
                    ),
                ),
            ]
        )
    ]


def execute_tool(name: str, args: dict | None) -> dict:
    fn = TOOL_FUNCTIONS.get(name)
    if not fn:
        return {"status": "ERROR", "error": f"Unknown tool: {name}"}
    try:
        return fn(**(args or {}))
    except Exception as exc:
        return {"status": "ERROR", "error": f"Tool {name} failed: {type(exc).__name__}: {exc}"}
