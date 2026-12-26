"""Conservative comparison: only complete, identical coverage snapshots rank."""

from datetime import UTC, datetime
from itertools import product

from .models import CaseInput, Quote


def compare(case: CaseInput, quotes: list[Quote], now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    eligible, excluded = [], []
    seen = set()
    for q in quotes:
        reasons = []
        differences = {}
        if q.id in seen:
            raise ValueError("Duplicate quote ID")
        seen.add(q.id)
        if q.profile_revision != case.profile.revision():
            reasons.append("profile_changed")
        if q.effective_date != case.profile.effective_date:
            reasons.append("different_effective_date")
        if q.effective_date < now.date():
            reasons.append("effective_date_in_past")
        if q.status != "quoted":
            reasons.append("not_a_quote")
        if q.expires_at <= now:
            reasons.append("expired")
        if q.observed_at > now:
            reasons.append("future_observation")
        if not q.all_costs_confirmed or q.total_payable is None:
            reasons.append("incomplete_cost")
        if not q.conditions_confirmed:
            reasons.append("unconfirmed_conditions")
        if q.kind != "bundle" and not q.standalone:
            reasons.append("requires_companion_policy")
        for line in ("auto", "home"):
            if q.kind in (line, "bundle") and getattr(q, line) != getattr(case.scenario, line):
                reasons.append(f"{line}_coverage_differs")
                expected, offered = getattr(case.scenario, line), getattr(q, line)
                differences[line] = {
                    key: {"required": expected.get(key), "offered": offered.get(key)}
                    for key in sorted(expected.keys() | offered.keys())
                    if expected.get(key) != offered.get(key)
                    or (key in expected) != (key in offered)
                }
        if reasons:
            excluded.append({"id": q.id, "reasons": reasons, "coverage_differences": differences})
        else:
            eligible.append(q)
    options = []
    for q in eligible:
        if q.kind == "bundle":
            options.append({"quotes": [q.id], "kind": "bundle", "total": q.total_payable})
    for a, h in product(
        [q for q in eligible if q.kind == "auto"], [q for q in eligible if q.kind == "home"]
    ):
        # Keep payment schedules comparable. Annual and financed options rank in separate groups.
        if a.payment_plan == h.payment_plan:
            options.append(
                {
                    "quotes": [a.id, h.id],
                    "kind": "separate",
                    "total": a.total_payable + h.total_payable,
                }
            )
    by_id = {q.id: q for q in eligible}
    options.sort(key=lambda x: (x["total"], x["quotes"]))
    for option in options:
        option["total_payable_cad"] = str(option.pop("total"))
        option["payment_plan"] = by_id[option["quotes"][0]].payment_plan
    best = {
        plan: next((o for o in options if o["payment_plan"] == plan), None)
        for plan in ("annual", "monthly")
    }
    return {
        "scope": "submitted_quotes_only",
        "options": options,
        "best_by_payment_plan": best,
        "excluded": excluded,
        "insurers_observed": sorted({q.insurer for q in quotes}),
    }
