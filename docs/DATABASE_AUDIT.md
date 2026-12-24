# Yashoda Hospitals Secunderabad — Database Completeness Audit

- **Source file:** `data/hospital.json` (from `yashoda_secunderabad_updated.json`)
- **Checked date:** `2026-12-24`
- **Provenance URL:** https://www.yashodahospitals.com/locations/secunderabad/
- **Coverage note:** Partial roster; unverified entries and missing fees require hospital confirmation.

## Summary Counts

| Metric | Count | Total | % |
| :--- | :---: | :---: | :---: |
| Hospital info fields present (non-null) | 13 | 13 | 100.0% |
| Departments requiring branch confirmation | 53 | 53 | 100.0% pending |
| **Total doctors listed** | **67** | *(reported: 230)* | 29.1% of reported roster |
| Doctors with **missing in-person fee** | **67** | 67 | 100.0% missing |
| Doctors with **missing online fee** | **58** | 67 | 86.6% missing |
| Doctors with **missing OPD schedule** | **67** | 67 | 100.0% missing |
| **Unverified doctors** (branch verification pending) | **58** | 67 | 86.6% pending |
| Doctors with **missing specialization** | 0 | 67 | 0.0% missing |
| Doctors with **missing branch** | 0 | 67 | 0.0% missing |
| Services/diagnostic tests with **missing `fee_inr`** | **182** | 200 | 91.0% missing |
| Services needing branch confirmation | 38 | 200 | 19.0% pending |
| Pharmacy hours present | No (NULL) | 1 | — |
| Visiting hours present | No (NULL) | 1 | — |
| Enquiry routing entries | 24 | 24 | — |

## Missing Data Policy (Enforced in Code)
- `NULL` strictly means **information unavailable / `UNVERIFIED`**.
- `NULL` does **NOT** mean confidential, prohibited, or free.
- No missing fees, schedules, or availability were fabricated or assumed.
- All source provenance (`source`, `checked_date`, `branch_verification`, `price_status`) is preserved untouched.

## Doctors Missing Specialization (0)
None

## Appointment Phone / Contact Status
- Appointments: `04067232348`
- Medical enquiries: `08065906165`
- Email: `query@yashodamail.com`
- Emergency (govt): `108, 112`
- Hospital ambulance: `105910` (reverification required: `True`)
