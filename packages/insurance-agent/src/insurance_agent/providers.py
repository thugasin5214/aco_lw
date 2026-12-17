"""Verified public entry points; no claim that a live adapter is implemented."""

PROVIDERS = [
    {
        "id": "rates-ca",
        "name": "RATESDOTCA",
        "region": "CA-ON",
        "url": "https://rates.ca/insurance-quotes/auto/ontario",
        "mode": "browser_handoff",
        "automation": "not_connected",
        "verified_on": "2026-12-16",
    },
    {
        "id": "ratehub",
        "name": "Ratehub",
        "region": "CA-ON",
        "url": "https://www.ratehub.ca/insurance/car/ontario",
        "mode": "browser_handoff",
        "automation": "not_connected",
        "verified_on": "2026-12-16",
    },
]


def plan(case):
    p = case.profile
    missing = []
    for field, value in [
        ("postal_code", p.postal_code),
        ("applicant", p.applicant),
        ("drivers", p.drivers),
        ("vehicles", p.vehicles),
        ("home", p.home),
    ]:
        if not value:
            missing.append(field)
    return {
        "profile_revision": p.revision(),
        "missing_sections": missing,
        "state": "missing_information" if missing else "ready_for_browser_handoff",
        "providers": PROVIDERS,
        "note": "Provider forms may require additional facts. No data has been sent.",
    }
