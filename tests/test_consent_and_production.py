"""Tests for consent-based language switching & development/testing/production separation."""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.booking_engine import check_slot_availability, commit_booking
from server.call_state import CallState, classify_language_intent
from server.environment import get_environment_config

IST = timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")
FUTURE_DATE = (datetime.now(IST).date() + timedelta(days=3)).isoformat()

PASS = 0
FAIL = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"FAIL [{label}]: {detail}")


def test_consent_language_machine() -> None:
    print("=== 1. Consent-Based Language Switching ===")
    st = CallState()
    check("initial_te", st.confirmed_language == "te" and st.current_language == "te")

    # Capability question MUST ask confirmation first (NOT switch yet!)
    intent, target = classify_language_intent("Can you speak Hindi?")
    check("cap_q_hi_classified", intent == "CAPABILITY_QUESTION" and target == "hi", f"{intent}/{target}")
    changed = st.update_language_from_text("Can you speak Hindi?", is_final=True)
    check("cap_q_does_not_switch", not changed and st.confirmed_language == "te", st.confirmed_language)
    check("cap_q_sets_pending", st.language_confirmation_pending and st.pending_language == "hi")

    # Affirmative consent commits Hindi
    changed = st.update_language_from_text("Haa.", is_final=True)
    check("consent_yes_commits_hi", changed and st.confirmed_language == "hi" and not st.language_confirmation_pending)

    # Telugu capability question -> declined keeps Hindi
    intent_te, target_te = classify_language_intent("Hindi lo matladava?")
    check("cap_q_romanized", intent_te == "CAPABILITY_QUESTION" and target_te == "hi", f"{intent_te}/{target_te}")
    st.update_language_from_text("Can you speak Tamil?", is_final=True)
    check("pending_ta", st.language_confirmation_pending and st.pending_language == "ta")
    st.update_language_from_text("Vaddu.", is_final=True)
    check("declined_keeps_hi", st.confirmed_language == "hi" and not st.language_confirmation_pending)

    # Explicit immediate switch counts as consent
    changed = st.update_language_from_text("Tamil lo matlaadu.", is_final=True)
    check("explicit_req_commits_ta", changed and st.confirmed_language == "ta")

    # Real call-20261225-024339 regressions: MUST NOT flip confirmed language!
    for neutral in [
        "Who is the best doctor?",
        "Agrawal",
        "10:10",
        "Morning",
        "avunu.",
        "25th/12/2025",
        "Yes.",
    ]:
        st.update_language_from_text(neutral, is_final=True)
        check(f"no_unwanted_flip_{neutral}", st.confirmed_language == "ta", f"{neutral} -> {st.confirmed_language}")

    # Direct Telugu script request still overrides cleanly
    st.update_language_from_text("తెలుగులో మాట్లాడు.", is_final=True)
    check("explicit_te_script_commits", st.confirmed_language == "te")
    check("pref_history_recorded", len(st.language_preference_history) >= 4, str(len(st.language_preference_history)))


def test_environment_separation() -> None:
    print("=== 2. Environment Separation (development / testing / production) ===")
    old_env = os.environ.get("APP_ENV")
    old_url = os.environ.get("HOSPITAL_BOOKING_API_URL")
    old_key = os.environ.get("HOSPITAL_BOOKING_API_KEY")
    try:
        os.environ["APP_ENV"] = "development"
        os.environ.pop("HOSPITAL_BOOKING_API_URL", None)
        os.environ.pop("HOSPITAL_BOOKING_API_KEY", None)
        cfg_dev = get_environment_config()
        check("env_dev", cfg_dev.env == "development" and cfg_dev.allow_local_simulation and cfg_dev.booking_mode == "DEVELOPMENT_SIMULATION")

        os.environ["APP_ENV"] = "testing"
        cfg_test = get_environment_config()
        check("env_test", cfg_test.env == "testing" and cfg_test.allow_local_simulation and cfg_test.booking_mode == "TESTING_SIMULATION")

        os.environ["APP_ENV"] = "production"
        cfg_prod = get_environment_config()
        check("env_prod_blocked", cfg_prod.is_production and not cfg_prod.allow_local_simulation and cfg_prod.booking_mode == "PRODUCTION_BACKEND_UNAVAILABLE")

        slot_res = check_slot_availability("DOC-TEST", "Dr. Test", FUTURE_DATE, "10:00")
        check("prod_slot_honestly_blocked", not slot_res["available"] and slot_res["availability_status"] == "PRODUCTION_BACKEND_UNAVAILABLE", str(slot_res))

        book_res = commit_booking("Anirudh", "DOC-TEST", "Dr. Test", "Cardiology", FUTURE_DATE, "10:00", confirmed=True)
        check("prod_booking_honestly_blocked", not book_res["success"] and book_res["booking_status"] == "BLOCKED", str(book_res))
        from server.booking_engine import cancel_booking_atomic, reschedule_booking_atomic
        resch_res = reschedule_booking_atomic("YSH-TEST", FUTURE_DATE, "11:00", confirmed=True)
        check("prod_reschedule_honestly_blocked", not resch_res["success"] and resch_res["booking_status"] == "BLOCKED", str(resch_res))
        canc_res = cancel_booking_atomic("YSH-TEST", confirmed=True)
        check("prod_cancel_honestly_blocked", not canc_res["success"] and canc_res["booking_status"] == "BLOCKED", str(canc_res))
    finally:
        if old_env is None:
            os.environ.pop("APP_ENV", None)
        else:
            os.environ["APP_ENV"] = old_env
        if old_url is None:
            os.environ.pop("HOSPITAL_BOOKING_API_URL", None)
        else:
            os.environ["HOSPITAL_BOOKING_API_URL"] = old_url
        if old_key is None:
            os.environ.pop("HOSPITAL_BOOKING_API_KEY", None)
        else:
            os.environ["HOSPITAL_BOOKING_API_KEY"] = old_key


def main() -> int:
    test_consent_language_machine()
    test_environment_separation()
    print(f"\nCONSENT & PRODUCTION SUMMARY: PASS={PASS} | FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
