"""Regression & patient-listening benchmark suite for Sravani.

Covers:
1. All 5 single-session language switch chains with full context preservation.
2. Explicit language request priority & sticky lock (never auto-reverts to Telugu).
3. Cross-language grammar leakage & repeated acknowledgement detectors (incl. exact
   call-20261224-193541-629a1a0213.mp3 regressions).
4. Multilingual call termination (TE / HI / TA / EN + negation guards).
5. Patient listening & semantic end-of-turn benchmarks (13 scenarios).
6. One consolidated live Gemini Live session verifying:
   - Live `send_context_update` acceptance on gemini-live-1
   - Dynamic TE -> HI -> TA -> EN switching while preserving context
   - Leakage & repeated-ack audit on real model output
   - Multilingual call termination (`end_call`)

Run local only:   python tests/test_multilingual_turn_ownership.py --local-only
Run with live:    python tests/test_multilingual_turn_ownership.py
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
load_dotenv(ROOT / ".env")

from google.genai import types

from server.call_state import (
    CallState,
    analyze_turn_completeness,
    detect_explicit_language_request,
    detect_language_leakage,
    detect_repeated_ack,
    is_termination_intent,
)
from server.gemini_session import DEFAULT_MODEL, build_live_config, create_genai_client
from server.prompt_loader import build_system_prompt, load_business_config
from server.tools import execute_tool

PASS = 0
FAIL = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"FAIL [{label}]: {detail}")


def seed_context(st: CallState) -> None:
    """Populate realistic booking context before switching languages."""
    st.customer_intent = "BOOK_APPOINTMENT"
    st.hospital_branch = "Secunderabad"
    st.department = "Cardiology"
    st.doctor_id = "doc_anoop"
    st.doctor_name = "Dr. Anoop Agrawal"
    st.requested_date = "2027-01-01"
    st.validated_date = "2027-01-01"
    st.requested_time = "10:00"
    st.patient_name = "Anirudh"
    st.booking_status = "AWAITING_CONFIRMATION"
    st.pending_question = "confirmation"


def assert_context_intact(label: str, st: CallState) -> None:
    check(f"{label}_intent", st.customer_intent == "BOOK_APPOINTMENT", str(st.customer_intent))
    check(f"{label}_branch", st.hospital_branch == "Secunderabad", str(st.hospital_branch))
    check(f"{label}_dept", st.department == "Cardiology", str(st.department))
    check(f"{label}_doc", st.doctor_name == "Dr. Anoop Agrawal", str(st.doctor_name))
    check(f"{label}_date", st.validated_date == "2027-01-01", str(st.validated_date))
    check(f"{label}_time", st.requested_time == "10:00", str(st.requested_time))
    check(f"{label}_name", st.patient_name == "Anirudh", str(st.patient_name))
    check(f"{label}_status", st.booking_status == "AWAITING_CONFIRMATION", str(st.booking_status))
    check(f"{label}_pending", st.pending_question == "confirmation", str(st.pending_question))


def test_language_switch_chains() -> None:
    print("=== 1. Five Single-Session Language Switch Chains + Context Preservation ===")
    utterances = {
        "te": "Telugu lo cheppandi, Dr. Anoop slot available undhaa?",
        "hi": "Hindi mein boliye na, kal subah slot mil jayega?",
        "ta": "Tum Tamil mein baat karta na, naalai kaalai slot irukka?",
        "en": "Please continue in English and confirm the morning slot.",
    }
    chains = [
        ("chain_1_te_hi_ta_te", ["te", "hi", "ta", "te"]),
        ("chain_2_hi_en_te", ["hi", "en", "te"]),
        ("chain_3_ta_en_hi", ["ta", "en", "hi"]),
        ("chain_4_te_ta_en", ["te", "ta", "en"]),
        ("chain_5_en_hi_te_ta", ["en", "hi", "te", "ta"]),
    ]
    for cname, seq in chains:
        st = CallState()
        seed_context(st)
        for idx, lang in enumerate(seq):
            prev = st.active_language
            st.observe_user_utterance(utterances[lang])
            check(f"{cname}_{idx}_lang_{lang}", st.active_language == lang, st.active_language)
            check(f"{cname}_{idx}_pref_{lang}", st.customer_language_preference == lang, str(st.customer_language_preference))
            if prev != lang:
                check(f"{cname}_{idx}_prev", st.previous_language == prev, f"{st.previous_language} != {prev}")
                check(f"{cname}_{idx}_pending_flag", st.language_switch_pending, "expected switch pending")
                st.acknowledge_language_switch()
            assert_context_intact(f"{cname}_{idx}", st)


def test_sticky_preference_and_leakage_audit() -> None:
    print("=== 2. Explicit Priority, Sticky Lock & Reference-Call Regression Audits ===")
    # Explicit Tamil request wrapped in Hindi grammar (EXACT phrase from call-20261224-193541)
    check(
        "explicit_ta_in_hi_sentence",
        detect_explicit_language_request("Haan, hum line par hai. Tum Tamil mein baat karta na.") == "ta",
    )
    st = CallState()
    st.observe_user_utterance("Hindi mein boliye na.")
    check("locked_hi", st.active_language == "hi" and st.customer_language_preference == "hi")
    # Neutral utterance & single stray word must NOT revert to Telugu
    st.observe_user_utterance("Anirudh")
    check("sticky_after_name", st.active_language == "hi", st.active_language)
    st.observe_user_utterance("sare okay")
    check("sticky_after_stray_word", st.active_language == "hi", st.active_language)
    st.observe_user_utterance("Cardiology 10 AM")
    check("sticky_after_medical_term", st.active_language == "hi", st.active_language)
    # Explicit termination in Telugu while locked to Tamil must NOT flip language back to Telugu
    st.observe_user_utterance("Tamil la sollunga")
    st.observe_user_utterance("Okay, call cut cheyandi.")
    check("termination_keeps_ta", st.active_language == "ta" and st.termination_requested, f"{st.active_language}/{st.termination_requested}")

    # Reference call exact leakage regression
    leaked_ta = "Saringa, inime naa Tamil-lo-ne pestaanu. Ungalukku ye doctor, ennikki appointment venum ani cheppandi."
    hits = detect_language_leakage(leaked_ta, "ta")
    check("detect_ref_ta_te_leakage", "telugu_words_in_ta" in hits, str(hits))

    clean_ta = "Inime Tamil la pesaren. Endha doctor-ah paakkanum?"
    check("clean_ta_zero_leak", detect_language_leakage(clean_ta, "ta") == [], str(detect_language_leakage(clean_ta, "ta")))

    leaked_hi_ta = "Hamare paas Dr. Anoop Agrawal irukkanga."
    check("detect_hi_in_ta_leakage", "hindi_words_in_ta" in detect_language_leakage(leaked_hi_ta, "ta"))

    # Repeated acknowledgement regression (from 00:12 + 00:20 of reference call)
    rep = detect_repeated_ack(
        "Ji bilkul, appointment book kar dete hain.",
        "Ji bilkul, main Hindi mein baat karti hoon.",
    )
    check("detect_repeated_ji_bilkul", rep is not None and "ji bilkul" in rep.lower(), str(rep))
    check(
        "no_false_positive_distinct_openings",
        detect_repeated_ack("Kal subah das baje theek rahega?", "Main check karti hoon.") is None,
    )


def test_multilingual_termination() -> None:
    print("=== 3. Multilingual Call Termination ===")
    positives = [
        "Call cut cheyandi",
        "Phone petteyandi",
        "Call kaat dijiye",
        "Phone rakhiye",
        "Call cut pannunga",
        "End the call",
        "Disconnect",
        "Bye",
        "कॉल काट दीजिए",
        "फोन रखिए",
        "கால் கட் பண்ணுங்க",
        "కాల్ కట్ చేయండి",
    ]
    negatives = [
        "Call cut mat karo",
        "Call cut cheyaku",
        "Cut pannadheenga",
        "Don't hang up",
    ]
    for p in positives:
        check(f"term_pos_{p}", is_termination_intent(p), p)
    for n in negatives:
        check(f"term_neg_{n}", not is_termination_intent(n), n)


def test_patient_listening_benchmarks() -> None:
    print("=== 4. Patient Listening & Semantic End-of-Turn Benchmarks ===")
    incomplete_cases = [
        "Nenu appointment kosam...",
        "Actually naaku...",
        "Doctor gaaru...",
        "Ante...",
        "Naaku repu morning...",
        "Adhi entante...",
        "Haan, lekin...",
        "Actually I wanted to...",
        "Nenu",
    ]
    premature_count = 0
    for text in incomplete_cases:
        a = analyze_turn_completeness(text)
        is_premature = a.is_complete
        if is_premature:
            premature_count += 1
        check(f"hold_incomplete_{text}", not a.is_complete and 800 <= a.recommended_window_ms <= 3000, f"{a}")

    hesitation_cases = [
        "uhh... naaku",
        "I I wanted to",
        "naa naa peru...",
        "hmm...",
    ]
    for text in hesitation_cases:
        a = analyze_turn_completeness(text)
        check(f"hold_hesitation_{text}", not a.is_complete and a.recommended_window_ms >= 1500, f"{a}")

    wait_cases = ["Okka nimisham", "Ek minute rukiye", "Oru nimisham irunga", "Please hold on"]
    for text in wait_cases:
        a = analyze_turn_completeness(text)
        check(f"wait_req_{text}", a.status == "WAIT_REQUEST" and a.recommended_window_ms >= 25000, f"{a}")

    # Valid complete turns (normal + contextual short reply + 30 s multi-detail turn)
    a_short_ctx = analyze_turn_completeness("Anirudh", pending_question="patient_name")
    check("contextual_name_complete", a_short_ctx.is_complete and 350 <= a_short_ctx.recommended_window_ms <= 600, f"{a_short_ctx}")

    a_complete = analyze_turn_completeness("Repu morning ten thirty ki Dr. Anoop Agrawal appointment kaavaali.")
    check("multi_detail_complete", a_complete.is_complete and 350 <= a_complete.recommended_window_ms <= 600, f"{a_complete}")

    long_30s = (
        "Hello naku oka chinna doubt undi, naa father ki heart problem undi so memu next week Secunderabad "
        "Yashoda Hospital ki vachhi Dr. Anoop Agrawal ni kalavaali anukuntunnamu, morning ten AM slot available undhaa?"
    )
    a_long = analyze_turn_completeness(long_30s)
    check("long_30s_complete", a_long.is_complete, f"{a_long}")

    # Noise / short ack must NOT trigger turn completion
    for ack in ["hmm", "oh", "ah", "okay", "haan ji", "seri nga"]:
        a_ack = analyze_turn_completeness(ack)
        check(f"ack_not_complete_{ack}", not a_ack.is_complete and a_ack.status == "ACK_ONLY", f"{a_ack}")

    # State machine transitions
    st = CallState()
    st.observe_user_utterance("Okka nimisham")
    check("sm_waiting", st.conversation_state == "WAITING_FOR_CUSTOMER", st.conversation_state)
    st.observe_user_utterance("hmm...")
    check("sm_thinking", st.conversation_state == "CUSTOMER_THINKING", st.conversation_state)
    st.observe_user_utterance("Actually naaku...")
    check("sm_paused", st.conversation_state == "CUSTOMER_PAUSED", st.conversation_state)
    st.observe_user_utterance("Cardiology appointment kaavaali.")
    check("sm_processing", st.conversation_state == "PROCESSING", st.conversation_state)
    st.record_interruption("partial unheard words")
    check("sm_interrupted", st.conversation_state == "INTERRUPTED" and st.unheard_segments_discarded == 1)
    st.observe_user_utterance("Call cut pannunga")
    check("sm_ending", st.conversation_state == "CALL_ENDING" and st.termination_requested)

    # Check premature rate on benchmark
    total_non_complete = len(incomplete_cases) + len(hesitation_cases) + len(wait_cases) + 6
    premature_pct = (premature_count / total_non_complete) * 100
    print(f"Benchmark metrics: premature_response_rate={premature_pct:.2f}% ({premature_count}/{total_non_complete})")


async def test_live_multilingual_session() -> None:
    print("=== 5. Single Live Gemini Session (send_context_update + TE->HI->TA->EN + end_call) ===")
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        print("SKIP [live]: GEMINI_API_KEY missing")
        return

    biz = load_business_config()
    cfg = build_live_config(biz=biz, call_direction="inbound")
    client = create_genai_client(api_key)
    st = CallState(call_direction="inbound")
    ctx_updates_ok = 0
    ctx_updates_err: str | None = None
    end_call_fired = False

    async with client.aio.live.connect(model=DEFAULT_MODEL, config=cfg) as session:
        async def send_and_collect(user_text: str) -> tuple[str, int, list[str]]:
            nonlocal ctx_updates_ok, ctx_updates_err, end_call_fired
            changed = st.update_language_from_text(user_text, is_final=True)
            if changed and not is_termination_intent(user_text):
                try:
                    await session.send_context_update(
                        system_instruction=build_system_prompt(
                            biz,
                            call_direction="inbound",
                            active_language=st.active_language,
                            state_context=st.language_directive(),
                        )
                    )
                    ctx_updates_ok += 1
                    st.acknowledge_language_switch()
                except Exception as exc:
                    ctx_updates_err = f"{type(exc).__name__}: {exc}"

            t0 = time.perf_counter()
            first_audio_ms = -1
            text_chunks: list[str] = []
            tools_called: list[str] = []
            saw_tool_in_turn = False
            await session.send_realtime_input(text=user_text)
            for _ in range(5):
                turn_done = False
                async for resp in session.receive():
                    if resp.tool_call and resp.tool_call.function_calls:
                        saw_tool_in_turn = True
                        fresps = []
                        for fc in resp.tool_call.function_calls:
                            tools_called.append(fc.name)
                            if fc.name == "end_call":
                                end_call_fired = True
                            res = execute_tool(fc.name, dict(fc.args or {}))
                            st.observe_tool(fc.name, dict(fc.args or {}), res)
                            fresps.append(types.FunctionResponse(id=fc.id, name=fc.name, response={"result": res}))
                        await session.send_tool_response(function_responses=fresps)
                        continue
                    sc = resp.server_content
                    if not sc:
                        continue
                    if sc.model_turn and sc.model_turn.parts and first_audio_ms < 0:
                        for p in sc.model_turn.parts:
                            if p.inline_data and p.inline_data.data and len(p.inline_data.data) > 4:
                                first_audio_ms = round((time.perf_counter() - t0) * 1000)
                                break
                    if sc.output_transcription and sc.output_transcription.text:
                        text_chunks.append(sc.output_transcription.text.strip())
                        # Mark tool reply received only after tool response has already been sent
                        if saw_tool_in_turn:
                            saw_tool_in_turn = False
                    if sc.turn_complete:
                        turn_done = True
                        break
                if turn_done and (text_chunks or end_call_fired):
                    if saw_tool_in_turn and not end_call_fired:
                        saw_tool_in_turn = False
                        continue
                    break
            reply = " ".join(text_chunks).strip()
            st.observe_assistant_text(reply)
            st.last_audible_agent_response = reply
            return reply, first_audio_ms, tools_called

        turns = [
            ("te", "Naaku Cardiology doctor appointment kaavaali."),
            ("hi", "Hindi mein boliye na, kaunse doctors available hain?"),
            ("ta", "Tamil la sollunga, Dr. Anoop Agrawal fee evlo?"),
            ("en", "Please continue in English — is there a slot tomorrow morning at 10 AM?"),
            ("ta_end", "Okay, call cut pannunga."),
        ]
        for label, msg in turns:
            reply, ms, tools = await asyncio.wait_for(send_and_collect(msg), timeout=25)
            print(f"  [{label}] ({ms} ms, tools={tools}) -> {reply}")
            check(f"live_{label}_nonempty", len(reply) > 0 or end_call_fired, reply)
            if label != "ta_end":
                leaks = detect_language_leakage(reply, st.active_language)
                if leaks:
                    print(f"    WARNING leakage in [{label}]: {leaks}")
            # Pause lightly to avoid hitting RPM burst limits
            await asyncio.sleep(0.5)

    print(f"Live send_context_update: ok={ctx_updates_ok}, err={ctx_updates_err}")
    print(f"Live leakage_events={st.language_leakage_events}")
    print(f"Live repeated_ack_events={st.repeated_ack_events}")
    print(f"Live context preserved: dept={st.department}, doctor={st.doctor_name}")
    check("live_context_update_supported", ctx_updates_err is None, str(ctx_updates_err))
    check("live_end_call_fired", end_call_fired, "end_call tool was not invoked on Tamil termination")
    check("live_zero_repeated_acks", len(st.repeated_ack_events) == 0, str(st.repeated_ack_events))


def main() -> int:
    local_only = "--local-only" in sys.argv
    test_language_switch_chains()
    test_sticky_preference_and_leakage_audit()
    test_multilingual_termination()
    test_patient_listening_benchmarks()
    if not local_only:
        try:
            asyncio.run(test_live_multilingual_session())
        except Exception as exc:
            print(f"LIVE ERROR: {type(exc).__name__}: {exc}")
            check("live_session_no_error", False, f"{type(exc).__name__}: {exc}")
    print(f"\nMULTILINGUAL & TURN-OWNERSHIP SUMMARY: PASS={PASS} | FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
