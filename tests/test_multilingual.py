"""Multilingual verification suite: Telugu/Tenglish, Hindi/Hinglish, Tamil/Tanglish, English."""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
load_dotenv(ROOT / ".env")

from google.genai import types

from server.booking_engine import parse_date_string, parse_time_string
from server.call_state import (
    CallState,
    detect_language,
    is_short_acknowledgement,
    is_termination_intent,
    is_wait_request,
)
from server.gemini_session import DEFAULT_MODEL, build_live_config, create_genai_client
from server.tools import execute_tool

IST = timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")
REF = datetime(2026, 12, 24, 10, 0, tzinfo=IST)

PASS = 0
FAIL = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f"FAIL [{label}]: {detail}")


def test_local_multilingual() -> None:
    print("=== 1. Language Auto-Detection & Sticky Switching ===")
    st = CallState()
    check("default_te", st.active_language == "te")

    st.observe_user_utterance("Namaste, mujhe Cardiology doctor ka appointment chahiye.")
    check("switch_to_hi_roman", st.active_language == "hi", st.active_language)

    st.observe_user_utterance("Anirudh")
    check("sticky_hi_on_name", st.active_language == "hi", st.active_language)

    st.observe_user_utterance("Vanakkam, enakku naalai kaalai appointment venum.")
    check("switch_to_ta_roman", st.active_language == "ta", st.active_language)

    st.observe_user_utterance("I want to check available slots for tomorrow.")
    check("switch_to_en", st.active_language == "en", st.active_language)

    st.observe_user_utterance("Naaku repu morning slot kaavaali andi.")
    check("switch_back_to_te", st.active_language == "te", st.active_language)

    # Native scripts
    check("detect_hi_script", detect_language("नमस्ते, मुझे डॉक्टर से मिलना है", "te") == "hi")
    check("detect_ta_script", detect_language("வணக்கம், எனக்கு அப்பாயிண்ட்மெண்ட் வேணும்", "te") == "ta")
    check("detect_te_script", detect_language("హలో, నాకు అపాయింట్‌మెంట్ కావాలి", "hi") == "te")

    print("=== 2. Multilingual Termination, Wait & Acknowledgements ===")
    for p in ["call cut karo", "phone rakh do", "कॉल कट करो", "call cut pannunga", "podhum", "போதும்", "end the call", "call cut cheyandi"]:
        check(f"term_pos_{p}", is_termination_intent(p), p)
    for p in ["call cut mat karo", "cut pannadheenga", "call cut cheyaku", "don't hang up"]:
        check(f"term_neg_{p}", not is_termination_intent(p), p)

    for p in ["ek minute", "rukiye", "oru nimisham", "irunga", "okka nimisham", "one minute"]:
        check(f"wait_{p}", is_wait_request(p), p)

    for p in ["haan ji", "theek hai", "seri", "aama", "haa", "okay"]:
        check(f"ack_{p}", is_short_acknowledgement(p), p)

    print("=== 3. Multilingual Relative Dates & Times ===")
    d_aaj, _, _ = parse_date_string("aaj", REF)
    d_kal, _, _ = parse_date_string("kal", REF)
    d_parson, _, _ = parse_date_string("parson", REF)
    d_innaiku, _, _ = parse_date_string("innaiku", REF)
    d_naalai, _, _ = parse_date_string("naalai", REF)
    check("date_aaj", d_aaj == REF.date(), str(d_aaj))
    check("date_kal", d_kal == REF.date() + timedelta(days=1), str(d_kal))
    check("date_parson", d_parson == REF.date() + timedelta(days=2), str(d_parson))
    check("date_innaiku", d_innaiku == REF.date(), str(d_innaiku))
    check("date_naalai", d_naalai == REF.date() + timedelta(days=1), str(d_naalai))

    t_subah, _ = parse_time_string("subah 10")
    t_shaam, _ = parse_time_string("shaam 5")
    t_kaalai, _ = parse_time_string("kaalai 9:30")
    t_maalai, _ = parse_time_string("maalai 4")
    check("time_subah_10", t_subah and t_subah.hour == 10, str(t_subah))
    check("time_shaam_5", t_shaam and t_shaam.hour == 17, str(t_shaam))
    check("time_kaalai_930", t_kaalai and t_kaalai.hour == 9 and t_kaalai.minute == 30, str(t_kaalai))
    check("time_maalai_4", t_maalai and t_maalai.hour == 16, str(t_maalai))


async def test_live_multilingual_switching() -> None:
    print("=== 4. Live Gemini 4-Language Switching Check ===")
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        print("SKIP [live]: GEMINI_API_KEY missing")
        return

    client = create_genai_client(api_key)
    cfg = build_live_config(call_direction="inbound")

    async with client.aio.live.connect(model=DEFAULT_MODEL, config=cfg) as session:
        async def ask(msg: str) -> str:
            chunks: list[str] = []
            await session.send_realtime_input(text=msg)
            for _ in range(3):
                done = False
                async for resp in session.receive():
                    if resp.tool_call and resp.tool_call.function_calls:
                        fresps = []
                        for fc in resp.tool_call.function_calls:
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
            return " ".join(chunks)

        r_hi = await ask("Namaste, mujhe Cardiology doctor chahiye.")
        print(f"HI reply: {r_hi}")
        check("live_hi_nonempty", len(r_hi) > 5, r_hi)

        r_ta = await ask("Vanakkam, enakku Tamil la sollunga — Dr. Anoop Agrawal fee evlo?")
        print(f"TA reply: {r_ta}")
        check("live_ta_nonempty", len(r_ta) > 5, r_ta)

        r_en = await ask("Could you please continue in English and tell me the hospital address?")
        print(f"EN reply: {r_en}")
        check("live_en_nonempty", len(r_en) > 5 and "secunderabad" in r_en.lower(), r_en)


def main() -> int:
    test_local_multilingual()
    asyncio.run(test_live_multilingual_switching())
    print(f"\nMULTILINGUAL SUMMARY: PASS={PASS} | FAIL={FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
