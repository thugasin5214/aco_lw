"""The autofill panel, driven like a user, against a local fake insurer (synthetic data)."""

import socket
import threading
import time
from contextlib import contextmanager

import pytest
from insurance_agent import providers
from insurance_agent.app import create_app
from insurance_agent.workflow import demo_case
from test_autofill import fake_site

playwright = pytest.importorskip("playwright.sync_api")


@contextmanager
def serving(app):
    import uvicorn

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()


def test_autofill_panel_approval_flow(tmp_path, monkeypatch):
    expect = playwright.expect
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
            "note": "",
            "note_zh": "",
        }
        monkeypatch.setattr(providers, "PROVIDERS", [*providers.PROVIDERS, channel])
        with (
            serving(create_app(tmp_path, browser_headless=True)) as url,
            playwright.sync_playwright() as pw,
        ):
            browser = pw.chromium.launch()
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("dialog", lambda d: d.accept())
            page.goto(url + "/?lang=en")
            key = page.evaluate(
                "c => api('cases','POST',c).then(r => r.id)", demo_case().model_dump(mode="json")
            )
            page.locator("details:has(#case-id) > summary").click()
            page.locator("#case-id").fill(key)
            page.locator("#load").click()
            page.locator("#handoff-card > summary").click()
            page.locator("#provider").select_option("fake-insurer")
            page.locator("#consent").check()
            page.locator("#autofill-start").click()
            expect(page.locator("#af-state")).to_have_text(
                "Waiting for your approval", timeout=20000
            )
            assert seen == [("/start", {})]
            row = page.locator("#af-fields tr", has_text="Postal code")
            expect(row.locator("input[data-field]")).to_have_value("K1A 0B1")
            consent = page.locator("#af-fields tr", has_text="I consent")
            expect(consent.locator("[data-use]")).not_to_be_checked()
            page.locator("#af-fields tr", has_text="cancelled").locator("select").select_option(
                "No"
            )
            expect(page.locator("#af-button")).to_have_value(
                page.locator("#af-button option", has_text="Next").get_attribute("value")
            )
            expect(page.locator("#af-button option", has_text="Buy now")).to_be_disabled()
            expect(page.locator("#af-approve")).to_contain_text("Next")
            page.locator("#af-approve").click()
            expect(page.locator("#af-url")).to_contain_text("/vehicle", timeout=20000)
            assert seen[-1][1]["postal"] == ["K1A 0B1"] and "consent" not in seen[-1][1]
            page.locator("#af-fields tr", has_text="Date of birth").locator(
                "input[data-field]"
            ).fill("1985-01-01")
            page.locator("#af-approve").click()
            expect(page.locator("#af-alert")).to_contain_text("quote result", timeout=20000)
            page.locator("#af-capture").click()
            expect(page.locator("#quote-amounts button").first).to_contain_text(
                "1842.50", timeout=20000
            )
            page.locator("#af-stop").click()
            expect(page.locator("#af-state")).to_have_text("Stopped", timeout=20000)
            assert not errors
            browser.close()
