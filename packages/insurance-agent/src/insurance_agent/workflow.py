"""Provider discovery/quoting workflow with an explicitly synthetic test adapter."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Protocol

from .compare import compare
from .models import CaseInput, Quote


class ProviderAdapter(Protocol):
    def discover(self, case: CaseInput) -> list[dict]: ...
    def quote(self, provider: dict, case: CaseInput) -> list[Quote]: ...


class FakeAdapter:
    """Synthetic insurers, never an estimate of actual Ontario premiums."""

    def discover(self, case):
        return [
            {"id": "fake-maple", "name": "Maple (FAKE)", "prices": [1800, 1200, 2800]},
            {"id": "fake-cedar", "name": "Cedar (FAKE)", "prices": [2100, 800, 2700]},
            {"id": "fake-budget", "name": "Budget (FAKE)", "prices": [1000, 700, 1600]},
            {"id": "fake-offline", "name": "Offline (FAKE)", "prices": []},
        ]

    def quote(self, provider, case):
        if not provider["prices"]:
            raise TimeoutError("Synthetic provider timeout")
        now = datetime.now(UTC)
        quotes = []
        for kind, price in zip(("auto", "home", "bundle"), provider["prices"]):
            auto = deepcopy(case.scenario.auto) if kind != "home" else {}
            home = deepcopy(case.scenario.home) if kind != "auto" else {}
            if provider["id"] == "fake-budget":
                if auto:
                    auto["liability_cad"] = 200000
                if home:
                    home["water_damage"] = False
            quotes.append(
                Quote(
                    id=f"{provider['id']}-{kind}",
                    provider=provider["id"],
                    insurer=provider["name"],
                    profile_revision=case.profile.revision(),
                    kind=kind,
                    status="quoted",
                    effective_date=case.profile.effective_date,
                    total_payable=price,
                    all_costs_confirmed=True,
                    standalone=kind != "bundle",
                    conditions_confirmed=True,
                    auto=auto,
                    home=home,
                    observed_at=now,
                    expires_at=now + timedelta(days=30),
                    source_url=f"https://example.invalid/{provider['id']}/{kind}",
                    evidence="FAKE: deterministic test fixture; not a real price or insurer.",
                )
            )
        return quotes


def run_workflow(case: CaseInput, adapter: ProviderAdapter, *, synthetic: bool) -> dict:
    events, collected, failures = [], [], []
    events.append({"stage": "discovery", "status": "running"})
    providers = adapter.discover(case)
    events.append({"stage": "discovery", "status": "done", "count": len(providers)})
    for provider in providers:
        events.append({"stage": "quoting", "provider": provider["id"], "status": "running"})
        try:
            quotes = adapter.quote(provider, case)
            collected.extend(quotes)
            events.append(
                {
                    "stage": "quoting",
                    "provider": provider["id"],
                    "status": "done",
                    "count": len(quotes),
                }
            )
        except (TimeoutError, ValueError) as exc:
            failures.append({"provider": provider["id"], "error": str(exc)})
            events.append({"stage": "quoting", "provider": provider["id"], "status": "failed"})
    report = compare(case, collected)
    events.append({"stage": "comparison", "status": "done"})
    return {
        "synthetic": synthetic,
        "scenario": case.scenario.model_dump(mode="json"),
        "state": "partial" if failures else "completed",
        "providers": providers,
        "failures": failures,
        "events": events,
        "quotes": [q.model_dump(mode="json") for q in collected],
        "comparison": report,
        "notice": "FAKE TEST DATA — not real quotes" if synthetic else "Collected quotes only",
    }


def demo_case() -> CaseInput:
    return CaseInput.model_validate(
        {
            "profile": {
                "effective_date": (datetime.now(UTC).date() + timedelta(days=30)).isoformat(),
                "postal_code": "K1A0B1",
                "applicant": {"name": "SYNTHETIC TEST PERSON"},
                "drivers": [{"age": 40, "licence_class": "G", "claims": []}],
                "vehicles": [{"year": 2022, "make": "Honda", "model": "Civic", "annual_km": 12000}],
                "home": {"type": "owner", "year_built": 2000, "area_sq_ft": 1800},
            },
            "scenario": {
                "auto": {
                    "liability_cad": 2000000,
                    "collision_deductible_cad": 1000,
                    "comprehensive_deductible_cad": 500,
                    "accident_benefits": {
                        "medical_rehab_attendant_care_cad": 65000,
                        "income_replacement_weekly_cad": 400,
                        "note": "SYNTHETIC TEST SCENARIO ONLY",
                    },
                },
                "home": {
                    "liability_cad": 2000000,
                    "deductible_cad": 1000,
                    "replacement_cost_cad": 600000,
                    "water_damage": True,
                },
            },
        }
    )
