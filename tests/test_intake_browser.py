"""User-facing form and real local OCR acceptance, using only synthetic information."""

import sys

import pytest

pytest.importorskip("playwright.sync_api")
from test_plugins_browser import insurance_app, playwright, serving


def test_blank_form_text_review_repeated_fields_and_reload(tmp_path):
    with serving(insurance_app.create_app(tmp_path)) as url, playwright.sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(url)
        postal = page.locator('[name="profile.postal_code"]')
        playwright.expect(postal).to_have_value("")
        page.locator("#intake-text").fill("邮编: K1A0B1\n车辆年份: 2022\n品牌: Honda\n型号: Civic")
        page.locator("#extract-text").click()
        playwright.expect(page.locator("#apply-suggestions")).to_be_visible()
        playwright.expect(postal).to_have_value("")
        page.locator("#apply-suggestions").click()
        playwright.expect(postal).to_have_value("K1A0B1")
        page.locator("#step-1").click()
        page.locator('[name="profile.drivers.0.name"]').fill("TEST DRIVER ONE")
        page.locator("#add-drivers").click()
        page.locator('[name="profile.drivers.1.name"]').fill("TEST DRIVER TWO")
        page.locator("#step-2").click()
        playwright.expect(page.locator('[name="profile.vehicles.0.make"]')).to_have_value("Honda")
        page.locator("#add-vehicles").click()
        page.locator('[name="profile.vehicles.1.make"]').fill("Toyota")
        page.locator("#save-draft").click()
        playwright.expect(page.locator("#draft-status")).to_have_text("已保存在本机")
        page.reload()
        playwright.expect(postal).to_have_value("K1A0B1")
        page.locator("#step-1").click()
        playwright.expect(page.locator('[name="profile.drivers.1.name"]')).to_have_value(
            "TEST DRIVER TWO"
        )
        page.locator("#step-2").click()
        playwright.expect(page.locator('[name="profile.vehicles.1.make"]')).to_have_value("Toyota")
        # Existing values require deliberate selection, not silent overwrite.
        page.locator("#intake-text").fill("品牌: Ford")
        page.locator("#extract-text").click()
        playwright.expect(
            page.locator("#intake-suggestions input[type=checkbox]")
        ).not_to_be_checked()
        playwright.expect(page.locator('[name="profile.vehicles.0.make"]')).to_have_value("Honda")
        assert not errors
        browser.close()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Vision required")
def test_upload_image_ocr_review_then_apply(tmp_path):
    with (
        serving(insurance_app.create_app(tmp_path / "data")) as url,
        playwright.sync_playwright() as pw,
    ):
        browser = pw.chromium.launch()
        fixture = browser.new_page(viewport={"width": 1200, "height": 700})
        fixture.set_content(
            '<div style="background:white;color:black;padding:50px;font:32px/1.8 Arial">SYNTHETIC INSURANCE FORM<br>Postal code: K1A 0B1<br>Vehicle year: 2022<br>Vehicle make: Honda<br>Vehicle model: Civic<br>Auto liability: $2,000,000</div>'
        )
        image = tmp_path / "synthetic-form.png"
        fixture.screenshot(path=str(image))
        fixture.close()
        page = browser.new_page()
        page.goto(url)
        page.locator("#intake-image").set_input_files(str(image))
        page.locator("#extract-image").click()
        playwright.expect(page.locator("#apply-suggestions")).to_be_visible(timeout=180000)
        playwright.expect(page.locator('[name="profile.postal_code"]')).to_have_value("")
        page.locator("#apply-suggestions").click()
        playwright.expect(page.locator('[name="profile.postal_code"]')).to_have_value("K1A0B1")
        page.locator("#step-2").click()
        playwright.expect(page.locator('[name="profile.vehicles.0.make"]')).to_have_value("Honda")
        page.locator("#step-4").click()
        playwright.expect(page.locator('[name="scenario.auto.liability_cad"]')).to_have_value(
            "2000000"
        )
        assert not list((tmp_path / "data").rglob("*.png"))
        page.screenshot(path=str(tmp_path / "intake-ocr.png"), full_page=True)
        browser.close()
