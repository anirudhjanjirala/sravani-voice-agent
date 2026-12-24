"""Loads business.yaml and renders prompts/system_prompt.txt with runtime IST date."""

from __future__ import annotations

from pathlib import Path

import yaml

from server.booking_engine import now_ist
from server.call_state import LANGUAGE_NAMES, LanguageCode
from server.environment import get_environment_config
from server.tools import format_phone_grouped

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "business.yaml"
PROMPT_PATH = ROOT / "prompts" / "system_prompt.txt"


def load_business_config(path: Path | None = None) -> dict:
    file_path = path or CONFIG_PATH
    return yaml.safe_load(file_path.read_text(encoding="utf-8")) or {}


def _format_business_info(biz: dict) -> str:
    lines: list[str] = []
    contacts = biz.get("contacts", {})
    if contacts:
        lines.append("Verified Contacts (DO NOT alter a single digit; read ONLY when asked or needed):")
        for k, v in contacts.items():
            spoken = format_phone_grouped(str(v)) if str(v).isdigit() else ""
            if spoken:
                lines.append(f"- {k}: {v} (spoken: {spoken})")
            else:
                lines.append(f"- {k}: {v}")
    timings = biz.get("timings", {})
    if timings:
        lines.append("Timings:")
        for k, v in timings.items():
            lines.append(f"- {k}: {v}")
    policies = biz.get("policies", [])
    if policies:
        lines.append("Policies:")
        for p in policies:
            lines.append(f"- {p}")
    return "\n".join(lines)


def build_system_prompt(
    biz: dict | None = None,
    call_direction: str = "inbound",
    *,
    active_language: LanguageCode = "te",
    state_context: str = "",
) -> str:
    data = biz if biz is not None else load_business_config()
    template = PROMPT_PATH.read_text(encoding="utf-8")
    current = now_ist()
    direction = "outbound" if str(call_direction).lower() == "outbound" else "inbound"
    env_cfg = get_environment_config()
    if env_cfg.is_production and not env_cfg.booking_api_configured:
        env_line = (
            "PRODUCTION MODE — LIVE BOOKING BACKEND NOT CONNECTED: "
            "Do NOT claim or simulate live hospital bookings. Report honestly that live booking integration is temporarily unavailable."
        )
    elif env_cfg.is_production:
        env_line = "PRODUCTION MODE — live hospital booking backend connected."
    else:
        env_line = (
            f"ENVIRONMENT: {env_cfg.env.upper()} ({env_cfg.booking_mode}). "
            "Never misrepresent simulated bookings as real hospital reservations."
        )
    rendered = template.format(
        AGENT_NAME=data.get("agent_name", "Sravani"),
        COMPANY=data.get("company", "Yashoda Hospitals, Secunderabad"),
        LOCATION=data.get("location", "Alexander Road, Kummari Guda, Shivaji Nagar, Secunderabad, Telangana 500003"),
        PURPOSE=data.get("purpose", "Help callers politely in natural Tenglish."),
        CALL_DIRECTION=direction,
        CURRENT_DATE_IST=current.strftime("%Y-%m-%d (%A, %B %d, %Y)"),
        CURRENT_TIME_IST=current.strftime("%H:%M IST"),
        BUSINESS_INFO=env_line + "\n" + _format_business_info(data),
    )
    if state_context or active_language != "te":
        runtime_block = (
            "\n\n# RUNTIME LANGUAGE & CONTEXT OVERRIDE\n"
            f"- Current active language: {LANGUAGE_NAMES[active_language]} [{active_language}].\n"
            + (f"- {state_context}\n" if state_context else "")
        )
        rendered += runtime_block
    return rendered
