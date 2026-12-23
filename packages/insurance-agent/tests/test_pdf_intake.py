import sys

import pytest
from fastapi.testclient import TestClient
from insurance_agent.app import create_app
from insurance_agent.intake import recognize_pdf
from pdf_fixtures import form_pdf, scanned_pdf, text_pdf

LINES = ["Postal code: M5V 2T6", "Vehicle year: 2021", "Make: Toyota", "Model: RAV4"]
mac = pytest.mark.skipif(sys.platform != "darwin", reason="PDFKit and Vision are macOS only")


@pytest.fixture
def client(tmp_path):
    client = TestClient(create_app(tmp_path))
    client.get("/")
    return client


HEADERS = {"X-Insurance-Client": "local-ui", "Content-Type": "application/pdf"}


@mac
def test_pdf_text_layer_and_form_fields():
    text = recognize_pdf(form_pdf(LINES, {"Licence class": "G", "Empty": ""}))
    assert "Postal code: M5V 2T6" in text
    assert "Licence class: G" in text
    assert "Empty:" not in text


@mac
def test_scanned_pdf_is_ocrd():
    text = recognize_pdf(scanned_pdf(LINES))
    assert "M5V 2T6" in text and "RAV4" in text


@mac
def test_pdf_intake_route_suggests_fields(client):
    r = client.post("/api/intake/image", headers=HEADERS, content=text_pdf(LINES))
    assert r.status_code == 200
    found = {s["path"]: s["value"] for s in r.json()["suggestions"]}
    assert found["profile.postal_code"] == "M5V2T6"
    assert found["profile.vehicles.0.make"] == "Toyota"
    assert found["profile.vehicles.0.model"] == "RAV4"


@mac
def test_pdf_quote_evidence_amounts(client):
    pdf = text_pdf(["Your quote", "Annual premium $1,845.00"])
    r = client.post("/api/quote-evidence/image", headers=HEADERS, content=pdf)
    assert r.status_code == 200
    assert r.json()["amounts"][0]["amount_cad"] == "1845.00"


def test_pdf_limits_and_bad_files(client, monkeypatch):
    big = b"x" * (25 * 1024 * 1024 + 1)
    assert client.post("/api/intake/image", headers=HEADERS, content=big).status_code == 413
    # PDFs may be larger than the 10 MB image limit.
    calls = []
    monkeypatch.setattr("insurance_agent.intake.recognize_pdf", lambda b: calls.append(b) or "")
    r = client.post("/api/intake/image", headers=HEADERS, content=b"x" * (11 * 1024 * 1024))
    assert r.status_code == 200 and calls

    def locked(_):
        raise RuntimeError("pdf_locked")

    monkeypatch.setattr("insurance_agent.intake.recognize_pdf", locked)
    r = client.post("/api/intake/image", headers=HEADERS, content=b"%PDF")
    assert r.status_code == 422 and r.json()["detail"] == "pdf_locked"


@mac
def test_garbage_pdf_fails_cleanly():
    with pytest.raises(RuntimeError, match="local_ocr_failed"):
        recognize_pdf(b"not a pdf")
