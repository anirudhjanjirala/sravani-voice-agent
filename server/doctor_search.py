"""Authoritative Yashoda Hospitals Secunderabad doctor search.

Supports:
- Exact name match
- Partial name match
- Initial matching (e.g., "S Mantravadi", "A Agrawal")
- Department filtering
- Branch filtering
- Common spelling variations (e.g., mouli/mowli, sashi/shashi, agrawal/agarwal)
- Phonetic similarity WITHOUT conflating distinct names (Ramesh != Naresh)
- Ambiguous result detection so caller verifies before booking
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOSPITAL_PATH = ROOT / "data" / "hospital.json"

EMPTY_MESSAGE = "Naaku present list lo aa peru kanipinchatledhandi."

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


def _normalize_spelling(text: str) -> str:
    s = re.sub(r"\s+", " ", _clean_text(text))
    for pat, repl in _SPELLING_NORM:
        s = re.sub(pat, repl, s)
    return s.strip()


def _consonant_skeleton(token: str) -> str:
    """Strict Indian-name phonetic key that keeps first consonant intact.

    Crucially keeps leading consonant so 'ramesh' (rmsh->rms) != 'naresh' (nrsh->nrs).
    """
    t = _normalize_spelling(token)
    if not t:
        return ""
    first = t[0]
    rest = re.sub(r"[aeiouh]", "", t[1:])
    # Collapse consecutive duplicates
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


def search_doctors_authoritative(
    query: str,
    department: str = "",
    branch: str = "Secunderabad",
) -> dict:
    """Search doctors authoritatively with ranking and ambiguity detection."""
    q_raw = (query or "").strip()
    dept_filter = _clean_text(department)
    branch_filter = _clean_text(branch)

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

    scored: list[tuple[int, dict]] = []

    for doc in load_doctors():
        if branch_filter and branch_filter not in doc["_branch_clean"]:
            continue
        doc_dept_clean = doc["_dept_clean"]
        doc_spec_clean = doc["_spec_clean"]
        if dept_filter and dept_filter not in doc_dept_clean and dept_filter not in doc_spec_clean:
            continue

        name_clean = doc["_name_clean"]
        name_norm = doc["_name_norm"]
        name_tokens = doc["_name_tokens"]
        name_tokens_norm = doc["_name_tokens_norm"]
        name_skels = doc["_name_skels"]

        score = 0
        if not q_clean and dept_filter:
            score = 60
        elif q_clean == name_clean or (q_norm and q_norm == name_norm):
            score = 100
        elif q_clean and q_clean in name_clean:
            score = 90
        elif q_norm_nospace and q_norm_nospace in name_norm.replace(" ", ""):
            score = 88
        elif q_clean and (q_clean in doc_dept_clean or q_clean in doc_spec_clean):
            score = 75
        elif q_tokens:
            # Initial + token matching (e.g. "c mouli", "s mantravadi")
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
                # Strict phonetic skeleton match (distinguishes Ramesh vs Naresh)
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

    # Ambiguous when multiple doctors match and top score is not a unique exact match
    is_ambiguous = len(top) > 1 and (len(scored) > 1 and scored[0][0] < 100 and scored[1][0] >= scored[0][0] - 10)
    return {
        "count": len(scored),
        "doctors": top,
        "ambiguous": is_ambiguous,
        "experience_note": "Experience years are NOT in this database. State exact doctor count accurately; never guess who has more experience.",
        "fee_note": "If fee or opd_schedule is null, say fee/timing is not yet updated in this database.",
    }
