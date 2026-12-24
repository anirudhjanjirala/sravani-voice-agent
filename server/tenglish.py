"""Lightweight Telugu Unicode -> readable Roman Tenglish transliterator.

Used purely for displaying & logging live transcripts in Tenglish when
Gemini's audio transcription outputs Telugu Unicode script.
Zero external dependencies, <0.1 ms per line.
"""

from __future__ import annotations

import re

# Independent vowels
_VOWELS = {
    "అ": "a", "ఆ": "aa", "ఇ": "i", "ఈ": "ee", "ఉ": "u", "ఊ": "oo",
    "ఋ": "ru", "ఎ": "e", "ఏ": "e", "ఐ": "ai", "ఒ": "o", "ఓ": "o", "ఔ": "au",
}

# Vowel matras (dependent signs)
_MATRAS = {
    "ా": "aa", "ి": "i", "ీ": "ee", "ు": "u", "ూ": "oo",
    "ృ": "ru", "ె": "e", "ే": "e", "ై": "ai", "ొ": "o", "ో": "o", "ౌ": "au",
}

# Consonants (inherent 'a' handled below)
_CONSONANTS = {
    "క": "k", "ఖ": "kh", "గ": "g", "ఘ": "gh", "ఙ": "ng",
    "చ": "ch", "ఛ": "chh", "జ": "j", "ఝ": "jh", "ఞ": "ny",
    "ట": "t", "ఠ": "th", "డ": "d", "ఢ": "dh", "ణ": "n",
    "త": "t", "థ": "th", "ద": "d", "ధ": "dh", "న": "n",
    "ప": "p", "ఫ": "ph", "బ": "b", "భ": "bh", "మ": "m",
    "య": "y", "ర": "r", "ఱ": "r", "ల": "l", "ళ": "l",
    "వ": "v", "శ": "sh", "ష": "sh", "స": "s", "హ": "h",
}

_VIRAMA = "్"
_ANUSVARA = "ం"
_VISARGA = "ః"
_CANDRABINDU = "ఁ"

# Common hospital/telecaller Telugu-script words mapped to natural Tenglish spelling
_WORD_FIXES = {
    "yashod": "Yashoda",
    "yashoda": "Yashoda",
    "yashodaa": "Yashoda",
    "haaspital": "hospital",
    "haaspitals": "Hospitals",
    "haaspitalllo": "hospital lo",
    "haaspitallo": "hospital lo",
    "sikindraabaad": "Secunderabad",
    "sikindrabaad": "Secunderabad",
    "sikindaraabaad": "Secunderabad",
    "haidaraabaad": "Hyderabad",
    "halo": "Hello",
    "sraavani": "Sravani",
    "sraavanini": "Sravanini",
    "shraavanini": "Sravanini",
    "shraavani": "Sravani",
    "sravanini": "Sravanini",
    "apaayintment": "appointment",
    "apaayintments": "appointments",
    "taimings": "timings",
    "daaktar": "doctor",
    "daaktars": "doctors",
    "dipaartment": "department",
    "kaardiyolajee": "Cardiology",
    "kaardiyaalajee": "Cardiology",
    "kaardiyaalajeelo": "Cardiology lo",
    "jenaral": "General",
    "medisin": "Medicine",
    "pideeyaatriks": "Pediatrics",
    "aarto": "Ortho",
    "aartopediks": "Orthopaedics",
    "gainakaalajee": "Gynaecology",
    "yooraalajee": "Urology",
    "nyooraalajee": "Neurology",
    "nephraalajee": "Nephrology",
    "aankaalajee": "Oncology",
    "help": "help",
    "helpu": "help",
    "lainlo": "line lo",
    "lain": "line",
    "nunchi": "nunchi",
    "fij": "fee",
    "fiju": "fee",
    "feeju": "fee",
    "pheeju": "fee",
    "phee": "fee",
    "roopaayalu": "rupees",
    "speshaalitee": "Speciality",
    "maltee": "Multi",
    "speshaalitees": "specialities",
    "thaanks": "thanks",
    "theeyank": "thank",
    "thaank": "thank",
    "ok": "okay",
    "oke": "okay",
    "saree": "sare",
    "sori": "sorry",
    "saaree": "sorry",
    "buk": "book",
    "buking": "booking",
    "kyaansil": "cancel",
    "kanpharm": "confirm",
    "kanfarm": "confirm",
    "chek": "check",
    "marning": "morning",
    "eevening": "evening",
    "sande": "Sunday",
    "mande": "Monday",
    "saatarde": "Saturday",
    "aap": "OP",
    "op": "OP",
    "opee": "OP",
    "van": "one",
    "too": "two",
    "kaal": "call",
    "tek": "take",
    "ker": "care",
    "pleej": "please",
    "plij": "please",
    "desk": "desk",
    "desku": "desk",
    "nambar": "number",
    "nambaru": "number",
    "adras": "address",
    "ripharens": "reference",
    "aidi": "ID",
    "aidee": "ID",
    "peshent": "patient",
    "tanikhee": "check",
    "disembar": "December",
    "disembaru": "December",
    "khaaleegaa": "khaaleega",
    "tappakundaa": "tappakunda",
    "khachchitangaa": "khachchitanga",
    "siddhan": "ready",
    "taim": "time",
    "taimu": "time",
    "det": "date",
    "detu": "date",
}

_TELUGU_CHAR_RE = re.compile(r"[\u0C00-\u0C7F]")
_DEVANAGARI_CHAR_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_CHAR_RE = re.compile(r"[\u0B80-\u0BFF]")
_WORD_RE = re.compile(r"[A-Za-z]+")

_DEV_VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au",
}
_DEV_MATRAS = {
    "ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo",
    "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "e",
}
_DEV_CONSONANTS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh",
    "ष": "sh", "स": "s", "ह": "h", "ड़": "r", "ढ़": "rh",
    "क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z", "फ़": "f",
}

_TAM_VOWELS = {
    "அ": "a", "ஆ": "aa", "இ": "i", "ஈ": "ee", "உ": "u", "ஊ": "oo",
    "எ": "e", "ஏ": "e", "ஐ": "ai", "ஒ": "o", "ஓ": "o", "ஔ": "au",
}
_TAM_MATRAS = {
    "ா": "aa", "ி": "i", "ீ": "ee", "ு": "u", "ூ": "oo",
    "ெ": "e", "ே": "e", "ை": "ai", "ொ": "o", "ோ": "o", "ௌ": "au",
}
_TAM_CONSONANTS = {
    "க": "k", "ங": "ng", "ச": "ch", "ஞ": "ny", "ட": "t", "ண": "n",
    "த": "th", "ந": "n", "ன": "n", "ப": "p", "ம": "m", "ய": "y",
    "ர": "r", "ற": "r", "ல": "l", "ள": "l", "ழ": "zh", "வ": "v",
    "ஜ": "j", "ஷ": "sh", "ஸ": "s", "ஹ": "h",
}


def _transliterate_indic(text: str, script_re: re.Pattern[str], vowels: dict, matras: dict, cons: dict, virama: str, anusvara: str = "", visarga: str = "") -> str:
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch in vowels:
            out.append(vowels[ch])
            i += 1
        elif ch in cons:
            c = cons[ch]
            nxt = text[i + 1] if i + 1 < n else ""
            if nxt == "\u093c":  # Devanagari nukta
                nxt = text[i + 2] if i + 2 < n else ""
                i += 1
            if nxt == virama:
                out.append(c)
                i += 2
            elif nxt in matras:
                out.append(c + matras[nxt])
                i += 2
            else:
                is_end = (nxt == "" or not script_re.match(nxt))
                out.append(c if is_end else c + "a")
                i += 1
        elif anusvara and ch == anusvara:
            out.append("n")
            i += 1
        elif visarga and ch == visarga:
            out.append("h")
            i += 1
        elif ch in matras:
            out.append(matras[ch])
            i += 1
        elif ch == virama or ch in ("\u200c", "\u200d", "\u093c", "\u0964"):
            out.append("." if ch == "\u0964" else "")
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def to_roman_display(text: str) -> str:
    """Convert Telugu / Devanagari / Tamil Unicode into readable Tenglish / Hinglish / Tanglish."""
    if not text:
        return text
    res = telugu_to_tenglish(text)
    if _DEVANAGARI_CHAR_RE.search(res):
        res = _transliterate_indic(res, _DEVANAGARI_CHAR_RE, _DEV_VOWELS, _DEV_MATRAS, _DEV_CONSONANTS, "्", "ं", "ः")
        res = res.replace("ँ", "n")
    if _TAMIL_CHAR_RE.search(res):
        res = _transliterate_indic(res, _TAMIL_CHAR_RE, _TAM_VOWELS, _TAM_MATRAS, _TAM_CONSONANTS, "்")
    return re.sub(r"\s+", " ", res).strip()


def telugu_to_tenglish(text: str) -> str:
    """Convert any Telugu Unicode characters in `text` to readable Roman Tenglish."""
    if not text or not _TELUGU_CHAR_RE.search(text):
        return text

    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch in _VOWELS:
            out.append(_VOWELS[ch])
            i += 1
        elif ch in _CONSONANTS:
            cons = _CONSONANTS[ch]
            nxt = text[i + 1] if i + 1 < n else ""
            if nxt == _VIRAMA:
                out.append(cons)
                i += 2
            elif nxt in _MATRAS:
                out.append(cons + _MATRAS[nxt])
                i += 2
            else:
                # Drop trailing schwa at end of word for more natural Tenglish
                if nxt == "" or not _TELUGU_CHAR_RE.match(nxt) or nxt in (_ANUSVARA, _VISARGA, _CANDRABINDU):
                    out.append(cons + "a" if nxt in (_ANUSVARA, _VISARGA, _CANDRABINDU) else cons)
                else:
                    out.append(cons + "a")
                i += 1
        elif ch == _ANUSVARA or ch == _CANDRABINDU:
            nxt = text[i + 1] if i + 1 < n else ""
            out.append("m" if nxt in ("ప", "ఫ", "బ", "భ", "మ") else "n")
            i += 1
        elif ch == _VISARGA:
            out.append("h")
            i += 1
        elif ch in _MATRAS:
            out.append(_MATRAS[ch])
            i += 1
        elif ch == _VIRAMA or ch in ("\u200c", "\u200d"):
            i += 1
        else:
            out.append(ch)
            i += 1

    roman = "".join(out)

    # Apply natural spelling fixes for common English loanwords
    def _fix_word(m: re.Match) -> str:
        w = m.group(0)
        return _WORD_FIXES.get(w.lower(), w)

    roman = _WORD_RE.sub(_fix_word, roman)
    # Collapse awkward double 'aa' at word end
    roman = re.sub(r"\baa\b", "aa", roman)
    roman = re.sub(r"\s+", " ", roman).strip()
    return roman
