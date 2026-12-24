"""Authoritative Asia/Kolkata date/time validation and transaction-safe booking engine.

Enforces:
- Runtime current date/time in Asia/Kolkata (NEVER hardcoded)
- Past date, past time, invalid calendar date, leap year, and ambiguous year checks
- Clear year-clarification message (e.g. Jan 1 2026 -> ask if caller meant Jan 1 2027)
- Consultation hour window & holiday checks (configurable, Sunday flagged as confirm-only)
- Transaction-safe booking states:
  DRAFT -> VALIDATING -> SLOT_AVAILABLE -> AWAITING_CONFIRMATION
        -> PROCESSING -> CONFIRMED | PENDING | FAILED | CANCELLED | UNKNOWN
- Atomic slot reservation, idempotency keys, duplicate prevention, rollback on failure
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import uuid
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from server.environment import get_environment_config

ROOT = Path(__file__).resolve().parent.parent
RECORDS_PATH = ROOT / "data" / "records.json"
try:
    IST = ZoneInfo("Asia/Kolkata")
except ZoneInfoNotFoundError:
    # Asia/Kolkata has no DST; fixed UTC+05:30 fallback for Windows without tzdata
    IST = timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")
_BOOKING_LOCK = threading.RLock()

# Demo consultation hours window (note: real individual OPD schedules require desk confirmation)
OPD_START_HOUR = 9
OPD_END_HOUR = 20

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

# Example national holidays (demo calendar)
_HOLIDAYS = {
    (1, 26): "Republic Day",
    (8, 15): "Independence Day",
    (10, 2): "Gandhi Jayanti",
}


def now_ist() -> datetime:
    """Return current runtime datetime in Asia/Kolkata."""
    return datetime.now(IST)


def _load_records() -> dict:
    if not RECORDS_PATH.is_file():
        return {"records": [], "bookings": [], "human_requests": [], "drafts": {}, "idempotency": {}}
    data = json.loads(RECORDS_PATH.read_text(encoding="utf-8"))
    data.setdefault("records", [])
    data.setdefault("bookings", [])
    data.setdefault("human_requests", [])
    data.setdefault("drafts", {})
    data.setdefault("idempotency", {})
    return data


def _save_records_atomic(data: dict) -> None:
    """Atomically write records.json via temp file replace so crashes never corrupt data."""
    RECORDS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = RECORDS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, RECORDS_PATH)


def parse_date_string(raw: str, current_dt: datetime | None = None) -> tuple[date | None, bool, str | None]:
    """Parse ISO, DD/MM/YYYY, relative ('today'/'tomorrow'), or 'January 1 2026'.

    Returns:
      (parsed_date, year_was_explicit, error_message)
    """
    ref = current_dt or now_ist()
    today = ref.date()
    s = (raw or "").strip().lower()
    if not s:
        return None, False, "Date is required."

    if s in {"today", "ivala", "ee roju", "ieroju", "aaj", "आज", "innaiku", "inniki", "indru", "இன்று", "இன்னைக்கு"}:
        return today, True, None
    if s in {"tomorrow", "repu", "kal", "कल", "naalai", "naalaiku", "நாளை", "நாளைக்கு"}:
        return today + timedelta(days=1), True, None
    if s in {"day after tomorrow", "ellundi", "parson", "parso", "परसों", "naalanniku", "marunaal", "நாளன்னைக்கு"}:
        return today + timedelta(days=2), True, None

    # ISO YYYY-MM-DD
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))), True, None
        except ValueError:
            return None, True, f"Invalid calendar date: {raw}."

    # DD/MM/YYYY or DD-MM-YYYY
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", s)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1))), True, None
        except ValueError:
            return None, True, f"Invalid calendar date: {raw}."

    # "January 1 2026" / "1st January 2026" / "January 1"
    s_clean = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", s).replace(",", " ")
    s_clean = re.sub(r"\s+", " ", s_clean).strip()
    parts = s_clean.split()
    if len(parts) in (2, 3):
        month = day = year = None
        if parts[0] in _MONTHS and parts[1].isdigit():
            month, day = _MONTHS[parts[0]], int(parts[1])
            year = int(parts[2]) if len(parts) == 3 and parts[2].isdigit() else None
        elif parts[1] in _MONTHS and parts[0].isdigit():
            day, month = int(parts[0]), _MONTHS[parts[1]]
            year = int(parts[2]) if len(parts) == 3 and parts[2].isdigit() else None
        if month is not None and day is not None:
            explicit_year = year is not None
            use_year = year if year is not None else today.year
            try:
                return date(use_year, month, day), explicit_year, None
            except ValueError:
                return None, explicit_year, f"Invalid calendar date: {raw}."

    return None, False, f"Could not understand date '{raw}'. Use YYYY-MM-DD (for example {today.isoformat()})."


def parse_time_string(raw: str) -> tuple[dt_time | None, str | None]:
    """Parse HH:MM (24h) or '10:00 AM' / '10 am' / 'morning 10'."""
    s = (raw or "").strip().lower()
    if not s:
        return None, "Time is required."
    s = re.sub(r"\b(?:morning|subah|kaalai|udayam|poddunna)\b|सुबह|காலை", "am", s)
    s = re.sub(r"\b(?:evening|afternoon|night|shaam|dopahar|maalai|madhiyam|madhyanam|saayantram)\b|शाम|दोपहर|மாலை|மதியம்", "pm", s)

    m = re.search(r"(?:(am|pm)\s*)?(\d{1,2})(?::(\d{2}))?(?:\s*(am|pm))?", s)
    if not m:
        return None, f"Could not understand time '{raw}'. Use HH:MM (24-hour)."
    hour = int(m.group(2))
    minute = int(m.group(3) or "0")
    meridiem = m.group(4) or m.group(1)

    if minute < 0 or minute > 59:
        return None, f"Invalid minutes in time '{raw}'."
    if meridiem == "pm" and hour < 12:
        hour += 12
    elif meridiem == "am" and hour == 12:
        hour = 0
    if hour < 0 or hour > 23:
        return None, f"Invalid hour in time '{raw}'."
    return dt_time(hour, minute), None


def validate_date_time(
    raw_date: str,
    raw_time: str,
    current_dt: datetime | None = None,
) -> dict:
    """Strictly validate requested date & time in Asia/Kolkata."""
    ref = current_dt or now_ist()
    parsed_date, explicit_year, d_err = parse_date_string(raw_date, ref)
    if d_err or parsed_date is None:
        return {
            "valid": False,
            "reason_code": "INVALID_DATE",
            "message": d_err or "Invalid date.",
            "current_date_ist": ref.date().isoformat(),
        }

    # Check past date
    if parsed_date < ref.date():
        next_year_date = None
        try:
            next_year_date = date(parsed_date.year + 1, parsed_date.month, parsed_date.day)
        except ValueError:
            next_year_date = None
        label = parsed_date.strftime("%B %-d %Y") if os.name != "nt" else parsed_date.strftime("%B %d %Y").replace(" 0", " ")
        suggestion = (
            f"{label} already ayipoyindandi. Meeru {next_year_date.year} {parsed_date.strftime('%B')} {parsed_date.day} antunnara?"
            if next_year_date and next_year_date >= ref.date()
            else f"{label} already ayipoyindandi. Future date cheppandi."
        )
        return {
            "valid": False,
            "reason_code": "PAST_DATE" if explicit_year else "AMBIGUOUS_PAST_DATE",
            "message": suggestion,
            "suggested_date": next_year_date.isoformat() if next_year_date else None,
            "requires_year_confirmation": bool(next_year_date),
            "current_date_ist": ref.date().isoformat(),
        }

    parsed_time, t_err = parse_time_string(raw_time)
    if t_err or parsed_time is None:
        return {
            "valid": False,
            "reason_code": "INVALID_TIME",
            "message": t_err or "Invalid time.",
            "current_date_ist": ref.date().isoformat(),
        }

    # Check past time on today's date
    if parsed_date == ref.date() and parsed_time <= ref.time():
        return {
            "valid": False,
            "reason_code": "PAST_TIME",
            "message": f"Aa time ({parsed_time.strftime('%H:%M')}) ivala already ayipoyindandi. Later time ledhaa repu date cheppandi.",
            "current_date_ist": ref.date().isoformat(),
        }

    # Check consultation hours window
    if not (OPD_START_HOUR <= parsed_time.hour < OPD_END_HOUR):
        return {
            "valid": False,
            "reason_code": "OUTSIDE_HOURS",
            "message": f"Regular OPD hours demo window {OPD_START_HOUR:02d}:00–{OPD_END_HOUR:02d}:00 madhyalo undhandi. Vere time cheppandi.",
            "current_date_ist": ref.date().isoformat(),
        }

    # Holiday & Sunday notices
    holiday_name = _HOLIDAYS.get((parsed_date.month, parsed_date.day))
    if holiday_name:
        return {
            "valid": False,
            "reason_code": "HOLIDAY",
            "message": f"{parsed_date.isoformat()} {holiday_name} holiday andi. Appointment desk tho confirm cheyali ledhaa vere date choose cheyandi.",
            "current_date_ist": ref.date().isoformat(),
        }

    sunday_note = (
        "Sunday selected doctors matrame untaaru; real availability appointment desk tho confirm cheyali."
        if parsed_date.weekday() == 6
        else None
    )

    return {
        "valid": True,
        "validated_date": parsed_date.isoformat(),
        "validated_weekday": parsed_date.strftime("%A"),
        "validated_time": parsed_time.strftime("%H:%M"),
        "sunday_note": sunday_note,
        "current_date_ist": ref.date().isoformat(),
    }


_SPOKEN_DIGIT = {
    "0": "zero", "1": "one", "2": "two", "3": "three", "4": "four",
    "5": "five", "6": "six", "7": "seven", "8": "eight", "9": "nine",
}


def format_booking_id_spoken(booking_id: str) -> str:
    """Format e.g. 'YSH-2216E9' -> 'Y, S, H, dash, two two one six, E nine'."""
    parts = []
    for ch in (booking_id or "").upper():
        if ch in _SPOKEN_DIGIT:
            parts.append(_SPOKEN_DIGIT[ch])
        elif ch == "-":
            parts.append("—")
        elif ch.isalpha():
            parts.append(ch)
    return " ".join(parts)


def make_slot_id(branch: str, doctor_id: str, validated_date: str, validated_time: str) -> str:
    return f"{branch.upper()}|{doctor_id.upper()}|{validated_date}|{validated_time}"


def make_idempotency_key(patient_name: str, slot_id: str) -> str:
    raw = f"{patient_name.strip().lower()}|{slot_id}".encode("utf-8")
    return "IDEM-" + hashlib.sha256(raw).hexdigest()[:12].upper()


def check_slot_availability(
    doctor_id: str,
    doctor_name: str,
    date_str: str,
    time_str: str,
    branch: str = "Secunderabad",
    current_dt: datetime | None = None,
) -> dict:
    """Validate date/time and check slot occupancy.

    In production mode without an authorized hospital booking backend, reports the
    integration blocker honestly instead of returning a simulated slot as live.
    """
    env_cfg = get_environment_config()
    v = validate_date_time(date_str, time_str, current_dt=current_dt)
    if not v["valid"]:
        return {
            "available": False,
            "availability_status": v["reason_code"],
            "booking_status": "DRAFT",
            "message": v["message"],
            "suggested_date": v.get("suggested_date"),
            "requires_year_confirmation": v.get("requires_year_confirmation", False),
            "current_date_ist": v["current_date_ist"],
        }

    if env_cfg.is_production and not env_cfg.booking_api_configured:
        return {
            "available": False,
            "status": "TEMPORARILY_UNAVAILABLE",
            "availability_status": "PRODUCTION_BACKEND_UNAVAILABLE",
            "booking_status": "BLOCKED",
            "booking_mode": env_cfg.booking_mode,
            "hospital_schedule_verified": False,
            "message": (
                "Live hospital scheduling backend is not connected in production mode. "
                "Cannot verify live slot availability right now."
            ),
        }

    slot_id = make_slot_id(branch, doctor_id, v["validated_date"], v["validated_time"])
    with _BOOKING_LOCK:
        records = _load_records()
        occupied = any(
            b.get("slot_id") == slot_id and b.get("status") in {"CONFIRMED", "Booked (Demo)", "PENDING"}
            for b in records["bookings"]
        )

    if occupied:
        return {
            "available": False,
            "availability_status": "OCCUPIED",
            "booking_status": "DRAFT",
            "slot_id": slot_id,
            "booking_mode": env_cfg.booking_mode,
            "message": "Aa slot already booked undhandi. Vere time check cheyamantara?",
        }

    return {
        "available": True,
        "availability_status": "AVAILABLE",
        "booking_status": "SLOT_AVAILABLE",
        "doctor_id": doctor_id,
        "doctor_name": doctor_name,
        "branch": branch,
        "validated_date": v["validated_date"],
        "validated_weekday": v["validated_weekday"],
        "validated_time": v["validated_time"],
        "slot_id": slot_id,
        "sunday_note": v.get("sunday_note"),
        "booking_mode": env_cfg.booking_mode,
        "hospital_schedule_verified": False,
        "note": (
            f"Simulated slot free ({env_cfg.env} environment). "
            "Do NOT claim this is a live hospital reservation."
        ),
    }


def prepare_booking_draft(
    patient_name: str,
    doctor_id: str,
    doctor_name: str,
    department: str,
    date_str: str,
    time_str: str,
    branch: str = "Secunderabad",
    current_dt: datetime | None = None,
) -> dict:
    """Validate everything and move booking into AWAITING_CONFIRMATION before commit."""
    clean_name = (patient_name or "").strip()
    if len(clean_name) < 2:
        return {
            "ready_for_confirmation": False,
            "booking_status": "DRAFT",
            "error": "Patient name is required before confirming the booking.",
        }

    slot = check_slot_availability(
        doctor_id=doctor_id,
        doctor_name=doctor_name,
        date_str=date_str,
        time_str=time_str,
        branch=branch,
        current_dt=current_dt,
    )
    if not slot.get("available"):
        return {
            "ready_for_confirmation": False,
            "booking_status": "DRAFT",
            "error": slot.get("message", "Slot unavailable."),
            "suggested_date": slot.get("suggested_date"),
            "requires_year_confirmation": slot.get("requires_year_confirmation", False),
        }

    idem_key = make_idempotency_key(clean_name, slot["slot_id"])
    draft = {
        "idempotency_key": idem_key,
        "patient_name": clean_name,
        "branch": branch,
        "department": department,
        "doctor_id": doctor_id,
        "doctor_name": doctor_name,
        "date": slot["validated_date"],
        "weekday": slot.get("validated_weekday"),
        "time": slot["validated_time"],
        "slot_id": slot["slot_id"],
        "booking_status": "AWAITING_CONFIRMATION",
        "created_at": now_ist().isoformat(timespec="seconds"),
    }

    with _BOOKING_LOCK:
        records = _load_records()
        records["drafts"][idem_key] = draft
        _save_records_atomic(records)

    return {
        "ready_for_confirmation": True,
        "booking_created": False,
        "do_not_invent_booking_id": True,
        "booking_status": "AWAITING_CONFIRMATION",
        "idempotency_key": idem_key,
        "draft": draft,
        "read_back_instruction": (
            f"Read back name ({clean_name}), doctor ({doctor_name}), date ({slot['validated_date']}), "
            f"time ({slot['validated_time']}), and ask caller to explicitly confirm ONCE before calling create_booking. "
            "Booking is NOT created yet — NEVER say confirmed or read any YSH booking ID now."
        ),
    }


def commit_booking(
    patient_name: str,
    doctor_id: str,
    doctor_name: str,
    department: str,
    date_str: str,
    time_str: str,
    confirmed: bool = False,
    idempotency_key: str = "",
    branch: str = "Secunderabad",
    current_dt: datetime | None = None,
) -> dict:
    """Atomically commit a booking ONLY after validation + explicit confirmation."""
    if confirmed is not True:
        return {
            "success": False,
            "booking_status": "AWAITING_CONFIRMATION",
            "error": "Explicit caller confirmation is required before committing the booking.",
        }

    clean_name = (patient_name or "").strip()
    if len(clean_name) < 2:
        return {
            "success": False,
            "booking_status": "FAILED",
            "error": "Patient name is required.",
        }

    v = validate_date_time(date_str, time_str, current_dt=current_dt)
    if not v["valid"]:
        return {
            "success": False,
            "booking_status": "FAILED",
            "reason_code": v["reason_code"],
            "error": v["message"],
            "suggested_date": v.get("suggested_date"),
            "requires_year_confirmation": v.get("requires_year_confirmation", False),
        }

    env_cfg = get_environment_config()
    if env_cfg.is_production and not env_cfg.booking_api_configured:
        return {
            "success": False,
            "status": "TEMPORARILY_UNAVAILABLE",
            "booking_status": "BLOCKED",
            "booking_mode": env_cfg.booking_mode,
            "reason_code": "PRODUCTION_BACKEND_UNAVAILABLE",
            "error": (
                "Authorized hospital booking backend is not connected in production mode. "
                "Local simulation is disabled in production; no appointment was created."
            ),
        }

    slot_id = make_slot_id(branch, doctor_id, v["validated_date"], v["validated_time"])
    idem_key = (idempotency_key or "").strip().upper() or make_idempotency_key(clean_name, slot_id)

    with _BOOKING_LOCK:
        records = _load_records()

        # Idempotency check: return existing confirmed booking without creating duplicate
        existing_id = records["idempotency"].get(idem_key)
        if existing_id:
            for b in records["bookings"]:
                if b.get("id") == existing_id:
                    if b.get("slot_id") != slot_id or b.get("name") != clean_name:
                        return {"success": False, "booking_status": "FAILED", "error": "Booking details changed. Prepare again."}
                    return {
                        "success": True,
                        "booking_status": b.get("status", "CONFIRMED"),
                        "idempotent_replay": True,
                        "booking": b,
                    }

        # Atomic duplicate/slot protection
        for b in records["bookings"]:
            if b.get("slot_id") == slot_id and b.get("status") in {"CONFIRMED", "Booked (Demo)", "PENDING"}:
                return {
                    "success": False,
                    "booking_status": "FAILED",
                    "reason_code": "SLOT_OCCUPIED",
                    "error": "Aa slot already book ayipoyindandi. Vere time choose cheyandi.",
                }

        draft = records["drafts"].get(idem_key)
        if not draft or draft["slot_id"] != slot_id or draft["patient_name"] != clean_name:
            return {
                "success": False,
                "status": "UNVERIFIED",
                "booking_status": "AWAITING_CONFIRMATION",
                "do_not_invent_booking_id": True,
                "error": (
                    "Booking NOT created yet. Call prepare_booking first, wait for explicit yes, "
                    "then call create_booking with the returned idempotency_key. NEVER invent a YSH booking ID!"
                ),
            }
        booking_id = "YSH-" + uuid.uuid4().hex[:6].upper()
        booking = {
            "id": booking_id,
            "idempotency_key": idem_key,
            "slot_id": slot_id,
            "hospital": "Yashoda Hospitals, Secunderabad",
            "branch": branch,
            "name": clean_name,
            "department": department,
            "doctor_id": doctor_id,
            "doctor_name": doctor_name,
            "date": v["validated_date"],
            "time": v["validated_time"],
            "status": "CONFIRMED",
            "booking_type": env_cfg.booking_mode,
            "environment": env_cfg.env,
            "is_demo": env_cfg.allow_local_simulation,
            "hospital_schedule_verified": False,
            "created_at": now_ist().isoformat(timespec="seconds"),
        }

        snapshot = json.loads(json.dumps(records))
        try:
            records["bookings"].insert(0, booking)
            records["idempotency"][idem_key] = booking_id
            records["drafts"].pop(idem_key, None)
            _save_records_atomic(records)
        except Exception as exc:
            # Rollback in-memory state if persistence fails
            _save_records_atomic(snapshot)
            return {
                "success": False,
                "status": "ERROR",
                "booking_status": "FAILED",
                "error": f"Persistence failed and rolled back: {type(exc).__name__}",
            }

        # Verify persisted booking exists before reporting CONFIRMED
        verified = _load_records()
        persisted = next((b for b in verified["bookings"] if b.get("id") == booking_id), None)
        if not persisted:
            return {
                "success": False,
                "status": "ERROR",
                "booking_status": "UNKNOWN",
                "error": "Booking could not be verified after write. Please reconcile status.",
            }

        return {
            "success": True,
            "status": "AVAILABLE",
            "booking_status": "CONFIRMED",
            "is_demo": True,
            "booking": persisted,
            "booking_id_spoken": format_booking_id_spoken(booking_id),
            "note": "Read back booking ID using EXACT booking_id_spoken characters.",
        }


def verify_booking_record(record_id: str) -> dict:
    """Verify persistent booking record status by reference ID."""
    rid = (record_id or "").strip().upper()
    if not rid:
        return {"status": "ERROR", "found": False, "error": "Booking reference ID is required."}
    with _BOOKING_LOCK:
        records = _load_records()
        for b in records["bookings"]:
            if b.get("id", "").upper() == rid:
                return {
                    "status": "AVAILABLE",
                    "found": True,
                    "booking_status": b.get("status"),
                    "is_demo": b.get("is_demo", True),
                    "booking": b,
                }
        for r in records["human_requests"]:
            if r.get("id", "").upper() == rid:
                return {"status": "AVAILABLE", "found": True, "type": "human_request", "record": r}
    return {"status": "NOT_FOUND", "found": False, "error": f"No booking or request found with ID {rid}."}


def reschedule_booking_atomic(
    record_id: str,
    new_date: str,
    new_time: str,
    confirmed: bool = False,
    current_dt: datetime | None = None,
) -> dict:
    """Atomically reschedule an existing demo booking after explicit caller confirmation."""
    if confirmed is not True:
        return {
            "success": False,
            "status": "UNVERIFIED",
            "booking_status": "AWAITING_CONFIRMATION",
            "error": "Explicit caller confirmation is required before rescheduling.",
        }
    env_cfg = get_environment_config()
    if env_cfg.is_production and not env_cfg.booking_api_configured:
        return {
            "success": False,
            "status": "TEMPORARILY_UNAVAILABLE",
            "booking_status": "BLOCKED",
            "booking_mode": env_cfg.booking_mode,
            "error": (
                "Authorized hospital booking backend is not connected in production mode. "
                "Local simulation is disabled; no appointment was rescheduled."
            ),
        }
    rid = (record_id or "").strip().upper()
    v = validate_date_time(new_date, new_time, current_dt=current_dt)
    if not v["valid"]:
        return {
            "success": False,
            "status": "UNAVAILABLE",
            "booking_status": "FAILED",
            "reason_code": v["reason_code"],
            "error": v["message"],
            "suggested_date": v.get("suggested_date"),
        }

    with _BOOKING_LOCK:
        records = _load_records()
        target = next((b for b in records["bookings"] if b.get("id", "").upper() == rid), None)
        if not target:
            return {"success": False, "status": "NOT_FOUND", "booking_status": "FAILED", "error": f"No booking found with ID {rid}."}
        if target.get("status") == "CANCELLED":
            return {"success": False, "status": "UNAVAILABLE", "booking_status": "CANCELLED", "error": f"Booking {rid} is already cancelled."}

        new_slot_id = make_slot_id(
            target.get("branch", "Secunderabad"),
            target.get("doctor_id", "UNKNOWN"),
            v["validated_date"],
            v["validated_time"],
        )
        occupied = any(
            b.get("id") != target.get("id")
            and b.get("slot_id") == new_slot_id
            and b.get("status") in {"CONFIRMED", "Booked (Demo)", "PENDING"}
            for b in records["bookings"]
        )
        if occupied:
            return {
                "success": False,
                "status": "UNAVAILABLE",
                "booking_status": "FAILED",
                "error": "Aa new slot already booked undhandi. Vere time choose cheyandi.",
            }

        target["date"] = v["validated_date"]
        target["time"] = v["validated_time"]
        target["slot_id"] = new_slot_id
        target["rescheduled_at"] = now_ist().isoformat(timespec="seconds")
        _save_records_atomic(records)
        return {
            "success": True,
            "status": "AVAILABLE",
            "booking_status": "CONFIRMED",
            "is_demo": target.get("is_demo", True),
            "booking": target,
            "note": "Demo local booking rescheduled. Live hospital schedule is not connected.",
        }


def cancel_booking_atomic(record_id: str, confirmed: bool = False) -> dict:
    """Cancel a booking only after explicit caller confirmation."""
    if confirmed is not True:
        return {
            "success": False,
            "booking_status": "AWAITING_CONFIRMATION",
            "error": "Explicit caller confirmation is required before cancelling.",
        }
    env_cfg = get_environment_config()
    if env_cfg.is_production and not env_cfg.booking_api_configured:
        return {
            "success": False,
            "status": "TEMPORARILY_UNAVAILABLE",
            "booking_status": "BLOCKED",
            "booking_mode": env_cfg.booking_mode,
            "error": (
                "Authorized hospital booking backend is not connected in production mode. "
                "Local simulation is disabled; no appointment was cancelled."
            ),
        }
    rid = (record_id or "").strip().upper()
    if not rid:
        return {"success": False, "booking_status": "FAILED", "error": "Booking ID is required."}

    with _BOOKING_LOCK:
        records = _load_records()
        for b in records["bookings"]:
            if b.get("id", "").upper() == rid:
                if b.get("status") == "CANCELLED":
                    return {"success": False, "booking_status": "CANCELLED", "error": f"Booking {rid} is already cancelled."}
                b["status"] = "CANCELLED"
                b["cancelled_at"] = now_ist().isoformat(timespec="seconds")
                _save_records_atomic(records)
                return {"success": True, "booking_status": "CANCELLED", "booking": b}
    return {"success": False, "booking_status": "FAILED", "error": f"No booking found with ID {rid}."}
