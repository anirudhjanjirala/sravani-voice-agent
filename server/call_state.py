"""Explicit structured call state, language detection, and intent helpers for Sravani.

Supports Telugu/Tenglish (te), Hindi/Hinglish (hi), Tamil/Tanglish (ta), and English (en).
Authoritative backend state so booking workflow, silence handling, and call
termination never rely solely on LLM conversational memory.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Literal

CallDirection = Literal["inbound", "outbound"]
LanguageCode = Literal["te", "hi", "ta", "en"]

# Unicode script detectors
_TELUGU_SCRIPT_RE = re.compile(r"[\u0C00-\u0C7F]")
_HINDI_SCRIPT_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_SCRIPT_RE = re.compile(r"[\u0B80-\u0BFF]")

# Romanized language cue detectors (common everyday conversational words)
_TELUGU_ROMAN_RE = re.compile(
    r"\b(?:andi|kaavaali|kavali|cheppandi|cheyandi|cheyyandi|repu|ellundi|ivala|ee\s*roje|"
    r"entha|ekkada|evaru|avunu|ledhu|ledu|ledhandi|sare|naaku|naku|naa|meeru|meeku|"
    r"telugu|tenglish|gurinchi|mundhu|tarvaatha|okka\s*nimisham|untaanu|petteyandi|"
    r"chudandi|chepthe|unnaru|unnaara|kaadhu|vaddu)\b",
    re.IGNORECASE,
)
_HINDI_ROMAN_RE = re.compile(
    r"\b(?:namaste|kya|hai|hain|chahiye|mujhe|mera|meri|aap|aapka|kab|kaise|kitna|kitne|"
    r"baje|kal|aaj|parson|nahi|nahin|haan|ji|dhanyavaad|shukriya|hindi|hinglish|baat|"
    r"karna|karni|karo|kar\s*do|batao|bataiye|rukiye|ruko|theek|achha|bohot|bahut|"
    r"kahan|kaun|samajh|rakh\s*do|kaat\s*do|subah|shaam|dopahar)\b",
    re.IGNORECASE,
)
_TAMIL_ROMAN_RE = re.compile(
    r"\b(?:vanakkam|venum|vendam|sollunga|irukku|irukka|illa|illai|eppo|evlo|naalai|"
    r"naalaiku|innaiku|inniki|enna|enaku|enakku|peyar|seri|romba|nandri|tamil|tanglish|"
    r"pesalama|panna|pannunga|mudiyuma|podhum|vaanga|ponga|irunga|oru\s*nimisham|"
    r"kaalai|maalai|madhiyam|puriyala|enga|yaaru|vaiyunga|poitu\s*varen|aama)\b",
    re.IGNORECASE,
)
_ENGLISH_STRONG_RE = re.compile(
    r"\b(?:i\s+want|i\s+need|can\s+you|could\s+you|please\s+book|what\s+is|who\s+is|"
    r"which\s+doctor|how\s+much|thank\s+you|in\s+english|speak\s+english|available\s+slots|"
    r"reschedule\s+my|cancel\s+my|looking\s+for|would\s+like|good\s+morning|good\s+evening|"
    r"good\s+afternoon|hang\s+up|end\s+the\s+call)\b",
    re.IGNORECASE,
)


def detect_language(text: str, current: LanguageCode = "te") -> LanguageCode:
    """Detect caller language (te / hi / ta / en) from script or Romanized cues.

    Preserves `current` on short or language-neutral utterances (like names or numbers).
    """
    if not text or not text.strip():
        return current
    s = text.strip()

    # 1. Explicit language switch requests
    if re.search(r"\b(?:in\s+hindi|speak\s+hindi|hindi\s+mein|हिंदी)\b", s, re.I):
        return "hi"
    if re.search(r"\b(?:in\s+tamil|speak\s+tamil|tamil\s+la|தமிழ்)\b", s, re.I):
        return "ta"
    if re.search(r"\b(?:in\s+english|speak\s+english|english\s+only)\b", s, re.I):
        return "en"
    if re.search(r"\b(?:in\s+telugu|speak\s+telugu|telugu\s+lo|తెలుగు)\b", s, re.I):
        return "te"

    # 2. Native script detection (unambiguous)
    if _HINDI_SCRIPT_RE.search(s):
        return "hi"
    if _TAMIL_SCRIPT_RE.search(s):
        return "ta"
    if _TELUGU_SCRIPT_RE.search(s):
        return "te"

    # 3. Romanized word scoring
    scores = {
        "te": len(_TELUGU_ROMAN_RE.findall(s)),
        "hi": len(_HINDI_ROMAN_RE.findall(s)),
        "ta": len(_TAMIL_ROMAN_RE.findall(s)),
    }
    best_indic = max(scores, key=scores.get)
    if scores[best_indic] > 0:
        return best_indic  # type: ignore[return-value]

    if _ENGLISH_STRONG_RE.search(s):
        return "en"

    return current


# Clear termination intents across Telugu, Hindi, Tamil, and English
_TERMINATION_RE = re.compile(
    r"(?:"
    # Telugu / Tenglish
    r"call\s*(?:cut|kat|end|disconnect|close)\s*(?:cheyandi|chey|cheyyandi|cheseyandi)?|"
    r"phone\s*(?:petteyandi|pettu|cut(?:\s*cheyandi|\s*chey)?|disconnect)|"
    r"disconnect\s*(?:cheyandi|chey|the\s*call)?|"
    r"avasaram?\s*(?:ledhu|ledandi|ledu)\s*(?:,?\s*(?:call|phone))?|"
    r"inka\s*(?:vaddu|vaddhandi|chaalu|emi\s*vaddu)|"
    r"కాల్\s*కట్\s*చేయండి|ఫోన్\s*పెట్టేయండి|అవసరం\s*లేదండి|ఇంకా\s*వద్దు|ఉంటాను|బై|"
    r"kaal\s*kat\s*cheyandi|kat\s*cheyandi|phonn\s*petteyandi|"
    # Hindi / Hinglish
    r"call\s*(?:cut|kaat|band)\s*(?:karo|kar\s*do|kijiye|dijiy[ea])|"
    r"phone\s*(?:rakh\s*do|rakh\s*dijiye|kaat\s*do|cut\s*karo)|"
    r"aur\s*kuch\s*nahi(?:n)?|bas\s*itna\s*hi|alvida|"
    r"कॉल\s*कट\s*करो|फोन\s*रख\s*दो|बस\s*इतना\s*ही|और\s*कुछ\s*नहीं|"
    # Tamil / Tanglish
    r"call\s*(?:cut|end)\s*(?:pannunga|pannu|pannidunga)|"
    r"phone\s*(?:vaiyunga|vainga|cut\s*pannunga)|"
    r"vera\s*onnum\s*illa(?:i)?|poitu\s*varen|podhum(?:\s*nga)?|"
    r"கால்\s*கட்\s*பண்ணுங்க|போன்\s*வையுங்க|போதும்|வேற\s*ஒன்னும்\s*இல்ல|"
    # English / universal
    r"hang\s*up|end\s*(?:the\s*)?call|that'?s\s*all|nothing\s*else|"
    r"^\s*(?:bye|goodbye|bye\s*andi|bye\s*ji|bye\s*nga|untaanu|untanandi|ok\s*bye|okay\s*bye|sare\s*bye|thanks\s*bye)[.!?\s]*$"
    r")",
    re.IGNORECASE,
)

# Phrases indicating caller needs a moment (pause silence checks)
_WAIT_REQUEST_RE = re.compile(
    r"(?:one\s*minute|one\s*second|hold\s*on|please\s*wait|wait\s*(?:a\s*sec|cheyandi|chey|karo|pannunga)|"
    r"okka\s*(?:nimisham|second)|aagandi|ఒక్క\s*నిమిషం|ఆగండి|"
    r"ek\s*(?:minute|second)|rukiye|ruko|एक\s*मिनट|रुकिए|"
    r"oru\s*(?:nimisham|second)|irunga|ஒரு\s*நிமிஷம்|இருங்க)",
    re.IGNORECASE,
)

# Short backchannel/acknowledgements that should NOT count as aggressive barge-in
_SHORT_ACK_RE = re.compile(
    r"^\s*(?:hmm+|mm+|ha+|haa+|haan(?:\s*ji)?|ji|aa+|oh+|okay|ok|sare|seri(?:\s*nga)?|aama|achha|theek\s*hai|avuna|avunu|"
    r"హా|ఆ|ఊ|ఓకే|సరే|हाँ(?:\s*जी)?|जी|ठीक\s*है|சரி|ஆமா)[.!?, ]*$",
    re.IGNORECASE,
)

_EMOTION_CUES = {
    "urgent": re.compile(
        r"chest pain|breathing|bleed|stroke|unconscious|accident|emergency|"
        r"gunde noppi|oopiri|seene mein dard|saans nahi|nenju vali|moochu",
        re.I,
    ),
    "frustrated": re.compile(
        r"irritat|frustrat|annoy|already told|malli malli|enni saarlu|late|delay|worst|"
        r"gussa|kitni baar|kovam|ethana thadava",
        re.I,
    ),
    "confused": re.compile(
        r"confus|ardham kaale|artham kale|not clear|slowly|explain again|malli cheppu|"
        r"samajh nahi|dheere|puriyala|medhuva",
        re.I,
    ),
    "busy": re.compile(
        r"\bbusy\b|driving|meeting|quick|tarvaatha|ippudu kaadhu|later|baad mein|appuram",
        re.I,
    ),
    "sad": re.compile(
        r"\bsad\b|worried|scared|bayam|kangaaru|baadha|stress|tension|dar lag|bhayam|kavalai",
        re.I,
    ),
}

_NAME_RE = re.compile(
    r"(?:my name is|naa peru|mera naam|en peyar|en peru|peru)\s+([A-Za-z]{2,24})",
    re.I,
)


def is_termination_intent(text: str) -> bool:
    """Return True if the caller clearly wants to end the call."""
    if not text or not text.strip():
        return False
    if re.fullmatch(r"(?:inka vaddu|ఇంకా వద్దు|podhum|போதும்)[.!? ]*", text.strip(), re.I):
        return True
    if re.search(
        r"don't|do not|dont|cheyaku|cheyyaku|cheyod|vaddu|వద్దు|చేయొద్దు|mat\s+karo|pannadheenga|vendam",
        text,
        re.I,
    ):
        return False
    clean = re.sub(
        r"^(?:(?:okay|ok|andi|ji|nga|sare|seri|theek\s+hai|please|thanks|dhanyavaad|nandri)[,\s]+)+",
        "",
        text.strip(),
        flags=re.I,
    )
    return all(_TERMINATION_RE.fullmatch(part.strip()) for part in clean.rstrip(".!? ").split(","))


def is_wait_request(text: str) -> bool:
    """Return True if caller asked for a moment to think/check."""
    return bool(text and _WAIT_REQUEST_RE.search(text))


def is_short_acknowledgement(text: str) -> bool:
    """Return True for tiny backchannel acks like 'hmm', 'haa', 'haan ji', 'seri', 'okay'."""
    return bool(text and _SHORT_ACK_RE.match(text.strip()))


@dataclass
class CallState:
    call_direction: CallDirection = "inbound"
    call_status: str = "CONNECTING"
    active_language: LanguageCode = "te"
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
        self.active_language = detect_language(clean, current=self.active_language)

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
