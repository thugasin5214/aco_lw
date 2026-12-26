"""Channel coverage, assisted handoff and form quote import, with synthetic data only."""

import pytest

pytest.importorskip("playwright.sync_api")
from test_plugins_browser import insurance_app, playwright, serving


def test_coverage_handoff_and_quote_import(tmp_path):
    from insurance_agent.workflow import demo_case

    case = demo_case().model_dump(mode="json")
    with serving(insurance_app.create_app(tmp_path)) as url, playwright.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: d.accept())
        page.goto(url)
        summary = page.locator("#coverage-summary .money").first
        playwright.expect(summary).to_contain_text("%")
        before = summary.inner_text()
        page.locator("#ch-td").uncheck()
        playwright.expect(summary).not_to_have_text(before)
        page.locator("#ch-td").check()
        playwright.expect(summary).to_have_text(before)
        # TD's official link opens outside the page.
        td_link = page.locator("#channel-list a[href*='tdinsurance.com']")
        assert td_link.get_attribute("rel") == "noopener noreferrer"

        key = page.evaluate("c => api('cases','POST',c).then(r => r.id)", case)
        page.locator("details:has(#case-id) > summary").click()
        page.locator("#case-id").fill(key)
        page.locator("#load").click()
        page.locator("#handoff-card > summary").click()
        page.locator("#provider").select_option("td")
        page.locator("#consent").check()
        page.locator("#handoff").click()
        playwright.expect(page.locator("#handoff-view")).to_contain_text("postal_code")
        playwright.expect(page.locator("#handoff-view a")).to_have_attribute(
            "href", "https://www.tdinsurance.com/products-services/auto-car-insurance"
        )
        playwright.expect(page.locator("#q-insurer")).to_have_value("TD Insurance")

        page.locator("#q-kind").select_option("bundle")
        page.locator("#q-total").fill("$2,345.60")
        page.locator("#q-costs").check()
        page.locator("#q-conditions").check()
        page.locator("#q-same").check()
        page.locator("#q-evidence").fill("SYNTHETIC: test evidence")
        page.locator("#import").click()
        playwright.expect(page.locator("#summary .money").first).to_have_text("$2345.60")

        # Unconfirmed coverage is imported but kept out of the ranking.
        page.locator("#q-kind").select_option("auto")
        page.locator("#q-total").fill("100")
        page.locator("#q-same").uncheck()
        page.locator("#import").click()
        playwright.expect(page.locator("#excluded")).to_contain_text("auto")
        playwright.expect(page.locator("#summary .money").first).to_have_text("$2345.60")
        assert not errors
        browser.close()
