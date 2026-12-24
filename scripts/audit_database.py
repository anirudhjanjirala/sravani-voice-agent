"""Generate docs/DATABASE_AUDIT.md from data/hospital.json (never invents missing values)."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOSPITAL_PATH = ROOT / "data" / "hospital.json"
OUT_PATH = ROOT / "docs" / "DATABASE_AUDIT.md"


def main() -> int:
    d = json.loads(HOSPITAL_PATH.read_text(encoding="utf-8"))
    info = d.get("1_hospital_information", {})
    depts = d.get("2_departments", [])
    docs = d.get("3_doctors", [])
    timings = d.get("4_operational_timings", {})
    services = d.get("5_services_and_facilities", [])
    routing = d.get("6_patient_enquiry_routing", {}).get("routes", [])

    missing_inperson_fee = [x["name"] for x in docs if x.get("in_person_consultation_fee") is None]
    missing_online_fee = [x["name"] for x in docs if x.get("online_consultation_fee") is None]
    missing_schedule = [x["name"] for x in docs if not x.get("opd_schedule")]
    unverified_docs = [
        x["name"]
        for x in docs
        if "verif" in str(x.get("branch_verification", "")).lower() or not x.get("branch_verification")
    ]
    missing_spec = [x["name"] for x in docs if not x.get("specialization")]
    missing_branch = [x["name"] for x in docs if not x.get("branch")]
    depts_unverified = sum(1 for x in depts if x.get("branch_confirmation_required"))
    svcs_missing_fee = sum(1 for x in services if x.get("fee_inr") is None)
    svcs_unverified_branch = sum(1 for x in services if x.get("branch_availability_confirmation_required"))

    info_present = sum(1 for v in info.values() if v is not None)
    doctors_reported = info.get("doctors_reported") or len(docs)

    def pct(part: int, total: int) -> str:
        return f"{round(100 * part / max(1, total), 1)}%"

    lines = [
        "# Yashoda Hospitals Secunderabad — Database Completeness Audit",
        "",
        "- **Source file:** `data/hospital.json` (from `yashoda_secunderabad_updated.json`)",
        f"- **Checked date:** `{info.get('checked_date')}`",
        f"- **Provenance URL:** {info.get('source')}",
        f"- **Coverage note:** {info.get('coverage_note')}",
        "",
        "## Summary Counts",
        "",
        "| Metric | Count | Total | % |",
        "| :--- | :---: | :---: | :---: |",
        f"| Hospital info fields present (non-null) | {info_present} | {len(info)} | {pct(info_present, len(info))} |",
        f"| Departments requiring branch confirmation | {depts_unverified} | {len(depts)} | {pct(depts_unverified, len(depts))} pending |",
        f"| **Total doctors listed** | **{len(docs)}** | *(reported: {doctors_reported})* | {pct(len(docs), doctors_reported)} of reported roster |",
        f"| Doctors with **missing in-person fee** | **{len(missing_inperson_fee)}** | {len(docs)} | {pct(len(missing_inperson_fee), len(docs))} missing |",
        f"| Doctors with **missing online fee** | **{len(missing_online_fee)}** | {len(docs)} | {pct(len(missing_online_fee), len(docs))} missing |",
        f"| Doctors with **missing OPD schedule** | **{len(missing_schedule)}** | {len(docs)} | {pct(len(missing_schedule), len(docs))} missing |",
        f"| **Unverified doctors** (branch verification pending) | **{len(unverified_docs)}** | {len(docs)} | {pct(len(unverified_docs), len(docs))} pending |",
        f"| Doctors with **missing specialization** | {len(missing_spec)} | {len(docs)} | {pct(len(missing_spec), len(docs))} missing |",
        f"| Doctors with **missing branch** | {len(missing_branch)} | {len(docs)} | {pct(len(missing_branch), len(docs))} missing |",
        f"| Services/diagnostic tests with **missing `fee_inr`** | **{svcs_missing_fee}** | {len(services)} | {pct(svcs_missing_fee, len(services))} missing |",
        f"| Services needing branch confirmation | {svcs_unverified_branch} | {len(services)} | {pct(svcs_unverified_branch, len(services))} pending |",
        f"| Pharmacy hours present | {'Yes' if timings.get('pharmacy_hours') else 'No (NULL)'} | 1 | — |",
        f"| Visiting hours present | {'Yes' if timings.get('visiting_hours') else 'No (NULL)'} | 1 | — |",
        f"| Enquiry routing entries | {len(routing)} | {len(routing)} | — |",
        "",
        "## Missing Data Policy (Enforced in Code)",
        "- `NULL` strictly means **information unavailable / `UNVERIFIED`**.",
        "- `NULL` does **NOT** mean confidential, prohibited, or free.",
        "- No missing fees, schedules, or availability were fabricated or assumed.",
        "- All source provenance (`source`, `checked_date`, `branch_verification`, `price_status`) is preserved untouched.",
        "",
        f"## Doctors Missing Specialization ({len(missing_spec)})",
        ", ".join(missing_spec) if missing_spec else "None",
        "",
        f"## Appointment Phone / Contact Status",
        f"- Appointments: `{info.get('appointments')}`",
        f"- Medical enquiries: `{info.get('medical_enquiries')}`",
        f"- Email: `{info.get('email')}`",
        f"- Emergency (govt): `{', '.join(timings.get('government_emergency_numbers', []))}`",
        f"- Hospital ambulance: `{timings.get('hospital_ambulance_number')}` (reverification required: `{timings.get('hospital_ambulance_number_reverification_required')}`)",
        "",
    ]

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
