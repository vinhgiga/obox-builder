import os
from typing import Literal

import httpx
import pytest
from obox import Autocomplete, Obox, Schema, Select, UpdateView
from obox.apps.registry import Registry
from obox.schema import TextChoices
from sqlalchemy import select

from tests.conftest import serve
from tests.fixture_app.models import Kit
from tests.fixture_app.views import KitCreateForm, KitView
from tests.test_foundation import PASSWORD, login

FORM_URL = "/fixture-app/send-email"
APP_HOME = "/obox/apps/fixture-app"
KIT_URL = "/fixture-app/kit"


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
        assert (await client.get("/obox/assets/selects.js")).status_code == 200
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


async def test_model_form_widgets(framework, framework_app):
    async with framework.sessions.begin() as session:
        session.add_all(
            [
                Kit(category="Electrical", code="KIT-1", location="North", status="OK"),
                Kit(category="Electrical", code="KIT-2", location="South", status="NG"),
                Kit(category="Safety", code="KIT-3", location="East", status="STOPPED"),
                Kit(category="Hidden", code="KIT-H", location="West", status="OK"),
                Kit(category=None, code="KIT-NULL", location="North", status="OK"),
                *[
                    Kit(
                        category=f"ZCategory {index:03}",
                        code=f"KIT-Z{index:03}",
                        location="North",
                        status="OK",
                    )
                    for index in range(199)
                ],
            ]
        )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=framework_app), base_url="http://test"
    ) as client:
        csrf = (await login(client))["X-CSRF-Token"]
        form = await client.get(f"{KIT_URL}/new")
        assert form.status_code == 200
        assert '<datalist id="datalist-category">' in form.text
        assert form.text.count('<option value="Electrical"></option>') == 1
        assert '<option value="Safety"></option>' in form.text
        assert 'value="Hidden"' not in form.text
        assert 'value="None"' not in form.text
        datalist = form.text.split('<datalist id="datalist-category">')[1].split("</datalist>", 1)[
            0
        ]
        assert datalist.count('<option value="') == 200
        assert '<option value="OK" >Good</option>' in form.text

        invalid = await client.post(
            f"{KIT_URL}/new",
            data={
                "_csrf": csrf,
                "category": "Custom category",
                "location": "North",
                "code": "KIT-BAD",
                "status": "UNKNOWN",
            },
        )
        assert invalid.status_code == 422
        assert "Select a valid option" in invalid.text
        assert 'value="Custom category"' in invalid.text
        assert '<option value="UNKNOWN" selected>UNKNOWN</option>' in invalid.text

        created = await client.post(
            f"{KIT_URL}/new",
            data={
                "_csrf": csrf,
                "category": "Custom category",
                "location": "North",
                "code": "KIT-4",
                "status": "NG",
            },
        )
        assert created.status_code == 303
        async with framework.sessions() as session:
            saved = await session.scalar(select(Kit).where(Kit.code == "KIT-4"))
            assert saved is not None
            assert saved.category == "Custom category"
            assert saved.status == "NG"

        update = await client.get(f"{KIT_URL}/1/edit")
        assert update.status_code == 200
        assert 'value="Async category"></option>' in update.text
        assert '<option value="OK" selected>Good</option>' in update.text


@pytest.mark.parametrize(("owner", "attribute"), [(KitCreateForm, "widgets"), (KitView, "widgets")])
def test_form_widgets_must_reference_declared_fields(framework, monkeypatch, owner, attribute):
    monkeypatch.setattr(owner, attribute, {"missing": Autocomplete()})
    with pytest.raises(ValueError, match="invalid form widget fields"):
        Registry(framework.registry.settings)


async def test_text_choices_and_shared_form_widgets(framework, monkeypatch):
    class KitStatus(TextChoices):
        ACTIVE = "A", "Active"
        RETIRED = "R", "Retired"

    type Status = KitStatus

    class KitInput(Schema):
        id: int | None = None
        code: str
        status: Status = KitStatus.ACTIVE
        location: Literal["North", "South"]
        category: str | None = None

    class UpdateKit(UpdateView):
        widgets = {"category": Autocomplete(lambda ctx: ["Update category"])}

    monkeypatch.setattr(KitView, "read_schema", KitInput)
    monkeypatch.setattr(KitView, "create_schema", KitInput)
    monkeypatch.setattr(KitView, "update_schema", KitInput)
    monkeypatch.setattr(KitView, "views", ["grid", "detail", "create", UpdateKit])
    monkeypatch.setattr(KitView, "apis", ["read"])
    monkeypatch.setattr(
        KitView,
        "widgets",
        {
            "category": Select({"shared": "Shared category"}),
            "code": Autocomplete(lambda ctx: ["Shared code"]),
        },
    )
    app = Obox(framework.config)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            headers = await login(client)
            page = await client.get(f"{KIT_URL}/new")
            assert page.status_code == 200, page.text
            assert '<option value="A" selected>Active</option>' in page.text
            assert '<option value="R" >Retired</option>' in page.text
            assert '<option value="North" >North</option>' in page.text
            assert '<option value="shared" >Shared category</option>' in page.text
            assert '<option value="Shared code"></option>' in page.text

            data = {
                "_csrf": headers["X-CSRF-Token"],
                "code": "KIT-CHOICES",
                "status": "R",
                "location": "North",
                "category": "shared",
            }
            invalid_choice = await client.post(f"{KIT_URL}/new", data=data | {"status": "Retired"})
            assert invalid_choice.status_code == 422, invalid_choice.text
            invalid_widget = await client.post(f"{KIT_URL}/new", data=data | {"category": "other"})
            assert invalid_widget.status_code == 422, invalid_widget.text
            created = await client.post(f"{KIT_URL}/new", data=data)
            assert created.status_code == 303, created.text
            detail = created.headers["Location"]
            detail_page = await client.get(detail)
            assert ">Retired</dd>" in detail_page.text
            grid = await client.get(KIT_URL)
            assert ">Retired</div>" in grid.text
            api = await client.get(f"/v0{detail}")
            assert api.json()["status"] == "R"

            edit = await client.get(f"{detail}/edit")
            assert '<option value="R" selected>Retired</option>' in edit.text
            assert '<option value="Update category"></option>' in edit.text
            assert '<option value="Shared code"></option>' in edit.text
            edited = await client.post(
                f"{detail}/edit", data=data | {"category": "Update category", "location": "South"}
            )
            assert edited.status_code == 303, edited.text
            async with app.sessions() as session:
                saved = await session.scalar(select(Kit).where(Kit.code == "KIT-CHOICES"))
                assert saved is not None
                assert saved.status == "R"
                assert saved.category == "Update category"
    finally:
        await app.engine.dispose()


@pytest.mark.skipif(not os.getenv("OBOX_BROWSER"), reason="set OBOX_BROWSER=1")
async def test_selection_widgets_after_navigation_and_validation(framework_app):
    from playwright.async_api import async_playwright, expect

    async with serve(framework_app) as url, async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel=os.getenv("OBOX_CHROMIUM_CHANNEL"))
        page = await browser.new_page()
        page.set_default_timeout(6000)
        await page.add_init_script("window.documentSentinel = crypto.randomUUID();")
        await page.goto(url + "/obox/auth/login")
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


@pytest.mark.skipif(not os.getenv("OBOX_BROWSER"), reason="set OBOX_BROWSER=1")
async def test_role_permission_tree(framework_app):
    from playwright.async_api import async_playwright, expect

    async with serve(framework_app) as url, async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel=os.getenv("OBOX_CHROMIUM_CHANNEL"))
        page = await browser.new_page()
        await page.goto(url + "/obox/auth/login")
        await page.get_by_label("Username").fill("admin")
        await page.get_by_label("Password").fill(PASSWORD)
        await page.get_by_role("button", name="Sign in", exact=True).click()
        await page.get_by_role("link", name="Roles", exact=True).click()

        create = page.locator("#roles > form")
        await create.get_by_label("Role name").fill("Article readers")
        await create.get_by_text("Select permissions", exact=True).click()
        app = create.get_by_role("checkbox", name="fixture_app", exact=True)
        resource = create.get_by_role("checkbox", name="article", exact=True)
        leaf = create.locator('input[value="fixture_app.article.list"]')
        await app.check()
        await expect(resource).to_be_checked()
        await expect(leaf).to_be_checked()
        await resource.uncheck()
        await expect(app).to_have_js_property("indeterminate", True)
        await app.check()
        await app.uncheck()
        await expect(leaf).not_to_be_checked()
        await leaf.check()
        await expect(resource).to_have_js_property("indeterminate", True)
        await leaf.press("Escape")
        await create.get_by_role("button", name="Create role").click()

        await page.get_by_text("Article readers", exact=True).click()
        edit = page.locator("#roles details.admin-record")
        await expect(
            edit.get_by_role("button", name="Remove fixture_app.article.list")
        ).to_be_visible()
        await edit.get_by_role("button", name="Clear all selections for Permissions").click()
        await edit.get_by_label("Role name").fill("Empty role")
        await edit.get_by_role("button", name="Save role").click()
        await page.get_by_text("Empty role", exact=True).click()
        await expect(edit.locator('input[name="permissions"]:checked')).to_have_count(0)
        await browser.close()
