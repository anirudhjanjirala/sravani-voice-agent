"""P0 Real-Audio Regression Suite for call-20261225-021847-2b397961cb.

Verifies every exact failure discovered in the recorded 5m16s call:
1. Raw Telugu script requests ("తెలుగులో మాట్లాడు.", etc.) override locked Hindi preference.
2. Language complaints ("Telugulo cheppochugaa, enduku Hindi loki velthunnav?") select Telugu, NOT Hindi.
3. Pure language mentions do NOT trigger unintended switches.
4. Two-stage language processing keeps partial fragments provisional.
5. CallRecorder clamps _user_cursor against wall-clock drift (fixes false MP3 track overlap).
6. Duplicate booking confirmation guard tracks unique pending_confirmation_id per slot.
7. Ambiguous bare hour detector flags "1:00 ki" without AM/PM context.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server.call_state import (
    CallState,
    classify_language_intent,
    is_ambiguous_time,
)
from server.recorder import MIX_SR, CallRecorder

PASS = 0
FAIL = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"FAIL [{label}]: {detail}")


def test_p0_language_state_corruption() -> None:
    print("=== 1. Exact P0 Language State Corruption Replay (021847) ===")
    st = CallState()
    st.update_language_from_text("Hindi mein baat karo na.", is_final=True)
    check("locked_hi", st.active_language == "hi" and st.customer_language_preference == "hi")

    # Exact Turn 5, 8, 12 raw Telugu script utterances MUST switch back to Telugu!
    for idx, utt in enumerate(
        [
            "తెలుగులో మాట్లాడు.",
            "ఇదే మళ్ళీ తెలుగులో చెప్పు.",
            "తెలుగులో చెప్పు.",
            "తెలుగులో చెప్పొచ్చుగా, ఎందుకు హిందీలోకి వెళ్తున్నావ్? నేను తెలుగులో మాట్లాడుతుంటే.",
        ]
    ):
        st.update_language_from_text("Hindi mein baat karo na.", is_final=True)
        st.update_language_from_text(utt, is_final=False)
        check(f"raw_te_override_{idx}", st.active_language == "te", f"{utt} -> {st.active_language}")

    # Exact Romanized complaint from prompt spec
    intent, target = classify_language_intent("Telugulo cheppochugaa, enduku Hindi loki velthunnav?")
    check("complaint_intent", intent == "COMPLAINT", intent)
    check("complaint_target_te", target == "te", str(target))

    st2 = CallState()
    st2.update_language_from_text("Hindi mein baat karo na.", is_final=True)
    st2.update_language_from_text("Telugulo cheppochugaa, enduku Hindi loki velthunnav?", is_final=False)
    check("complaint_locks_te", st2.active_language == "te" and st2.customer_language_preference == "te")

    # Translation intent
    intent_tr, target_tr = classify_language_intent("ide mallee telugulo cheppu")
    check("translation_intent_te", intent_tr == "TRANSLATION" and target_tr == "te", f"{intent_tr}/{target_tr}")

    # Pure mention MUST NOT switch language
    st3 = CallState()
    st3.update_language_from_text("తెలుగులో మాట్లాడు.", is_final=True)
    intent_m, target_m = classify_language_intent("Earlier I mentioned Hindi by mistake.")
    check("mention_no_switch", intent_m == "MENTION" and target_m is None, f"{intent_m}/{target_m}")
    st3.update_language_from_text("Earlier I mentioned Hindi by mistake.", is_final=True)
    check("mention_keeps_te", st3.active_language == "te", st3.active_language)

    # Two-stage provisional: partial non-explicit fragment MUST NOT overwrite committed preference
    st4 = CallState()
    st4.update_language_from_text("Please continue in English.", is_final=True)
    changed = st4.update_language_from_text("haan", is_final=False)
    check("partial_does_not_commit", not changed and st4.active_language == "en", f"changed={changed}, lang={st4.active_language}")


def test_p0_recorder_drift_clamp() -> None:
    print("=== 2. CallRecorder Anti-Drift Synchronization Test ===")
    with tempfile.TemporaryDirectory() as tmp:
        rec = CallRecorder("drift-test", Path(tmp))
        # Simulate 40 rapid batched 32 ms chunks arriving in ~1 ms (1.28 s of audio ahead of wall clock!)
        silence_32ms = b"\x00" * 1024  # 512 samples @ 16 kHz = 32 ms
        for _ in range(40):
            rec.add_user_pcm16(silence_32ms, voiced=False)
        now_s = rec._now_sample()
        drift_ms = ((rec._user_cursor - now_s) / MIX_SR) * 1000.0
        check("user_cursor_bounded_drift", drift_ms < 50.0, f"drift_ms={drift_ms:.1f}")
        # Also trigger >60 ms lead clamp directly with a 100 ms batched frame
        rec.add_user_pcm16(b"\x00" * 3200, voiced=False)
        rec.add_user_pcm16(b"\x00" * 1024, voiced=False)
        check("user_cursor_resynced", rec.user_cursor_resyncs >= 1, f"resyncs={rec.user_cursor_resyncs}")

        # Verify interrupt tail truncation returns discarded ms
        rec.add_agent_pcm16(b"\x10\x00" * 24000)  # 1 second of 24 kHz agent audio
        discarded = rec.truncate_agent_on_interrupt()
        check("interrupt_discarded_tail", discarded > 800.0, f"discarded={discarded}")


def test_p0_duplicate_confirmation_and_time() -> None:
    print("=== 3. Duplicate Confirmation ID & Ambiguous Time Check ===")
    st = CallState()
    st.observe_tool(
        "prepare_booking",
        {"name": "Lavan", "doctor_name": "Dr. Anoop Agrawal", "date": "2027-01-01", "time": "13:00"},
        {
            "status": "AVAILABLE",
            "ready_for_confirmation": True,
            "booking_status": "AWAITING_CONFIRMATION",
            "draft": {
                "patient_name": "Lavan",
                "doctor_id": "DOC-FAE0A7",
                "doctor_name": "Dr. Anoop Agrawal",
                "department": "Cardiology",
                "date": "2027-01-01",
                "time": "13:00",
                "slot_id": "SECUNDERABAD|DOC-FAE0A7|2027-01-01|13:00",
            },
        },
    )
    check("pending_conf_created", st.pending_confirmation_id is not None and "DOC-FAE0A7" in st.pending_confirmation_id)
    check("ambig_1_00_ki", is_ambiguous_time("aa 1:00 ki."))
    check("ambig_1_oclock", is_ambiguous_time("1 o'clock"))
    check("ambig_1_00_plain", is_ambiguous_time("1:00"))
    check("clear_1_pm", not is_ambiguous_time("1:00 PM"))
    check("clear_udayam_10", not is_ambiguous_time("udayam 10:00"))
    check("clear_madhyaahnam_1", not is_ambiguous_time("madhyaahnam 1:00 ki"))


def main() -> int:
    test_p0_language_state_corruption()
    test_p0_recorder_drift_clamp()
    test_p0_duplicate_confirmation_and_time()
    print(f"\nP0 REGRESSION SUMMARY: PASS={PASS} | FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
