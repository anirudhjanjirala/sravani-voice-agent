"""Authoritative Yashoda Hospitals Secunderabad doctor search.

Supports:
- Exact name match
- Partial name match
- Initial matching (e.g., "S Mantravadi", "A Agrawal")
- Department filtering & British/US spelling normalization (Paediatrics/Pediatrics, Orthopaedics/Orthopedics)
- Rich symptom & specialty aliases (skin, rashes, fracture, broken arm, heart, fever, lungs, etc.)
- Generic/symptom queries paired with a department (never returns fake NOT_FOUND on valid dept!)
- Unknown specific doctor names still return count=0 (NOT_FOUND)
- Branch normalization ("Yashoda Secunderabad" / "Secunderabad branch" -> "secunderabad")
- Phonetic similarity WITHOUT conflating distinct names (Ramesh != Naresh)
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOSPITAL_PATH = ROOT / "data" / "hospital.json"

EMPTY_MESSAGE = "Naaku present list lo aa peru kanipinchatledhandi."

# Generic non-name words often passed by LLMs when listing doctors in a department
_GENERIC_QUERY_WORDS = {
    "all", "any", "list", "doctor", "doctors", "dr", "available", "best", "top", "better",
    "good", "recommend", "specialist", "specialists", "department", "dept", "consultation",
    "appointment", "show", "find", "get", "search", "hospital", "yashoda", "secunderabad",
    "branch", "general", "physician", "issue", "issues", "problem", "problems", "related",
    "treatment", "check", "for", "with", "me", "and", "or", "in", "the", "a", "an",
    # Common symptom words so e.g. query="fracture hand" + department="Orthopaedics" matches all 3
    "fracture", "broken", "hand", "arm", "leg", "knee", "back", "neck", "shoulder", "pain",
    "sprain", "injury", "accident", "rash", "rashes", "itch", "itching", "allergy", "hair",
    "fever", "cold", "cough", "weakness", "headache", "migraine", "dizzy", "breathing",
    "chest", "stomach", "acidity", "vomiting", "sugar", "bp", "thyroid", "stress", "anxiety",
}

# Symptom / specialty alias -> department substring matching hospital.json exactly
_DEPT_ALIASES = {
    "skin": "dermatology",
    "rash": "dermatology",
    "rashes": "dermatology",
    "itch": "dermatology",
    "allergy": "dermatology",
    "derma": "dermatology",
    "dermatologist": "dermatology",
    "dermatology": "dermatology",
    "heart": "cardiology",
    "cardiac": "cardiology",
    "cardio": "cardiology",
    "cardiologist": "cardiology",
    "cardiology": "cardiology",
    "bone": "orthopaedics",
    "bones": "orthopaedics",
    "fracture": "orthopaedics",
    "broken": "orthopaedics",
    "joint": "orthopaedics",
    "knee": "orthopaedics",
    "ortho": "orthopaedics",
    "orthopedic": "orthopaedics",
    "orthopedics": "orthopaedics",
    "orthopaedic": "orthopaedics",
    "orthopaedics": "orthopaedics",
    "brain": "neurology",
    "nerve": "neurology",
    "headache": "neurology",
    "migraine": "neurology",
    "neuro": "neurology",
    "neurologist": "neurology",
    "neurology": "neurology",
    "neurosurgery": "neurosurgery",
    "kidney": "nephrology",
    "renal": "nephrology",
    "nephro": "nephrology",
    "nephrologist": "nephrology",
    "nephrology": "nephrology",
    "urine": "urology",
    "uro": "urology",
    "urologist": "urology",
    "urology": "urology",
    "stomach": "gastroenterology",
    "liver": "gastroenterology",
    "gastro": "gastroenterology",
    "gastroenterologist": "gastroenterology",
    "gastroenterology": "gastroenterology",
    "cancer": "oncology",
    "onco": "oncology",
    "oncologist": "oncology",
    "oncology": "oncology",
    "child": "paediatrics",
    "children": "paediatrics",
    "kids": "paediatrics",
    "baby": "paediatrics",
    "pediatrician": "paediatrics",
    "pediatrics": "paediatrics",
    "paediatrician": "paediatrics",
    "paediatrics": "paediatrics",
    "ent": "ent",
    "ear": "ent",
    "nose": "ent",
    "throat": "ent",
    "eye": "ophthalmology",
    "ophthalmologist": "ophthalmology",
    "ophthalmology": "ophthalmology",
    "lung": "pulmonology",
    "lungs": "pulmonology",
    "pulmo": "pulmonology",
    "pulmonologist": "pulmonology",
    "pulmonology": "pulmonology",
    "gynec": "gynaecology",
    "gynecologist": "gynaecology",
    "gynecology": "gynaecology",
    "gynaecologist": "gynaecology",
    "gynaecology": "gynaecology",
    "pregnancy": "gynaecology",
    "obstetrics": "gynaecology",
    "fever": "general medicine",
    "general": "general medicine",
    "physician": "general medicine",
    "medicine": "general medicine",
    "psychiatry": "psychiatry",
    "psychiatrist": "psychiatry",
    "psychology": "psychology",
    "psychologist": "psychology",
    "physio": "physiotherapy",
    "physiotherapy": "physiotherapy",
    "spine": "spine surgery",
    "rheumatology": "rheumatology",
    "plastic": "plastic surgery",
    "vascular": "vascular surgery",
}

_SPELLING_NORM = [
    (r"ph", "f"),
    (r"sh", "s"),
    (r"ow", "ou"),
    (r"ee", "i"),
    (r"oo", "u"),
    (r"aa", "a"),
    (r"y", "i"),
    (r"w", "v"),
    (r"agrawal", "agarwal"),
    (r"agarwal", "agarwal"),
    (r"chandramouli", "chandramouli"),
    (r"dr\.?\s*", ""),
]


def _clean_text(text: str) -> str:
    return re.sub(r"[^a-z0-9\s]", " ", (text or "").lower()).strip()


def _normalize_branch(branch: str) -> str:
    b = _clean_text(branch)
    b = re.sub(r"\b(?:yashoda|hospitals?|branch|hyderabad|telangana|in|at)\b", " ", b)
    return re.sub(r"\s+", " ", b).strip()


def _resolve_dept_alias(text: str) -> str:
    cleaned = _clean_text(text)
    if not cleaned:
        return ""
    if cleaned in _DEPT_ALIASES:
        return _DEPT_ALIASES[cleaned]
    for tok in cleaned.split():
        if tok in _DEPT_ALIASES:
            return _DEPT_ALIASES[tok]
    return cleaned


def _normalize_spelling(text: str) -> str:
    s = re.sub(r"\s+", " ", _clean_text(text))
    for pat, repl in _SPELLING_NORM:
        s = re.sub(pat, repl, s)
    return s.strip()


def _consonant_skeleton(token: str) -> str:
    """Strict Indian-name phonetic key keeping first consonant intact (Ramesh != Naresh)."""
    t = _normalize_spelling(token)
    if not t:
        return ""
    first = t[0]
    rest = re.sub(r"[aeiouh]", "", t[1:])
    skel = first + rest
    return re.sub(r"(.)\1+", r"\1", skel)


def _doctor_id(name: str, branch: str, department: str) -> str:
    raw = f"{branch}|{department}|{name}".lower().encode("utf-8")
    return "DOC-" + hashlib.sha1(raw).hexdigest()[:6].upper()


_DOCTOR_CACHE: dict = {"mtime": None, "doctors": []}


def load_doctors() -> list[dict]:
    """Load and cache doctors in memory (invalidates only if hospital.json changes)."""
    mtime = HOSPITAL_PATH.stat().st_mtime
    if _DOCTOR_CACHE["mtime"] == mtime and _DOCTOR_CACHE["doctors"]:
        return _DOCTOR_CACHE["doctors"]

    data = json.loads(HOSPITAL_PATH.read_text(encoding="utf-8"))
    out: list[dict] = []
    for doc in data.get("3_doctors", []):
        name = str(doc.get("name", "")).strip()
        dept = str(doc.get("department", "")).strip()
        branch = str(doc.get("branch", "Secunderabad")).strip()
        spec = doc.get("specialization")
        name_clean = re.sub(r"^dr\s+", "", _clean_text(name))
        name_tokens = [t for t in name_clean.split() if t]
        out.append(
            {
                "doctor_id": _doctor_id(name, branch, dept),
                "name": name,
                "department": dept,
                "specialization": spec,
                "branch": branch,
                "currency": doc.get("currency", "INR"),
                "in_person_consultation_fee": doc.get("in_person_consultation_fee"),
                "online_consultation_fee": doc.get("online_consultation_fee"),
                "fee_source": doc.get("fee_source"),
                "opd_schedule": doc.get("opd_schedule"),
                "verification_note": doc.get("branch_verification"),
                "_name_clean": name_clean,
                "_name_norm": _normalize_spelling(name_clean),
                "_name_tokens": name_tokens,
                "_name_tokens_norm": [_normalize_spelling(t) for t in name_tokens],
                "_name_skels": [_consonant_skeleton(t) for t in name_tokens],
                "_dept_clean": _clean_text(dept),
                "_spec_clean": _clean_text(str(spec or "")),
                "_branch_clean": _clean_text(branch),
            }
        )
    _DOCTOR_CACHE["mtime"] = mtime
    _DOCTOR_CACHE["doctors"] = out
    return out


def _public_doc(doc: dict) -> dict:
    return {k: v for k, v in doc.items() if not k.startswith("_")}


def _is_generic_or_dept_query(q_tokens: list[str], dept_alias: str) -> bool:
    if not q_tokens:
        return True
    meaningful = [t for t in q_tokens if t not in _GENERIC_QUERY_WORDS]
    if not meaningful:
        return True
    return all(t in _DEPT_ALIASES or (dept_alias and t in dept_alias) for t in meaningful)


def search_doctors_authoritative(
    query: str,
    department: str = "",
    branch: str = "Secunderabad",
) -> dict:
    """Search doctors authoritatively with ranking, alias handling, and ambiguity detection."""
    q_raw = (query or "").strip()
    dept_filter = _resolve_dept_alias(department)
    branch_filter = _normalize_branch(branch)

    if not q_raw and not dept_filter:
        return {
            "count": 0,
            "doctors": [],
            "ambiguous": False,
            "message": EMPTY_MESSAGE,
        }

    q_clean = re.sub(r"^dr\s+", "", _clean_text(q_raw))
    q_norm = _normalize_spelling(q_clean)
    q_norm_nospace = q_norm.replace(" ", "")
    q_tokens = [t for t in q_clean.split() if t]
    q_tokens_norm = [_normalize_spelling(t) for t in q_tokens]
    q_skels = [_consonant_skeleton(t) for t in q_tokens if len(t) >= 3]
    q_dept_alias = _resolve_dept_alias(q_clean)
    generic_or_dept = _is_generic_or_dept_query(q_tokens, dept_filter)

    effective_dept = dept_filter
    if not effective_dept and generic_or_dept and q_dept_alias in _DEPT_ALIASES.values():
        effective_dept = q_dept_alias

    scored: list[tuple[int, dict]] = []

    for doc in load_doctors():
        if branch_filter and branch_filter not in doc["_branch_clean"]:
            continue
        doc_dept_clean = doc["_dept_clean"]
        doc_spec_clean = doc["_spec_clean"]
        if effective_dept and effective_dept not in doc_dept_clean and effective_dept not in doc_spec_clean:
            continue

        name_clean = doc["_name_clean"]
        name_norm = doc["_name_norm"]
        name_tokens = doc["_name_tokens"]
        name_tokens_norm = doc["_name_tokens_norm"]
        name_skels = doc["_name_skels"]

        score = 0
        if (not q_clean or generic_or_dept) and effective_dept:
            score = 65
        elif q_clean == name_clean or (q_norm and q_norm == name_norm):
            score = 100
        elif q_clean and q_clean in name_clean:
            score = 90
        elif q_norm_nospace and q_norm_nospace in name_norm.replace(" ", ""):
            score = 88
        elif q_clean and (q_clean in doc_dept_clean or q_clean in doc_spec_clean or (q_dept_alias and q_dept_alias in doc_dept_clean)):
            score = 75
        elif q_tokens:
            matched_tokens = 0
            for qt, qtn in zip(q_tokens, q_tokens_norm):
                if any(nt == qt for nt in name_tokens):
                    matched_tokens += 2
                elif len(qt) == 1 and any(nt.startswith(qt) for nt in name_tokens):
                    matched_tokens += 1
                elif len(qt) >= 3 and any(qt in nt or qtn in ntn for nt, ntn in zip(name_tokens, name_tokens_norm)):
                    matched_tokens += 2
            if matched_tokens >= max(2, len(q_tokens)):
                score = 70 + min(15, matched_tokens * 3)
            elif q_skels:
                exact_skel_hits = sum(
                    1 for qs in q_skels if any(ns == qs and len(ns) >= 3 for ns in name_skels)
                )
                if exact_skel_hits == len(q_skels) and exact_skel_hits > 0:
                    score = 62

        if score > 0:
            scored.append((score, doc))

    scored.sort(key=lambda item: (-item[0], item[1]["name"]))
    top = [_public_doc(doc) for _, doc in scored[:8]]

    if not top:
        return {
            "count": 0,
            "doctors": [],
            "ambiguous": False,
            "message": EMPTY_MESSAGE,
            "verification_note": "Partial roster; unverified entries require confirmation with appointment desk.",
        }

    is_ambiguous = len(top) > 1 and (len(scored) > 1 and scored[0][0] < 100 and scored[1][0] >= scored[0][0] - 10)
    return {
        "count": len(scored),
        "doctors": top,
        "ambiguous": is_ambiguous,
        "exact_count_note": f"State ALL {len(top)} matching doctors accurately when listing them.",
        "experience_note": "Experience years are NOT in this database. State exact doctor count accurately; never guess who has more experience.",
        "fee_note": "If fee or opd_schedule is null, say fee/timing is not yet updated in this database.",
    }
