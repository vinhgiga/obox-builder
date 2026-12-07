import os

import httpx
import pytest

from tests.conftest import serve
from tests.test_foundation import PASSWORD, login

FORM_URL = "/fixture_app/send_email"
APP_HOME = "/_obox/apps/fixture_app"


async def test_standalone_form_submission(framework_app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=framework_app), base_url="http://test"
    ) as client:
        assert (await client.get(FORM_URL)).status_code == 303
        await login(client, "reader")
        assert (await client.get(FORM_URL)).status_code == 403
        csrf = (await login(client))["X-CSRF-Token"]

        page = await client.get(FORM_URL)
        assert page.status_code == 200
        assert 'value="Status update"' in page.text
        assert (await client.get("/_obox/assets/selects.js")).status_code == 200
        assert (await client.post(FORM_URL, data={"subject": "Hello"})).status_code == 403

        data = {"_csrf": csrf, "to": ["sales", "support"], "cc": "engineering", "subject": "x"}
        invalid = await client.post(FORM_URL, data=data, headers={"HX-Request": "true"})
        assert invalid.status_code == 422
        assert 'value="x"' in invalid.text
        assert 'value="sales" checked' in invalid.text
        assert 'value="engineering" checked' in invalid.text
        assert not hasattr(framework_app.state, "sent_email")
        empty = await client.post(FORM_URL, data={"_csrf": csrf, "subject": "Hello"})
        assert empty.status_code == 422
        assert not hasattr(framework_app.state, "sent_email")

        submitted = await client.post(FORM_URL, data={**data, "subject": "Hello"})
        assert submitted.status_code == 303
        assert submitted.headers["Location"] == APP_HOME
        assert framework_app.state.sent_email.model_dump() == {
            "to": ["sales", "support"],
            "cc": ["engineering"],
            "subject": "Hello",
        }


@pytest.mark.skipif(not os.getenv("OBOX_BROWSER"), reason="set OBOX_BROWSER=1")
async def test_selection_widgets_after_navigation_and_validation(framework_app):
    from playwright.async_api import async_playwright, expect

    async with serve(framework_app) as url, async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel=os.getenv("OBOX_CHROMIUM_CHANNEL"))
        page = await browser.new_page()
        page.set_default_timeout(6000)
        await page.add_init_script("window.documentSentinel = crypto.randomUUID();")
        await page.goto(url + "/_obox/auth/login")
        await page.get_by_label("Username").fill("admin")
        await page.get_by_label("Password").fill(PASSWORD)
        await page.get_by_role("button", name="Sign in", exact=True).click()
        await page.get_by_role("link", name="Fixture App").click()
        await expect(page.get_by_role("link", name="Send Email")).to_be_visible()
        sentinel = await page.evaluate("window.documentSentinel")
        await page.get_by_role("link", name="Send Email").click()

        await page.get_by_text("Pick recipients", exact=True).click()
        search = page.get_by_role("searchbox", name="Search To")
        clear_to = page.get_by_role("button", name="Clear all selections for To")
        await expect(clear_to).to_be_hidden()
        await search.fill("sale")
        sales = page.get_by_role("checkbox", name="Sales")
        support = page.get_by_role("checkbox", name="Support")
        await expect(support).to_be_hidden()
        await sales.locator("..").click()
        await search.fill("")
        await support.locator("..").click()
        await clear_to.click()
        await expect(clear_to).to_be_hidden()
        await expect(sales).not_to_be_checked()
        await expect(support).not_to_be_checked()
        await sales.locator("..").click()
        await search.press("Escape")
        await expect(page.get_by_role("button", name="Remove Sales")).to_be_visible()

        await page.get_by_text("Pick CC recipients", exact=True).click()
        branch = page.get_by_role("checkbox", name="Product teams")
        await page.locator(".obox-picker-branch").filter(has=branch).click()
        leaf = page.get_by_role("checkbox", name="Engineering")
        await expect(leaf).to_be_checked()
        await expect(page.get_by_role("button", name="Remove QA")).to_be_visible()
        await page.get_by_role("button", name="Toggle Product teams").click()
        await expect(leaf).to_be_hidden()
        await page.get_by_role("button", name="Toggle Product teams").click()
        await leaf.locator("..").click()
        await expect(leaf).not_to_be_checked()
        await leaf.locator("..").click()
        await page.get_by_role("button", name="Remove QA").click()
        await expect(branch).to_have_js_property("indeterminate", True)

        await page.get_by_label("Subject").fill("x")
        await page.get_by_role("button", name="Send email", exact=True).click()
        await expect(page.get_by_role("alert")).to_contain_text("Subject")
        await expect(page.get_by_role("button", name="Remove Sales")).to_be_visible()
        await expect(page.get_by_role("button", name="Remove Engineering")).to_be_visible()
        await expect(page.get_by_label("Subject")).to_have_value("x")
        assert not hasattr(framework_app.state, "sent_email")
        await page.get_by_text("Pick CC recipients", exact=True).click()
        clear_cc = page.get_by_role("button", name="Clear all selections for Cc")
        await clear_cc.click()
        await expect(clear_cc).to_be_hidden()
        await expect(leaf).not_to_be_checked()
        await expect(branch).to_have_js_property("indeterminate", False)
        await expect(branch).not_to_be_checked()
        await page.get_by_label("Subject").fill("Status update")
        await page.get_by_role("button", name="Send email", exact=True).click()
        await expect(page).to_have_url(url + APP_HOME)
        assert await page.evaluate("window.documentSentinel") == sentinel
        assert framework_app.state.sent_email.model_dump() == {
            "to": ["sales"],
            "cc": [],
            "subject": "Status update",
        }
        await page.goto(url + FORM_URL)
        await page.get_by_text("Pick recipients", exact=True).click()
        await page.get_by_role("checkbox", name="Support").check()
        await expect(page.get_by_role("button", name="Remove Support")).to_be_visible()
        await browser.close()
