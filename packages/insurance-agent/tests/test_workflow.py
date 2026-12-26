from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from insurance_agent.app import create_app
from insurance_agent.compare import compare
from insurance_agent.models import Quote
from insurance_agent.store import Store
from insurance_agent.workflow import FakeAdapter, demo_case, run_workflow
from pydantic import ValidationError


def offers():
    case = demo_case()
    adapter = FakeAdapter()
    quotes = [q for p in adapter.discover(case)[:3] for q in adapter.quote(p, case)]
    return case, quotes


def test_autonomous_fake_workflow_partial_failure_and_best_split():
    result = run_workflow(demo_case(), FakeAdapter(), synthetic=True)
    assert result["synthetic"] and result["state"] == "partial"
    assert len(result["quotes"]) == 9
    assert result["failures"][0]["provider"] == "fake-offline"
    report = result["comparison"]
    assert report["best_by_payment_plan"]["annual"] == {
        "quotes": ["fake-maple-auto", "fake-cedar-home"],
        "kind": "separate",
        "total_payable_cad": "2600",
        "payment_plan": "annual",
    }
    assert len(report["excluded"]) == 3
    assert report["options"][1]["quotes"] == ["fake-cedar-bundle"]
    assert report["options"][1]["total_payable_cad"] == "2700"
    assert result["events"][0]["stage"] == "discovery"
    assert result["events"][-1]["stage"] == "comparison"


def test_bundle_can_win_without_assumed_discount():
    case, quotes = offers()
    quotes[2] = quotes[2].model_copy(update={"total_payable": Decimal("2400.50")})
    best = compare(case, quotes)["best_by_payment_plan"]["annual"]
    assert best["kind"] == "bundle" and best["total_payable_cad"] == "2400.50"


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"standalone": False}, "requires_companion_policy"),
        ({"profile_revision": "old"}, "profile_changed"),
        ({"all_costs_confirmed": False}, "incomplete_cost"),
        ({"total_payable": None}, "incomplete_cost"),
        ({"status": "estimate"}, "not_a_quote"),
        ({"conditions_confirmed": False}, "unconfirmed_conditions"),
        ({"expires_at": datetime.now(UTC) - timedelta(seconds=1)}, "expired"),
        ({"auto": {}}, "auto_coverage_differs"),
        ({"observed_at": datetime.now(UTC) + timedelta(days=1)}, "future_observation"),
    ],
)
def test_unsafe_cheapest_offer_excluded(change, reason):
    case, quotes = offers()
    quotes[0] = quotes[0].model_copy(update={"total_payable": Decimal(1), **change})
    report = compare(case, quotes)
    excluded = next(x for x in report["excluded"] if x["id"] == quotes[0].id)
    assert reason in excluded["reasons"]
    assert all(quotes[0].id not in o["quotes"] for o in report["options"])


def test_payment_schedules_do_not_mix():
    case, quotes = offers()
    quotes[0] = quotes[0].model_copy(update={"payment_plan": "monthly"})
    result = compare(case, quotes)
    assert all("fake-maple-auto" not in o["quotes"] for o in result["options"])


def test_duplicate_ids_and_invalid_money_rejected():
    case, quotes = offers()
    with pytest.raises(ValueError, match="Duplicate"):
        compare(case, quotes + [quotes[0]])
    data = quotes[0].model_dump()
    for value in ("NaN", "-1", "0.001"):
        with pytest.raises(ValidationError):
            Quote.model_validate({**data, "total_payable": value})
    with pytest.raises(ValidationError):
        Quote.model_validate({**data, "observed_at": datetime.now()})


def test_store_restart_revision_and_delete(tmp_path):
    case, quotes = offers()
    store = Store(tmp_path)
    key = store.create(case)
    store.add_quote(key, quotes[0])
    store.add_quote(key, quotes[0])
    restarted = Store(tmp_path)
    assert len(restarted.quotes(key)) == 1
    assert restarted.get(key) == case
    assert (store.path.stat().st_mode & 0o777) == 0o600
    with pytest.raises(ValueError, match="revision"):
        store.handoff(key, "ratehub", "stale")
    task = store.handoff(key, "ratehub", case.profile.revision())
    assert task["state"] == "waiting_browser" and task["scope"] == "quote_only"
    restarted.delete(key)
    with pytest.raises(KeyError):
        store.get(key)
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM handoffs").fetchone()[0] == 0


def test_api_demo_isolated_and_security(tmp_path):
    client = TestClient(create_app(tmp_path))
    assert client.get("/api/template").status_code == 403
    client.get("/")
    headers = {"X-Insurance-Client": "local-ui"}
    assert client.get("/api/template", headers=headers).status_code == 200
    assert (
        client.get("/api/template", headers={**headers, "Origin": "https://evil.test"}).status_code
        == 403
    )
    assert client.get("/health", headers={"Host": "evil.test"}).status_code == 400
    case = demo_case()
    key = client.post("/api/cases", headers=headers, json=case.model_dump(mode="json")).json()["id"]
    demo = client.post("/api/demo", headers=headers).json()
    assert demo["synthetic"]
    simulated = client.post(
        "/api/simulate", headers=headers, json=case.model_dump(mode="json")
    ).json()
    assert simulated["synthetic"] and len(simulated["quotes"]) == 9
    assert simulated["scenario"] == case.scenario.model_dump(mode="json")
    assert client.get(f"/api/cases/{key}", headers=headers).json()["quotes"] == []
    assert (
        client.post(f"/api/cases/{key}/quotes", headers=headers, json=demo["quotes"][0]).status_code
        == 400
    )
    consent = {"provider": "ratehub", "profile_revision": case.profile.revision(), "consent": False}
    assert (
        client.post(f"/api/cases/{key}/handoffs", headers=headers, json=consent).status_code == 400
    )
    consent["consent"] = True
    assert (
        client.post(f"/api/cases/{key}/handoffs", headers=headers, json=consent).status_code == 200
    )
    assert client.delete(f"/api/cases/{key}", headers=headers).status_code == 200
    assert client.get(f"/api/cases/{key}", headers=headers).status_code == 404
