"""Opt-in browser acceptance: uv run --with playwright --with-editable packages/insurance-agent pytest tests/test_plugins_browser.py -q."""

import socket
import threading
import time
from contextlib import contextmanager

import pytest
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

playwright = pytest.importorskip("playwright.sync_api")
insurance_app = pytest.importorskip("insurance_agent.app")

from video_agent.plugins import INSURANCE, PluginRegistry, router
from video_agent.web import STATIC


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
        assert server.started
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()


def test_standalone_and_aco_plugin_browser(tmp_path):
    host = FastAPI()
    host.include_router(router(tmp_path / "aco"))

    @host.get("/", response_class=HTMLResponse)
    def index():
        return STATIC.read_text()

    with (
        serving(insurance_app.create_app(tmp_path / "insurance")) as insurance_url,
        serving(host) as host_url,
        playwright.sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        # Standalone UI works without an ACO backend or video installation.
        page.goto(insurance_url)
        page.locator("#load-demo").locator("xpath=ancestor::details").evaluate(
            "el => el.open = true"
        )
        page.on("dialog", lambda dialog: dialog.accept())
        page.locator("#demo").click()
        playwright.expect(page.locator("#summary")).to_contain_text("$2600")
        playwright.expect(page.locator("#excluded")).to_contain_text("fake-budget")
        page.locator("#load-demo").click()
        page.locator("#step-5").click()
        page.locator("#simulate-profile").click()
        playwright.expect(page.locator("#coverage")).to_contain_text("2000000")
        page.locator("#save").click()
        playwright.expect(page.locator("#case-id")).not_to_have_value("")
        key = page.locator("#case-id").input_value()
        page.reload()
        page.locator("#case-id").locator("xpath=ancestor::details").evaluate("el => el.open = true")
        page.locator("#case-id").fill(key)
        page.locator("#load").click()
        playwright.expect(page.locator("#summary")).to_contain_text("暂无可比报价")
        page.locator("#consent").locator("xpath=ancestor::details").evaluate("el => el.open = true")
        page.locator("#consent").check()
        page.locator("#handoff").click()
        playwright.expect(page.locator("#error")).to_contain_text("演示资料不能用于真实询价交接")
        # Install an arbitrary manifest via the actual ACO page, enable, reload and render iframe.
        page.goto(host_url + "/#plugins")
        manifest = INSURANCE.model_copy(update={"ui_url": insurance_url + "/"})
        page.locator("#plugin-manifest").fill(manifest.model_dump_json())
        page.locator("#plugin-install").click()
        page.locator("#plugin-list").get_by_role("button", name="Enable", exact=True).click()
        page.locator('button[data-view="plugin-ontario-insurance"]').click()
        frame = page.frame_locator("#v-plugin-ontario-insurance iframe")
        frame.locator("#demo").locator("xpath=ancestor::details").evaluate("el => el.open = true")
        frame.locator("#demo").click()
        playwright.expect(frame.locator("#summary")).to_contain_text("$2600")
        page.reload()
        playwright.expect(
            page.locator('button[data-view="plugin-ontario-insurance"]')
        ).to_be_visible()
        page.locator('button[data-view="plugins"]').click()
        page.locator("#plugin-list").get_by_role("button", name="Disable", exact=True).click()
        playwright.expect(
            page.locator('button[data-view="plugin-ontario-insurance"]')
        ).to_have_count(0)
        assert not PluginRegistry(tmp_path / "aco").list()[0]["enabled"]
        page.locator("#plugin-list").get_by_role("button", name="Uninstall", exact=True).click()
        playwright.expect(page.locator("#plugin-list")).to_contain_text("Install Insurance")
        assert PluginRegistry(tmp_path / "aco").list() == []
        page.goto(insurance_url)
        page.locator("#demo").locator("xpath=ancestor::details").evaluate("el => el.open = true")
        page.locator("#demo").click()
        playwright.expect(page.locator("#summary")).to_contain_text("$2600")
        page.screenshot(path=str(tmp_path / "insurance-demo.png"), full_page=True)
        assert errors == []
        browser.close()
