"""Explicit structured call state, dynamic language management, semantic end-of-turn
analysis, and conversation state machine for Sravani.

Supports Telugu/Tenglish (te), Hindi/Hinglish (hi), Tamil/Tanglish (ta), and English (en).
Authoritative backend state so language switching, patient listening, turn ownership,
booking workflow, silence handling, and call termination never rely solely on LLM memory.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Literal

CallDirection = Literal["inbound", "outbound"]
LanguageCode = Literal["te", "hi", "ta", "en"]
CodeSwitchPref = Literal["natural", "strict_native", "english_mixed"]

ConversationState = Literal[
    "LISTENING",
    "CUSTOMER_SPEAKING",
    "CUSTOMER_PAUSED",
    "CUSTOMER_THINKING",
    "TURN_COMPLETION_PENDING",
    "PROCESSING",
    "TOOL_EXECUTION",
    "AGENT_SPEAKING",
    "INTERRUPTED",
    "WAITING_FOR_CUSTOMER",
    "CALL_ENDING",
]

TurnStatus = Literal[
    "COMPLETE",
    "INCOMPLETE",
    "HESITATION",
    "WAIT_REQUEST",
    "ACK_ONLY",
    "TERMINATION",
]

LANGUAGE_NAMES: dict[LanguageCode, str] = {
    "te": "Tenglish (spoken Telugu + everyday English words)",
    "hi": "Hinglish (spoken Hindi + everyday English words)",
    "ta": "Tanglish (spoken Tamil + everyday English words)",
    "en": "Indian English",
}

# Unicode script detectors
_TELUGU_SCRIPT_RE = re.compile(r"[\u0C00-\u0C7F]")
_HINDI_SCRIPT_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_SCRIPT_RE = re.compile(r"[\u0B80-\u0BFF]")

# Explicit language switch request detectors (highest priority over auto-detection)
# Supports spaced ("telugu lo"), compound Romanized ("telugulo"), AND native scripts.
_EXPLICIT_SWITCH_PATTERNS: list[tuple[LanguageCode, re.Pattern[str]]] = [
    (
        "te",
        re.compile(
            r"(?:\b(?:in\s+telugu|speak\s+(?:in\s+)?telugu|telugu\s*(?:lo|lone|mein|me|la|only|please)|"
            r"switch\s+to\s+telugu|talk\s+in\s+telugu|telugu\s*(?:cheppandi|cheppu|cheppochu|cheppochugaa|maatlaadu|maatlaadandi)|"
            r"tenglish\s*(?:lo|please))\b|"
            r"తెలుగులో|తెలుగులోనే|తెలుగు\s*లో|तेलुगु\s*में|தெலுங்குல|தெலுங்கில்)",
            re.IGNORECASE,
        ),
    ),
    (
        "hi",
        re.compile(
            r"(?:\b(?:in\s+hindi|speak\s+(?:in\s+)?hindi|hindi\s*(?:mein|me|lo|la|only|please)|"
            r"switch\s+to\s+hindi|talk\s+in\s+hindi|hindi\s*(?:batao|boliye|baat\s+karo))\b|"
            r"हिंदी\s*में|हिन्दी\s*में|హిందీలో|ஹிந்தில|ஹிந்தியில்)",
            re.IGNORECASE,
        ),
    ),
    (
        "ta",
        re.compile(
            r"(?:\b(?:in\s+tamil|speak\s+(?:in\s+)?tamil|tamil\s*(?:mein|me|lo|la|only|please)|"
            r"switch\s+to\s+tamil|talk\s+in\s+tamil|tamil\s*(?:pesunga|sollunga|baat\s+kar))\b|"
            r"தமிழ்ல|தமிழில்|तमिल\s*में|తమిళంలో)",
            re.IGNORECASE,
        ),
    ),
    (
        "en",
        re.compile(
            r"(?:\b(?:in\s+english|speak\s+(?:in\s+)?english|english\s*(?:mein|me|lo|la|only|please)|"
            r"switch\s+to\s+english|talk\s+in\s+english|continue\s+in\s+english)\b|"
            r"इंग्लिश\s*में|இங்கிலீஷ்ல|ఇంగ్లీష్‌లో|ఇంగ్లీష్\s*లో)",
            re.IGNORECASE,
        ),
    ),
]

# Capability question detector: e.g. "Can you speak Hindi?" / "Hindi lo matladava?" / "Tamil pesuveengala?"
# Intentionally does NOT match arbitrary '?' at end (e.g. "Tamil mein baat karo, slot irukka?" is a REQUEST, not a capability question).
_CAPABILITY_Q_RE = re.compile(
    r"\b(?:can\s+you\s+speak|do\s+you\s+speak|could\s+you\s+speak|will\s+you\s+speak|"
    r"you\s+know|do\s+you\s+know|matladava|maatladava|matladagalava|maatladagalava|"
    r"matladuthava|cheppagalava|aati\s+hai|aata\s+hai|bol\s+sakte|bol\s+sakti|"
    r"pesuveengala|pesalama|pesuva|theriyuma|solla\s+mudiyuma)\b",
    re.IGNORECASE,
)

# Short affirmative / negative consent replies for pending language switch confirmation
_CONSENT_YES_RE = re.compile(
    r"^\s*(?:(?:okay|ok|sare|seri|haan|haa|yes)[,\s]+)*(?:ha+|haa+|haan(?:\s*ji)?|yes|yeah|yep|sure|okay|ok|sare|sarenandi|avunu|avunandi|"
    r"seri(?:\s*nga)?|aama|aamam|theek\s*hai|bilkul|continue|go\s*ahead|please|"
    r"pesunga|pesung|baat\s+karo|boliye|cheppandi|maatlaadu|matlaadu|"
    r"హా|అవును|అవునండి|సరే|ఓకే|हाँ|हाँ\s*जी|ठीक\s*है|ஆமா|சரி|பேசுங்க)[.!?, ]*$",
    re.IGNORECASE,
)
_CONSENT_NO_RE = re.compile(
    r"^\s*(?:no|nope|nah|nahi|nahin|vaddu|vaddhandi|oddu|ledu|ledhu|ledhandi|vendam|illa|illai|"
    r"don't|dont|not\s+needed|no\s+thanks|ఇక్కడే|వద్దు|లేదు|नहीं|இல்ல|வேண்டாம்)[.!?, ]*$",
    re.IGNORECASE,
)

# Language complaint / rejection cues
_COMPLAINT_RE = re.compile(
    r"(?:enduku|why|kyu|kyun|yen|epdi|velthunna|cheppochu|cheppochuga|cheppochugaa|mat\s*bolo|nahi\s*chahiye|vendam|oddu|vaddu|stopped|forget|marchipoy)",
    re.IGNORECASE,
)

# Ambiguous bare hour time check (e.g., "1:00 ki" / "1 o'clock" without AM/PM/morning/afternoon/evening)
_AMBIGUOUS_HOUR_RE = re.compile(
    r"^\s*(?:aa|uh|um|at|okay|ok|sare)?[,\s]*(?:1[0-2]|0?[1-9])(?::00|:30|\s*o'?\s*clock|\s*ganta(?:laku|ki)?|\s*baje|\s*manikku)?\s*(?:ki|ku|ko|ke)?[.!?\s]*$",
    re.IGNORECASE,
)
_EXPLICIT_MERIDIEM_RE = re.compile(
    r"\b(?:am|pm|a\.m\.|p\.m\.|morning|afternoon|evening|night|noon|udayam|madhyaahnam|madhyaahnan|saayantram|raatri|subah|dopahar|shaam|raat|kaalai|madhiyam|maalai|iravu)\b|"
    r"ఉదయం|మధ్యాహ్నం|సాయంత్రం|రాత్రి|सुबह|दोपहर|शाम|रात|காலை|மதியம்|மாலை",
    re.IGNORECASE,
)

# Romanized language cue detectors (common everyday conversational words)
_TELUGU_ROMAN_RE = re.compile(
    r"\b(?:andi|kaavaali|kavali|cheppandi|cheyandi|cheyyandi|repu|ellundi|ivala|ee\s*roje|"
    r"entha|ekkada|evaru|avunu|ledhu|ledu|ledhandi|sare|naaku|naku|naa|meeru|meeku|"
    r"telugu|tenglish|gurinchi|mundhu|tarvaatha|okka\s*nimisham|untaanu|petteyandi|"
    r"chudandi|chepthe|unnaru|unnaara|kaadhu|vaddu|daggara|maatlaadali|maatlaadandi)\b",
    re.IGNORECASE,
)
_HINDI_ROMAN_RE = re.compile(
    r"\b(?:namaste|kya|hai|hain|chahiye|mujhe|mera|meri|aap|aapka|kab|kaise|kitna|kitne|"
    r"baje|kal|aaj|parson|nahi|nahin|haan|ji|dhanyavaad|shukriya|hindi|hinglish|baat|"
    r"karna|karni|karo|kar\s*do|kar\s*lo|batao|bataiye|rukiye|ruko|theek|achha|bohot|bahut|"
    r"kahan|kaun|samajh|rakh\s*do|kaat\s*do|subah|shaam|dopahar|hum|tum|bhi)\b",
    re.IGNORECASE,
)
_TAMIL_ROMAN_RE = re.compile(
    r"\b(?:vanakkam|venum|vendam|sollunga|irukku|irukka|illa|illai|eppo|evlo|naalai|"
    r"naalaiku|innaiku|inniki|enna|enaku|enakku|peyar|seri|romba|nandri|tamil|tanglish|"
    r"pesalama|panna|pannunga|mudiyuma|podhum|vaanga|ponga|irunga|oru\s*nimisham|"
    r"kaalai|maalai|madhiyam|puriyala|enga|yaaru|vaiyunga|poitu\s*varen|aama|ungalukku|ennikki)\b",
    re.IGNORECASE,
)
_ENGLISH_STRONG_RE = re.compile(
    r"\b(?:i\s+want|i\s+need|can\s+you|could\s+you|please\s+book|what\s+is|who\s+is|"
    r"which\s+doctor|how\s+much|thank\s+you|in\s+english|speak\s+english|available\s+slots|"
    r"reschedule\s+my|cancel\s+my|looking\s+for|would\s+like|good\s+morning|good\s+evening|"
    r"good\s+afternoon|hang\s+up|end\s+the\s+call|hospital\s+address|consultation\s+fee)\b",
    re.IGNORECASE,
)

# Phrases that explicitly request a code-switching mode
_STRICT_NATIVE_RE = re.compile(
    r"\b(?:pure\s+(?:telugu|hindi|tamil)|only\s+(?:telugu|hindi|tamil)|no\s+english|"
    r"strict\s+(?:telugu|hindi|tamil)|shuddh\s+hindi)\b",
    re.IGNORECASE,
)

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
    r"phone\s*(?:rakh\s*do|rakh\s*dijiye|rakhiye|kaat\s*do|kaat\s*dijiye|cut\s*karo)|"
    r"aur\s*kuch\s*nahi(?:n)?|bas\s*itna\s*hi|alvida|"
    r"कॉल\s*कट\s*करो|कॉल\s*काट\s*दीजिए|फोन\s*रख\s*दो|फोन\s*रखिए|बस\s*इतना\s*ही|और\s*कुछ\s*नहीं|"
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
    r"(?:one\s*(?:minute|second|moment|sec)|hold\s*on|please\s*wait|let\s*me\s*(?:check|think)|"
    r"wait\s*(?:a\s*sec|cheyandi|chey|karo|pannunga)|"
    r"okka\s*(?:nimisham|second|kshanam)|aagandi|chuskoni\s*cheptha|ఒక్క\s*నిమిషం|ఆగండి|"
    r"ek\s*(?:minute|second)|rukiye|ruko|sochne\s*do|एक\s*मिनट|रुकिए|"
    r"oru\s*(?:nimisham|second)|irunga|paarthu\s*solren|ஒரு\s*நிமிஷம்|இருங்க)",
    re.IGNORECASE,
)

# Short backchannel/acknowledgements that should NOT trigger turn completion or barge-in
_SHORT_ACK_RE = re.compile(
    r"^\s*(?:hmm+|mm+|mhm+|ha+|haa+|haan(?:\s*ji)?|ji|aa+|uh+|uhh+|um+|umm+|oh+|ah+|"
    r"okay|ok|sare|seri(?:\s*nga)?|aama|achha|theek\s*hai|avuna|avunu|right|yeah|yep|"
    r"హా|ఆ|ఊ|ఓకే|సరే|हाँ(?:\s*जी)?|जी|ठीक\s*है|சரி|ஆமா)[.!?,… ]*$",
    re.IGNORECASE,
)

# Multi-signal incomplete utterance endings (trailing conjunctions, postpositions, open clauses)
_INCOMPLETE_TRAILING_RE = re.compile(
    r"(?:"
    r"\.\.\.|…|[,;\-—]\s*$|"
    r"\b(?:kosam|ante|gurinchi|kani|kaani|leka|ledha|ledante|tarvaatha|mundhu|eppudu|daggara|"
    r"naku|naaku|naa|nenu|meeru|meeku|idhi|adhi|entante|actually|basically|maybe|like|"
    r"and|but|or|so|because|about|for|with|to|from|at|in|on|if|when|that|which|wanted\s+to|"
    r"need\s+a|looking\s+for|would\s+like\s+to|i\s+was|i\s+want\s+to|i\s+need\s+to|"
    r"lekin|magar|par|aur|kyunki|toh|mein|mera|meri|mujhe|aap|ya|phir|matlab|jaise|agar|"
    r"aana|ana|apram|appuram|adhu|idhu|enaku|enakku|naan|ungal|illa|illana|kaga|kitta|"
    r"repu\s+morning|kal\s+subah|naalai\s+kaalai|tomorrow\s+morning|doctor\s+gaaru|"
    r"doctor\s+ji|doctor\s+saar)\s*[.!?,…]*$"
    r")",
    re.IGNORECASE,
)

# Hesitation / stammer / disfluency signals (pure pause/ellipsis alone maps to INCOMPLETE -> CUSTOMER_PAUSED)
_HESITATION_RE = re.compile(
    r"(?:\b(?:uh+|um+|er+|ah+|hmm+|eh+)\b|"
    r"\b([a-z]{1,6})\s+\1\b|"  # repeated word/syllable stammer ("I I", "naa naa", "ek ek")
    r"\b[a-z]{1,4}-\s)",
    re.IGNORECASE,
)

# Complete-sentence ending verbs / request forms across 4 languages
_COMPLETE_ENDING_RE = re.compile(
    r"(?:"
    r"\?\s*$|"
    r"\b(?:kaavaali|kavali|cheppandi|cheyandi|cheyyandi|chudandi|pettandi|pettu|ledhu|ledu|ledhandi|"
    r"undhi|undi|undhandi|avunu|kaadhu|vaddu|chalu|chaalu|entha|ekkada|evaru|eppudu|unnaara|"
    r"chahiye|batao|bataiye|karo|kar\s*do|kar\s*lo|kijiye|dijiye|hai|hain|nahi|nahin|baje|"
    r"theek\s*hai|kitna|kitne|kab|kahan|kaun|boliye|rakhiye|rakh\s*do|"
    r"venum|vendam|sollunga|pannunga|irukku|irukka|illa|illai|evlo|eppo|enga|yaaru|podhum|"
    r"please|thanks|thank\s+you|confirm|confirmed|yes|no|cancel|reschedule|available|address|fee|price|"
    r"cardiology|neurology|orthopaedics|pediatrics|ent|urology|nephrology|oncology|gynaecology|"
    r"am|pm|morning|afternoon|evening|today|tomorrow|yesterday)\b[.!?\s]*$"
    r")",
    re.IGNORECASE,
)

# Cross-language leakage detectors (used on assistant transcripts for regression & audit)
_REPEATED_ACK_RE = re.compile(
    r"\b(?:ji\s+bilkul|haa\s+andi|haan\s+andi|saringa|certainly|of\s+course)\b",
    re.IGNORECASE,
)
_LEAKAGE_RULES: dict[LanguageCode, list[tuple[str, re.Pattern[str]]]] = {
    "hi": [
        ("telugu_script_in_hi", _TELUGU_SCRIPT_RE),
        ("tamil_script_in_hi", _TAMIL_SCRIPT_RE),
        ("telugu_words_in_hi", re.compile(r"\b(?:andi|kaavaali|cheppandi|cheyandi|unnaara|ledhandi|petteyandi|gurinchi|lo-ne)\b", re.I)),
        ("tamil_words_in_hi", re.compile(r"\b(?:saringa|ungalukku|sollunga|irukkeengala|venum|pannunga|ennikki|naalaiku)\b", re.I)),
    ],
    "ta": [
        ("telugu_script_in_ta", _TELUGU_SCRIPT_RE),
        ("hindi_script_in_ta", _HINDI_SCRIPT_RE),
        ("telugu_words_in_ta", re.compile(r"\b(?:andi|kaavaali|cheppandi|cheyandi|unnaara|ledhandi|lo-ne|ani\s+cheppandi|maatlaadutunnaanu)\b", re.I)),
        ("hindi_words_in_ta", re.compile(r"\b(?:ji\s+bilkul|karti\s+hoon|kar\s+dete|bataiye|aapka|aapki|hamare\s+paas|kya\s+aap|chahiye)\b", re.I)),
    ],
    "te": [
        ("hindi_script_in_te", _HINDI_SCRIPT_RE),
        ("tamil_script_in_te", _TAMIL_SCRIPT_RE),
        ("hindi_words_in_te", re.compile(r"\b(?:ji\s+bilkul|karti\s+hoon|kar\s+dete|bataiye|aapka|aapki|hamare\s+paas|chahiye|nahin)\b", re.I)),
        ("tamil_words_in_te", re.compile(r"\b(?:saringa|ungalukku|sollunga|irukkeengala|venum|pannunga|ennikki)\b", re.I)),
    ],
    "en": [
        ("telugu_script_in_en", _TELUGU_SCRIPT_RE),
        ("hindi_script_in_en", _HINDI_SCRIPT_RE),
        ("tamil_script_in_en", _TAMIL_SCRIPT_RE),
        ("telugu_words_in_en", re.compile(r"\b(?:andi|kaavaali|cheppandi|cheyandi|unnaara|ledhandi)\b", re.I)),
        ("hindi_words_in_en", re.compile(r"\b(?:ji\s+bilkul|karti\s+hoon|bataiye|aapka|aapki|chahiye)\b", re.I)),
        ("tamil_words_in_en", re.compile(r"\b(?:saringa|ungalukku|sollunga|irukkeengala|venum|pannunga)\b", re.I)),
    ],
}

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


def classify_language_intent(text: str) -> tuple[str, LanguageCode | None]:
    """Classify language-related intent in caller utterance.

    Returns (intent, target_language):
      - ("CAPABILITY_QUESTION", "hi") for e.g. "Can you speak Hindi?" / "Hindi lo matladava?"
      - ("COMPLAINT", "te") for e.g. "Telugulo cheppochugaa, enduku Hindi loki velthunnav?"
      - ("TRANSLATION", "te") for e.g. "ide mallee telugulo cheppu"
      - ("REQUEST", "hi") for e.g. "Hindi mein baat karo na" / "Tamil lo matlaadu"
      - ("MENTION", None) when a language word is merely mentioned without switching intent
      - ("NONE", None) otherwise
    """
    if not text or not text.strip():
        return ("NONE", None)
    s = text.strip()
    is_complaint = bool(_COMPLAINT_RE.search(s))
    is_translation = bool(re.search(r"\b(?:malli|mallee|again|translate|repeat|ide\s+mallee|phir\s+se)\b|మళ్ళీ|ఫిర్|மீண்டும்", s, re.I))
    is_capability_q = bool(_CAPABILITY_Q_RE.search(s))

    matched_targets: list[tuple[LanguageCode, int]] = []
    for code, pat in _EXPLICIT_SWITCH_PATTERNS:
        m = pat.search(s)
        if m:
            matched_targets.append((code, m.start()))

    if matched_targets:
        non_rejected: list[tuple[LanguageCode, int]] = []
        for code, pos in matched_targets:
            window_before = s[max(0, pos - 18):pos].lower()
            window_after = s[pos:min(len(s), pos + 30)].lower()
            if re.search(r"(?:enduku|why|not|no|don't|stop|kyu|kyun)\s*$", window_before) or re.search(
                r"(?:loki\s+velth|nahi\s+chahiye|mat\s+bolo|vendam|oddu|vaddu|bandh)", window_after
            ):
                continue
            non_rejected.append((code, pos))
        chosen = non_rejected[0][0] if non_rejected else matched_targets[0][0]
        if is_complaint:
            return ("COMPLAINT", chosen)
        if is_translation:
            return ("TRANSLATION", chosen)
        # Capability question asks "CAN you speak X?" — requires customer confirmation!
        if is_capability_q and not re.search(r"\b(?:baat\s+karo|boliye|matlaadu|maatlaadu|cheppu|cheppandi|sollunga|pesunga|switch\s+to|continue\s+in)\b", s, re.I):
            return ("CAPABILITY_QUESTION", chosen)
        return ("REQUEST", chosen)

    # Bare single-word language name ("English", "Hindi", "Tamil", "Telugu") -> explicit request
    bare_lang = re.fullmatch(r"\s*(?:(english)|(hindi)|(tamil)|(telugu))[.!?\s]*", s, re.I)
    if bare_lang:
        mapping = [(1, "en"), (2, "hi"), (3, "ta"), (4, "te")]
        for grp, code in mapping:
            if bare_lang.group(grp):
                return ("REQUEST", code)  # type: ignore[return-value]

    if re.search(r"\b(?:hindi|tamil|telugu|english)\b", s, re.I):
        return ("MENTION", None)
    return ("NONE", None)


def is_consent_yes(text: str) -> bool:
    return bool(text and _CONSENT_YES_RE.match(text.strip()))


def is_consent_no(text: str) -> bool:
    return bool(text and _CONSENT_NO_RE.match(text.strip()))


def detect_explicit_language_request(text: str) -> LanguageCode | None:
    """Return requested language if the caller explicitly asked to switch or complained, else None."""
    intent, target = classify_language_intent(text)
    if intent in {"REQUEST", "COMPLAINT", "TRANSLATION"} and target is not None:
        return target
    return None


def is_ambiguous_time(text: str) -> bool:
    """Return True if a bare hour time like '1:00 ki' or '1 o'clock' lacks AM/PM context."""
    if not text or not text.strip():
        return False
    if _EXPLICIT_MERIDIEM_RE.search(text):
        return False
    return bool(_AMBIGUOUS_HOUR_RE.match(text.strip()))


def detect_language(
    text: str,
    current: LanguageCode = "te",
    *,
    locked_preference: LanguageCode | None = None,
) -> LanguageCode:
    """Detect caller language (te / hi / ta / en) from explicit request, script, or Romanized cues.

    Explicit language requests always override everything and update the sticky preference.
    If `locked_preference` is set, neutral utterances and single stray words do NOT revert
    back to default Telugu — only a clear explicit switch request or strong full-sentence
    switch in another language changes the active language.
    """
    if not text or not text.strip():
        return locked_preference or current
    s = text.strip()

    # 1. Explicit language switch requests always take highest priority
    explicit = detect_explicit_language_request(s)
    if explicit is not None:
        return explicit

    # 2. If caller asked to end the call in any language, do not flip active language
    if is_termination_intent(s):
        return locked_preference or current

    # 3. Native script detection (unambiguous, unless locked and single stray word)
    script_hits = {
        "hi": len(_HINDI_SCRIPT_RE.findall(s)),
        "ta": len(_TAMIL_SCRIPT_RE.findall(s)),
        "te": len(_TELUGU_SCRIPT_RE.findall(s)),
    }
    best_script = max(script_hits, key=script_hits.get)
    if script_hits[best_script] > 0:
        if locked_preference and best_script != locked_preference and script_hits[best_script] < 4:
            return locked_preference
        return best_script  # type: ignore[return-value]

    # 4. Romanized word scoring
    scores = {
        "te": len(_TELUGU_ROMAN_RE.findall(s)),
        "hi": len(_HINDI_ROMAN_RE.findall(s)),
        "ta": len(_TAMIL_ROMAN_RE.findall(s)),
    }
    best_indic = max(scores, key=scores.get)
    if scores[best_indic] > 0:
        # Respect explicit locked preference against weak single-word leakage (e.g., "sare", "ji")
        if locked_preference and best_indic != locked_preference and scores[best_indic] < 2:
            return locked_preference
        return best_indic  # type: ignore[return-value]

    if _ENGLISH_STRONG_RE.search(s):
        if locked_preference and locked_preference != "en" and len(s.split()) < 4:
            return locked_preference
        return "en"

    return locked_preference or current


def detect_language_leakage(text: str, active_language: LanguageCode) -> list[str]:
    """Return list of cross-language leakage tags found in an assistant reply."""
    if not text or not text.strip():
        return []
    hits: list[str] = []
    for tag, pat in _LEAKAGE_RULES.get(active_language, []):
        if pat.search(text):
            hits.append(tag)
    return hits


def detect_repeated_ack(text: str, previous_agent_text: str | None) -> str | None:
    """Return matched formal acknowledgement if repeated across consecutive turns."""
    if not text:
        return None
    cur = _REPEATED_ACK_RE.search(text)
    if not cur:
        return None
    if previous_agent_text and _REPEATED_ACK_RE.search(previous_agent_text):
        return cur.group(0)
    return None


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
class TurnAssessment:
    status: TurnStatus
    recommended_window_ms: int
    reason: str
    is_complete: bool


def analyze_turn_completeness(
    text: str,
    *,
    active_language: LanguageCode = "te",
    pending_question: str | None = None,
) -> TurnAssessment:
    """Multi-signal semantic end-of-turn assessment for patient listening.

    Combines termination/wait/backchannel detection, grammatical completeness,
    trailing clause cues, hesitation/stammering, and pending-question context.
    Adaptive listening windows:
      - Clearly complete sentence: 450 ms (350-600 ms target)
      - Possibly incomplete sentence: 1200 ms (800-1500 ms target)
      - Hesitation / thinking pause: 2200 ms (1500-3000 ms target)
      - Explicit wait request: 0 (stay silent until caller speaks)
    """
    clean = (text or "").strip()
    if not clean:
        return TurnAssessment("ACK_ONLY", 2200, "empty_utterance", False)

    if is_termination_intent(clean):
        return TurnAssessment("TERMINATION", 350, "explicit_call_termination", True)

    if is_wait_request(clean):
        return TurnAssessment("WAIT_REQUEST", 30000, "caller_requested_wait", False)

    if is_short_acknowledgement(clean):
        return TurnAssessment("ACK_ONLY", 2400, "short_backchannel_or_filler", False)

    words = clean.split()
    has_trailing_incomplete = bool(_INCOMPLETE_TRAILING_RE.search(clean))
    has_hesitation = bool(_HESITATION_RE.search(clean))
    has_complete_ending = bool(_COMPLETE_ENDING_RE.search(clean))

    # Contextual single-word/short answer (e.g., patient name "Anirudh" or date "tomorrow")
    if pending_question and len(words) <= 3 and not has_trailing_incomplete and not has_hesitation:
        return TurnAssessment("COMPLETE", 500, f"contextual_reply_for_{pending_question}", True)

    # Clear trailing open clause ("Nenu appointment kosam...", "Actually naaku...", "Haan, lekin...")
    if has_trailing_incomplete:
        if has_hesitation:
            return TurnAssessment("HESITATION", 2200, "trailing_clause_with_hesitation", False)
        return TurnAssessment("INCOMPLETE", 1250, "trailing_open_clause", False)

    # Disfluency / stammer / thinking pause inside a short fragment
    if has_hesitation and not has_complete_ending:
        return TurnAssessment("HESITATION", 2100, "hesitation_or_stammer", False)

    # Bare 1-2 word non-terminal fragment (e.g., "Nenu", "Doctor", "Actually")
    if len(words) <= 2 and not has_complete_ending:
        return TurnAssessment("INCOMPLETE", 1150, "short_unfinished_fragment", False)

    # Clear complete utterance
    if has_complete_ending or len(words) >= 4:
        return TurnAssessment("COMPLETE", 450, f"complete_{active_language}_turn", True)

    return TurnAssessment("INCOMPLETE", 1000, "ambiguous_short_turn", False)


@dataclass
class CallState:
    call_direction: CallDirection = "inbound"
    call_status: str = "CONNECTING"
    conversation_state: ConversationState = "LISTENING"
    # Consent-based language state management (explicit fields per architecture spec)
    current_language: LanguageCode = "te"
    detected_language: LanguageCode = "te"
    active_language: LanguageCode = "te"
    previous_language: LanguageCode = "te"
    provisional_language: LanguageCode | None = None
    requested_language: LanguageCode | None = None
    pending_language: LanguageCode | None = None
    confirmed_language: LanguageCode = "te"
    language_confirmation_pending: bool = False
    language_switch_pending: bool = False
    customer_language_preference: LanguageCode | None = None
    code_switching_preference: CodeSwitchPref = "natural"
    language_preference_history: list[dict] = field(default_factory=list)
    language_switch_history: list[dict] = field(default_factory=list)
    # Turn ownership & listening metrics
    current_customer_turn_id: int = 0
    active_response_turn_id: int = 0
    last_turn_assessment: dict = field(default_factory=dict)
    duplicate_ai_turns_blocked: int = 0
    duplicate_response_count: int = 0
    stale_responses_discarded: int = 0
    # Duplicate confirmation protection
    pending_confirmation_id: str | None = None
    confirmation_requested_for_slot: str | None = None
    confirmation_prompted_in_turn: bool = False
    # Leakage / ack audit
    language_leakage_events: list[dict] = field(default_factory=list)
    repeated_ack_events: list[dict] = field(default_factory=list)
    # Booking & caller context (preserved across all language switches)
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

    def transition(self, new_state: ConversationState) -> None:
        self.conversation_state = new_state

    def update_language_from_text(self, text: str, *, is_final: bool = True) -> bool:
        """Consent-based language state machine.

        Rules:
        1. Capability question ("Can you speak Hindi?" / "Hindi lo matladava?") sets
           `pending_language` & `language_confirmation_pending = True` WITHOUT switching.
        2. When `language_confirmation_pending` is True, affirmative reply commits
           `pending_language` as `confirmed_language`; negative reply clears it.
        3. Explicit immediate switch / complaint / translation ("Hindi mein baat karo",
           "తెలుగులో మాట్లాడు") counts as explicit consent and commits immediately.
        4. Short acknowledgements ("avunu", "yes"), dates, numbers, doctor/patient names,
           medical terms, and incidental English questions NEVER flip `confirmed_language`!
        Returns True if committed `active_language` / `confirmed_language` changed.
        """
        if not text or not text.strip():
            return False
        if _STRICT_NATIVE_RE.search(text):
            self.code_switching_preference = "strict_native"

        # Always record raw detected signal separately from confirmed preference
        self.detected_language = detect_language(text, current=self.confirmed_language)

        # 1. Resolve pending language confirmation FIRST (only on finalized utterances)
        if is_final and self.language_confirmation_pending and self.pending_language is not None:
            if is_consent_yes(text):
                target = self.pending_language
                self.language_confirmation_pending = False
                self.pending_language = None
                return self._commit_language(target, intent="CONSENT_CONFIRMED", explicit=True, is_final=is_final)
            if is_consent_no(text):
                self.language_preference_history.append(
                    {
                        "action": "declined",
                        "language": self.pending_language,
                        "kept": self.confirmed_language,
                        "turn_id": self.current_customer_turn_id,
                    }
                )
                self.language_confirmation_pending = False
                self.pending_language = None
                return False

        # 2. Classify explicit language intent
        intent, target = classify_language_intent(text)
        if intent == "CAPABILITY_QUESTION" and target is not None:
            self.requested_language = target
            self.provisional_language = target
            if target != self.confirmed_language:
                self.pending_language = target
                self.language_confirmation_pending = True
                self.language_preference_history.append(
                    {
                        "action": "confirmation_pending",
                        "language": target,
                        "from": self.confirmed_language,
                        "turn_id": self.current_customer_turn_id,
                    }
                )
            return False

        if target is not None and intent in {"REQUEST", "COMPLAINT", "TRANSLATION"}:
            self.requested_language = target
            self.language_confirmation_pending = False
            self.pending_language = None
            return self._commit_language(target, intent=intent, explicit=True, is_final=is_final)

        if intent == "MENTION":
            return False

        # 3. Never independently switch language on short acks, numbers, names, medical terms, or unconfirmed drift
        self.provisional_language = self.detected_language
        return False

    def _commit_language(
        self,
        new_lang: LanguageCode,
        *,
        intent: str,
        explicit: bool,
        is_final: bool,
    ) -> bool:
        self.provisional_language = new_lang
        if explicit:
            self.customer_language_preference = new_lang
        if new_lang != self.confirmed_language:
            self.previous_language = self.confirmed_language
            self.confirmed_language = new_lang
            self.current_language = new_lang
            self.active_language = new_lang
            self.language_switch_pending = True
            entry = {
                "from": self.previous_language,
                "to": new_lang,
                "explicit": explicit,
                "intent": intent,
                "is_final": is_final,
                "turn_id": self.current_customer_turn_id,
            }
            self.language_switch_history.append(entry)
            self.language_preference_history.append({"action": "committed", **entry})
            return True
        return False

    def acknowledge_language_switch(self) -> None:
        self.language_switch_pending = False

    def language_directive(self) -> str:
        """Compact runtime context snapshot sent on explicit/detected language switch."""
        lang_label = LANGUAGE_NAMES[self.active_language]
        parts = [
            f"ACTIVE LANGUAGE (MANDATORY): {lang_label} [{self.active_language}].",
            "ALWAYS speak natural everyday code-mixed phone style (Telugu->Tenglish, Hindi->Hinglish, Tamil->Tanglish). NEVER use pure textbook/literary language.",
            "ALWAYS use English words for: patient, doctor, appointment, slot, date, time, confirm, check, ready, booking ID, morning, evening, convenient (NEVER say rogi/रोगी/मरीज़/நோயாளி).",
            "Do NOT mix suffixes or grammar from other Indian languages.",
            "Do NOT repeat formal acknowledgements like 'Ji bilkul', 'Haa andi', 'Saringa', 'Certainly', or 'Of course'.",
            "Ask ONLY ONE relevant question per turn. Do NOT restart the conversation.",
        ]
        if self.language_confirmation_pending and self.pending_language:
            pending_label = LANGUAGE_NAMES[self.pending_language]
            parts.append(
                f"LANGUAGE CONFIRMATION PENDING: Caller asked if you can speak {pending_label}. "
                f"Do NOT switch yet! Briefly confirm you can speak {pending_label} and ask once in {lang_label} "
                f"whether they want to continue in {pending_label}, then wait."
            )
        if self.customer_language_preference:
            parts.append(
                f"Caller confirmed preference: {LANGUAGE_NAMES[self.customer_language_preference]}. Do NOT revert to Telugu."
            )
        ctx = []
        if self.patient_name:
            ctx.append(f"patient_name={self.patient_name}")
        if self.department:
            ctx.append(f"department={self.department}")
        if self.doctor_name:
            ctx.append(f"doctor={self.doctor_name}")
        if self.validated_date or self.requested_date:
            ctx.append(f"date={self.validated_date or self.requested_date}")
        if self.requested_time:
            ctx.append(f"time={self.requested_time}")
        if self.booking_status != "DRAFT":
            ctx.append(f"booking_status={self.booking_status}")
        if self.booking_reference:
            ctx.append(f"booking_ref={self.booking_reference}")
        if self.pending_question:
            ctx.append(f"pending_question={self.pending_question}")
        if ctx:
            parts.append("Preserved call context: " + ", ".join(ctx) + ".")
        return " ".join(parts)

    def observe_user_utterance(self, text: str) -> TurnAssessment:
        clean = text.strip()
        if not clean:
            return TurnAssessment("ACK_ONLY", 2200, "empty_utterance", False)
        self.user_turn_count += 1
        self.current_customer_turn_id += 1
        self.last_customer_utterance = clean
        self.update_language_from_text(clean, is_final=True)

        assessment = analyze_turn_completeness(
            clean,
            active_language=self.active_language,
            pending_question=self.pending_question,
        )
        self.last_turn_assessment = asdict(assessment)

        if assessment.status == "TERMINATION":
            self.termination_requested = True
            self.customer_intent = "END_CALL"
            self.silence_state = "TERMINATED"
            self.transition("CALL_ENDING")
            return assessment

        if assessment.status == "WAIT_REQUEST":
            self.silence_state = "WAITING_CALLER"
            self.transition("WAITING_FOR_CUSTOMER")
        elif assessment.status in {"HESITATION", "ACK_ONLY"}:
            self.silence_state = "THINKING"
            self.transition("CUSTOMER_THINKING")
        elif assessment.status == "INCOMPLETE":
            self.silence_state = "PAUSED"
            self.transition("CUSTOMER_PAUSED")
        else:
            self.silence_state = "IDLE"
            self.transition("PROCESSING")

        low = clean.lower()
        if "appointment" in low or "book" in low:
            self.customer_intent = "BOOK_APPOINTMENT"
        elif "cancel" in low:
            self.customer_intent = "CANCEL_BOOKING"
        elif "doctor" in low:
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
        return assessment

    def observe_assistant_text(self, text: str) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        leaks = detect_language_leakage(clean, self.active_language)
        if leaks:
            self.language_leakage_events.append(
                {
                    "turn_id": self.current_customer_turn_id,
                    "active_language": self.active_language,
                    "tags": leaks,
                    "sample": clean[:120],
                }
            )
        rep = detect_repeated_ack(clean, self.last_audible_agent_response)
        if rep:
            self.repeated_ack_events.append(
                {
                    "turn_id": self.current_customer_turn_id,
                    "active_language": self.active_language,
                    "ack": rep,
                }
            )
        # Track what question Sravani just asked so short replies ("Anirudh") resolve cleanly
        low = clean.lower()
        if any(k in low for k in ("name", "peru", "naam", "peyar")):
            self.pending_question = "patient_name"
        elif any(k in low for k in ("time", "samay", "mani", "slot")):
            self.pending_question = "time"
        elif any(k in low for k in ("date", "tareekh", "ennikki", "roju")):
            self.pending_question = "date"
        elif any(k in low for k in ("doctor", "daaktar", "டாக்டர்", "डॉक्टर")):
            self.pending_question = "doctor"
        elif any(k in low for k in ("confirm", "sure", "okay")):
            self.pending_question = "confirmation"
        else:
            self.pending_question = None

    def observe_tool(self, name: str, args: dict, result: dict) -> None:
        if name not in self.tool_facts_verified:
            self.tool_facts_verified.append(name)
        if not isinstance(result, dict):
            return

        if name == "search_doctors" and result.get("count", 0) >= 1:
            docs = result.get("doctors") or []
            if args.get("department"):
                self.department = str(args["department"])
            elif docs and len({d.get("department") for d in docs if d.get("department")}) == 1:
                self.department = docs[0].get("department")
            if result.get("count") == 1 and docs:
                doc = docs[0]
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
                new_slot = b.get("slot_id") or self.slot_id
                if new_slot != self.confirmation_requested_for_slot:
                    self.confirmation_requested_for_slot = new_slot
                    self.pending_confirmation_id = f"CONF-{self.current_customer_turn_id}-{new_slot}"
                    self.confirmation_prompted_in_turn = False
                self.patient_name = b.get("patient_name") or self.patient_name
                self.doctor_id = b.get("doctor_id") or self.doctor_id
                self.doctor_name = b.get("doctor_name") or self.doctor_name
                self.department = b.get("department") or self.department
                self.validated_date = b.get("date") or self.validated_date
                self.requested_time = b.get("time") or self.requested_time
                self.slot_id = new_slot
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
            self.transition("CALL_ENDING")

    def record_interruption(self, discarded_text: str = "") -> None:
        self.interruption_count += 1
        self.transition("INTERRUPTED")
        if discarded_text.strip():
            self.unheard_segments_discarded += 1

    def snapshot(self) -> dict:
        return asdict(self)
