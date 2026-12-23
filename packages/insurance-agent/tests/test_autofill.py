"""Approval-gated autofill against a local fake insurer site (synthetic data only)."""

import socket
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from insurance_agent import providers
from insurance_agent.app import create_app
from insurance_agent.workflow import demo_case

pytest.importorskip("playwright.sync_api")

PAGES = {
    "/start": """<main><h1>Start your quote</h1><form action="/vehicle">
<label for=pc>Postal code</label><input id=pc name=postal required>
<label for=eff>When should your policy take effect?</label><input id=eff name=eff type=date>
<fieldset><legend>Has a policy been cancelled?</legend>
<label><input type=radio name=cancel value=yes> Yes</label><label><input type=radio name=cancel value=no> No</label></fieldset>
<label><input type=checkbox name=consent> I consent to the use of my information</label>
<button type=submit>Next</button><button type=button>Buy now</button></form></main>""",
    "/vehicle": """<main><form action="/quote"><label for=vy>Vehicle year</label>
<select id=vy name=vy><option value="">Select</option><option>2021</option><option>2022</option></select>
<div><label>Province</label><div role=listbox id=prov tabindex=0 onclick="document.getElementById('opts').hidden=false">Select</div>
<ul id=opts hidden><li role=option onclick="pick('QC')">Quebec</li><li role=option onclick="pick('ON')">Ontario</li></ul>
<input type=hidden name=prov id=provv></div>
<script>function pick(v){document.getElementById('provv').value=v;document.getElementById('prov').innerText=v;document.getElementById('opts').hidden=true;event.stopPropagation();}</script>
<label for=mk>Make</label><input id=mk name=make><label for=dob>Date of birth</label><input id=dob name=dob>
<button type=submit>Get my quote</button><a href="http://localhost:{port}/other">Continue to partner quote</a></form></main>""",
    "/quote": "<main><h1>Your quote</h1><p>Total premium $1,842.50 per year</p></main>",
    "/other": "<main>Other site</main>",
}


@contextmanager
def fake_site():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parts = urlsplit(self.path)
            seen.append((parts.path, parse_qs(parts.query)))
            body = PAGES.get(parts.path, "").replace("{port}", str(self.server.server_port))
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *args):
            pass

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{port}", seen
    finally:
        server.shutdown()


def wait(client, headers, run_id, after_step):
    for _ in range(200):
        v = client.get(f"/api/autofill/{run_id}", headers=headers).json()
        if v["state"] in ("error", "stopped"):
            return v
        if v["step"] > after_step and v["state"] in ("awaiting_approval", "blocked_offsite"):
            return v
        time.sleep(0.1)
    raise AssertionError(f"timeout: {v}")


def test_every_submission_waits_for_approval(tmp_path, monkeypatch):
    with fake_site() as (base, seen):
        channel = {
            "id": "fake-insurer",
            "name": "Fake Insurer (TEST)",
            "kind": "direct_online",
            "lines": ["auto"],
            "url": base + "/start",
            "quote_url": base + "/start",
            "hosts": ["127.0.0.1"],
            "companies": [],
            "basis": "official_site",
        }
        monkeypatch.setattr(providers, "PROVIDERS", [*providers.PROVIDERS, channel])
        client = TestClient(create_app(tmp_path, browser_headless=True))
        client.get("/")
        h = {"X-Insurance-Client": "local-ui"}
        case = demo_case()
        key = client.post("/api/cases", headers=h, json=case.model_dump(mode="json")).json()["id"]
        start = {"provider": "fake-insurer", "profile_revision": case.profile.revision()}
        assert (
            client.post(
                f"/api/cases/{key}/autofill", headers=h, json={**start, "consent": False}
            ).status_code
            == 400
        )
        run = client.post(f"/api/cases/{key}/autofill", headers=h, json={**start, "consent": True})
        run_id = run.json()["id"]
        v = wait(client, h, run_id, 0)
        assert v["state"] == "awaiting_approval", v
        # Only the empty page was loaded; nothing has been submitted yet.
        assert seen == [("/start", {})]
        by_label = {p["label"]: p for p in v["proposals"]}
        assert by_label["Postal code"]["value"] == "K1A 0B1"
        assert by_label["Postal code"]["source"] == "profile"
        assert by_label["When should your policy take effect?"]["value"] == str(
            case.profile.effective_date
        )
        consent = next(p for p in v["proposals"] if "consent" in p["label"].lower())
        assert consent["source"] == "consent" and consent["value"] is None
        assert by_label["Has a policy been cancelled?"]["source"] == "ask"
        buttons = {b["text"]: b for b in v["buttons"]}
        assert buttons["Buy now"]["forbidden"]
        assert v["advance"] == buttons["Next"]["id"]
        approve = f"/api/autofill/{run_id}/approve"
        bad = {"step": v["step"], "values": {}, "button": buttons["Buy now"]["id"]}
        assert client.post(approve, headers=h, json=bad).status_code == 400
        stale = {"step": v["step"] + 5, "values": {}, "button": None}
        assert client.post(approve, headers=h, json=stale).status_code == 409
        values = {
            by_label["Postal code"]["field"]: "K1A 0B1",
            by_label["When should your policy take effect?"]["field"]: str(
                case.profile.effective_date
            ),
            by_label["Has a policy been cancelled?"]["field"]: "No",
        }
        ok = {"step": v["step"], "values": values, "button": v["advance"]}
        assert client.post(approve, headers=h, json=ok).status_code == 200
        v = wait(client, h, run_id, v["step"])
        assert v["url"].startswith(base + "/vehicle"), v
        sent = seen[-1][1]
        assert sent["postal"] == ["K1A 0B1"] and sent["cancel"] == ["no"]
        assert "consent" not in sent  # never ticked without the user
        by_label = {p["label"]: p for p in v["proposals"]}
        assert by_label["Vehicle year"]["value"] == "2022"
        assert by_label["Make"]["value"] == "Honda"
        assert by_label["Date of birth"]["source"] == "ask"
        assert by_label["Province"]["kind"] == "dropdown"
        assert by_label["Province"]["value"] == "Ontario"
        # A link to another site is refused.
        partner = next(b for b in v["buttons"] if "partner" in b["text"].lower())
        bad = {"step": v["step"], "values": {}, "button": partner["id"]}
        assert client.post(approve, headers=h, json=bad).status_code == 400
        values = {
            by_label["Vehicle year"]["field"]: "2022",
            by_label["Make"]["field"]: "Honda",
            by_label["Date of birth"]["field"]: "1985-01-01",
            by_label["Province"]["field"]: "Ontario",
        }
        ok = {"step": v["step"], "values": values, "button": v["advance"]}
        assert client.post(approve, headers=h, json=ok).status_code == 200
        v = wait(client, h, run_id, v["step"])
        assert v["looks_like_quote"], v
        assert seen[-1][1]["dob"] == ["1985-01-01"] and seen[-1][1]["prov"] == ["ON"]
        assert client.post(f"/api/autofill/{run_id}/capture", headers=h).status_code == 200
        for _ in range(100):
            v = client.get(f"/api/autofill/{run_id}", headers=h).json()
            if v["capture"]:
                break
            time.sleep(0.1)
        assert v["capture"]["amounts"][0]["amount_cad"] == "1842.50"
        # The answer to the unknown question is remembered for the next channel.
        from insurance_agent.store import Store

        assert Store(tmp_path).answers(key)["date of birth"] == "1985-01-01"
        assert client.post(f"/api/autofill/{run_id}/stop", headers=h).status_code == 200
        for _ in range(50):
            if client.get(f"/api/autofill/{run_id}", headers=h).json()["state"] == "stopped":
                break
            time.sleep(0.1)
        assert client.get(f"/api/autofill/{run_id}", headers=h).json()["state"] == "stopped"
