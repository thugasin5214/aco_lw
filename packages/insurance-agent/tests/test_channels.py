import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from insurance_agent.app import create_app
from insurance_agent.intake import quote_amounts
from insurance_agent.providers import PROVIDERS, coverage, market


def test_market_data_is_fsra_and_channels_map_to_known_companies():
    data = market()
    assert data["source"].startswith("https://autorateapprovals.fsrao.ca")
    names = {c["company"] for c in data["companies"]}
    assert 99 < sum(c["share_pct"] for c in data["companies"]) <= 100.01
    for p in PROVIDERS:
        assert p["url"].startswith("https://")
        assert set(p["companies"]) <= names, p["id"]


def test_coverage_counts_confirmed_separately_from_inferred_and_broker():
    direct = coverage(["td"])
    td = sum(c["share_pct"] for c in market()["companies"] if c["group"] == "TD")
    assert direct["confirmed_pct"] == direct["possible_pct"] == round(td, 2)
    inferred = coverage(["rbc"])
    assert inferred["confirmed_pct"] == 0 and inferred["possible_pct"] > 0
    broker = coverage(["broker"])
    assert broker["confirmed_pct"] == 0 and broker["possible_pct"] > 30
    # A company reached by two channels is counted once.
    overlap = coverage(["caa", "ratehub"])
    caa = coverage(["caa"])["confirmed_pct"]
    assert overlap["confirmed_pct"] < caa + coverage(["ratehub"])["confirmed_pct"]
    assert coverage([])["possible_pct"] == 0
    everything = coverage()
    assert everything["possible_pct"] <= everything["market_total_pct"]
    with pytest.raises(ValueError):
        coverage(["nope"])


def test_quote_amounts_keep_source_and_period_hint():
    text = "Your quote\nTotal $1,842.50 per year\n$163/mo\nDeductible $1000"
    found = quote_amounts(text)
    assert found[0] == {
        "amount_cad": "1842.50",
        "period_hint": "annual",
        "source": "Total $1,842.50 per year",
    }
    assert found[1]["amount_cad"] == "163.00" and found[1]["period_hint"] == "monthly"
    assert found[2]["period_hint"] is None


def test_coverage_and_quote_evidence_api(tmp_path, monkeypatch):
    client = TestClient(create_app(tmp_path))
    headers = {"X-Insurance-Client": "local-ui"}
    assert client.get("/api/coverage", headers=headers).status_code == 403
    client.get("/")
    assert "loadCoverage" in client.get("/channels.js").text
    r = client.get("/api/coverage?channels=td,belairdirect", headers=headers).json()
    assert r["channels"] == ["td", "belairdirect"] and r["confirmed_pct"] > 20
    assert client.get("/api/coverage?channels=bogus", headers=headers).status_code == 400
    monkeypatch.setattr(
        "insurance_agent.intake.recognize_image", lambda content: "Annual premium $2,010.00"
    )
    r = client.post(
        "/api/quote-evidence/image",
        headers={**headers, "Content-Type": "image/png"},
        content=b"png",
    ).json()
    assert r["amounts"][0]["amount_cad"] == "2010.00"
    assert r["amounts"][0]["period_hint"] == "annual"


def test_packaged_market_file_is_valid_json():
    path = Path(__file__).parents[1] / "src/insurance_agent/ontario_auto_market.json"
    assert json.loads(path.read_text())["year"] == 2025
