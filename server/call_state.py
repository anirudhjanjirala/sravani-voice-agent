"""Explicit structured call state and intent helpers for Sravani (Yashoda Secunderabad).

Authoritative backend state so booking workflow, silence handling, and call
termination never rely solely on LLM conversational memory.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Literal

CallDirection = Literal["inbound", "outbound"]

# Clear termination intents across Telugu script, Roman Tenglish, and English
_TERMINATION_RE = re.compile(
    r"(?:"
    r"call\s*(?:cut|kat|end|disconnect|close)\s*(?:cheyandi|chey|cheyyandi|cheseyandi)?|"
    r"phone\s*(?:petteyandi|pettu|cut(?:\s*cheyandi|\s*chey)?|disconnect)|"
    r"disconnect\s*(?:cheyandi|chey|the call)?|"
    r"hang\s*up|"
    r"end\s*(?:the\s*)?call|"
    r"avasaram?\s*(?:ledhu|ledandi|ledu)\s*(?:,?\s*(?:call|phone))?|"
    r"inka\s*(?:vaddu|vaddhandi|chaalu|emi\s*vaddu)|"
    r"^\s*(?:bye|goodbye|bye\s*andi|untaanu|untanandi|ok\s*bye|okay\s*bye|sare\s*bye|thanks\s*bye)[.!?\s]*$|"
    r"కాల్\s*కట్\s*చేయండి|ఫోన్\s*పెట్టేయండి|అవసరం\s*లేదండి|ఇంకా\s*వద్దు|ఉంటాను|బై|"
    r"kaal\s*kat\s*cheyandi|kat\s*cheyandi|phonn\s*petteyandi"
    r")",
    re.IGNORECASE,
)

# Phrases indicating caller needs a moment (pause silence checks)
_WAIT_REQUEST_RE = re.compile(
    r"(?:one\s*minute|one\s*second|hold\s*on|please\s*wait|wait\s*(?:a\s*sec|cheyandi|chey)|"
    r"okka\s*(?:nimisham|second)|aagandi|ఒక్క\s*నిమిషం|ఆగండి)",
    re.IGNORECASE,
)

# Short backchannel/acknowledgements that should NOT count as aggressive barge-in
_SHORT_ACK_RE = re.compile(
    r"^\s*(?:hmm+|mm+|ha+|haa+|aa+|oh+|okay|ok|sare|achha|avuna|avunu|హా|ఆ|ఊ|ఓకే|సరే)[.!?, ]*$",
    re.IGNORECASE,
)

_EMOTION_CUES = {
    "urgent": re.compile(r"chest pain|breathing|bleed|stroke|unconscious|accident|emergency|gunde noppi|oopiri", re.I),
    "frustrated": re.compile(r"irritat|frustrat|annoy|already told|malli malli|enni saarlu|late|delay|worst", re.I),
    "confused": re.compile(r"confus|ardham kaale|artham kale|not clear|slowly|explain again|malli cheppu", re.I),
    "busy": re.compile(r"\bbusy\b|driving|meeting|quick|tarvaatha|ippudu kaadhu|later", re.I),
    "sad": re.compile(r"\bsad\b|worried|scared|bayam|kangaaru|baadha|stress|tension", re.I),
}

_NAME_RE = re.compile(r"(?:my name is|naa peru|peru)\s+([A-Za-z]{2,24})", re.I)


def is_termination_intent(text: str) -> bool:
    """Return True if the caller clearly wants to end the call."""
    if not text or not text.strip():
        return False
    return bool(_TERMINATION_RE.search(text.strip()))


def is_wait_request(text: str) -> bool:
    """Return True if caller asked for a moment to think/check."""
    return bool(text and _WAIT_REQUEST_RE.search(text))


def is_short_acknowledgement(text: str) -> bool:
    """Return True for tiny backchannel acks like 'hmm', 'haa', 'okay'."""
    return bool(text and _SHORT_ACK_RE.match(text.strip()))


@dataclass
class CallState:
    call_direction: CallDirection = "inbound"
    call_status: str = "CONNECTING"
    customer_intent: str | None = None
    patient_name: str | None = None
    hospital_branch: str = "Secunderabad"
    department: str | None = None
    doctor_id: str | None = None
    doctor_name: str | None = None
    requested_date: str | None = None
    requested_time: str | None = None
    validated_date: str | None = None
    slot_id: str | None = None
    availability_status: str = "UNKNOWN"
    booking_status: str = "DRAFT"
    booking_reference: str | None = None
    last_customer_utterance: str | None = None
    last_audible_agent_response: str | None = None
    pending_question: str | None = None
    silence_state: str = "IDLE"
    termination_requested: bool = False
    emotion_hint: str = "neutral"
    tool_facts_verified: list[str] = field(default_factory=list)
    interruption_count: int = 0
    unheard_segments_discarded: int = 0
    user_turn_count: int = 0

    def observe_user_utterance(self, text: str) -> None:
        clean = text.strip()
        if not clean:
            return
        self.user_turn_count += 1
        self.last_customer_utterance = clean

        if is_termination_intent(clean):
            self.termination_requested = True
            self.customer_intent = "END_CALL"
            self.silence_state = "TERMINATED"
            return

        if is_wait_request(clean):
            self.silence_state = "WAITING_CALLER"
        else:
            self.silence_state = "IDLE"

        if "appointment" in clean.lower() or "book" in clean.lower():
            self.customer_intent = "BOOK_APPOINTMENT"
        elif "cancel" in clean.lower():
            self.customer_intent = "CANCEL_BOOKING"
        elif "doctor" in clean.lower():
            self.customer_intent = self.customer_intent or "DOCTOR_INQUIRY"

        m = _NAME_RE.search(clean)
        if m:
            candidate = m.group(1).strip()
            if candidate.lower() not in {"busy", "sorry", "calling", "here", "fine", "okay", "ok", "good"}:
                self.patient_name = candidate

        hint = "neutral"
        for label, pat in _EMOTION_CUES.items():
            if pat.search(clean):
                hint = label
                break
        self.emotion_hint = hint

    def observe_tool(self, name: str, args: dict, result: dict) -> None:
        if name not in self.tool_facts_verified:
            self.tool_facts_verified.append(name)
        if not isinstance(result, dict):
            return

        if name == "search_doctors" and result.get("count") == 1:
            doc = result["doctors"][0]
            self.doctor_id = doc.get("doctor_id")
            self.doctor_name = doc.get("name")
            self.department = doc.get("department") or self.department
        elif name in {"check_slot_availability", "get_available_slots"}:
            self.requested_date = args.get("date") or self.requested_date
            self.requested_time = args.get("time") or self.requested_time
            if result.get("available"):
                self.availability_status = "AVAILABLE"
                self.validated_date = result.get("validated_date")
                self.slot_id = result.get("slot_id")
                self.booking_status = "SLOT_AVAILABLE"
                self.doctor_id = result.get("doctor_id") or self.doctor_id
                self.doctor_name = result.get("doctor_name") or self.doctor_name
            else:
                self.availability_status = result.get("availability_status", "UNAVAILABLE")
                self.booking_status = result.get("booking_status", "DRAFT")
        elif name == "get_doctor_details" and result.get("status") == "AVAILABLE":
            doc = result.get("doctor", {})
            self.doctor_id = doc.get("doctor_id") or self.doctor_id
            self.doctor_name = doc.get("name") or self.doctor_name
            self.department = doc.get("department") or self.department
        elif name == "reschedule_booking" and result.get("success"):
            b = result.get("booking", {})
            self.validated_date = b.get("date") or self.validated_date
            self.requested_time = b.get("time") or self.requested_time
            self.slot_id = b.get("slot_id") or self.slot_id
            self.booking_status = "CONFIRMED"
        elif name == "prepare_booking":
            self.booking_status = result.get("booking_status", self.booking_status)
            if result.get("ready_for_confirmation"):
                b = result.get("draft", {})
                self.patient_name = b.get("patient_name") or self.patient_name
                self.doctor_id = b.get("doctor_id") or self.doctor_id
                self.doctor_name = b.get("doctor_name") or self.doctor_name
                self.department = b.get("department") or self.department
                self.validated_date = b.get("date") or self.validated_date
                self.requested_time = b.get("time") or self.requested_time
                self.slot_id = b.get("slot_id") or self.slot_id
        elif name == "create_booking":
            self.booking_status = result.get("booking_status", "FAILED")
            if result.get("success") and result.get("booking_status") == "CONFIRMED":
                b = result.get("booking", {})
                self.booking_reference = b.get("id")
                self.patient_name = b.get("name") or self.patient_name
                self.validated_date = b.get("date") or self.validated_date
                self.requested_time = b.get("time") or self.requested_time
                self.slot_id = b.get("slot_id") or self.slot_id
        elif name == "cancel_booking" and result.get("success"):
            self.booking_status = "CANCELLED"
        elif name == "end_call":
            self.termination_requested = True
            self.call_status = "ENDING"
            self.silence_state = "TERMINATED"

    def record_interruption(self, discarded_text: str = "") -> None:
        self.interruption_count += 1
        if discarded_text.strip():
            self.unheard_segments_discarded += 1

    def snapshot(self) -> dict:
        return asdict(self)
