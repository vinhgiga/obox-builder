import os
from pathlib import Path

import httpx
import pytest
from obox import Obox
from obox.auth import create_user
from obox.auth.models import Role, role_permissions, user_roles
from obox.conf import Settings
from obox.migrations import Migrations
from sqlalchemy import insert

from tests.conftest import mount_obox, serve
from tests.test_foundation import PASSWORD, login

PROJECT = Path(__file__).resolve().parents[1] / "examples/polls_project"
QUESTION = "/polls/question"
CHOICE = "/v0/polls/choice"


@pytest.fixture
async def polls(tmp_path, monkeypatch, request):
    monkeypatch.syspath_prepend(str(PROJECT))
    variant = getattr(request, "param", None)
    if variant == "read_schema_only":
        from polls.views import QuestionResource

        monkeypatch.setattr(QuestionResource, "read_schema", QuestionResource.schema)
        monkeypatch.setattr(QuestionResource, "schema", None)
        monkeypatch.setattr(QuestionResource, "update_schema", None)
    app = Obox(
        Settings(
            apps=["polls"],
            secure_cookies=False,
            supported_locales=["vi", "vi-VN"] if variant == "localized" else [],
            timezone="Asia/Ho_Chi_Minh" if variant == "localized" else "UTC",
            database_url=f"sqlite+aiosqlite:///{tmp_path}/polls.sqlite3",
            _env_file=None,
        )
    )
    await Migrations(app.registry, app.engine).upgrade(None, "head")
    async with app.sessions.begin() as session:
        await create_user(session, "admin", PASSWORD, superuser=True)
        editor = await create_user(session, "editor", PASSWORD)
        role = Role(name="Editor")
        session.add(role)
        await session.flush()
        await session.execute(insert(user_roles).values(user_id=editor.id, role_id=role.id))
        await session.execute(
            insert(role_permissions),
            [
                {"role_id": role.id, "permission": f"polls.{permission}"}
                for permission in ("question.read", "question.update", "choice.list")
            ],
        )
    try:
        yield app
    finally:
        await app.engine.dispose()


@pytest.mark.parametrize("polls", ["localized"], indirect=True)
async def test_localized_polls_html(polls):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mount_obox(polls)), base_url="http://test"
    ) as client:
        vi = {"Accept-Language": "en;q=0.2, vi-VN;q=0.9"}
        signin = await client.get("/_obox/auth/login", headers=vi)
        assert signin.status_code == 200
        assert signin.headers["Content-Language"] == "vi-VN"
        assert "Accept-Language" in signin.headers["Vary"]
        assert '<html lang="vi-VN" dir="ltr">' in signin.text
        assert "Đăng nhập" in signin.text
        fallback = await client.get("/_obox", headers={"Accept-Language": "fr, vi;q=0"})
        assert fallback.headers["Content-Language"] == "en"
        assert "Applications" in fallback.text

        headers = await login(client)
        created = await client.post(
            f"/v0{QUESTION}",
            headers=headers | vi,
            json={
                "text": "Favorite season?",
                "pubDate": "2026-12-06T23:00:00",
                "choices": [{"text": "Winter", "votes": 1234}],
            },
        )
        assert created.status_code == 201, created.text
        assert created.json()["pubDate"] == "2026-12-06T23:00:00"
        assert "Content-Language" not in created.headers
        item = f"{QUESTION}/{created.json()['id']}"
        detail = await client.get(item, headers=vi)
        assert detail.status_code == 200, detail.text
        assert "Ngày đăng" in detail.text
        assert "06:00:00" in detail.text
        assert "7 thg 12, 2026" in detail.text
        assert "1.234" in detail.text
        assert "Favorite season?" in detail.text

        edit = await client.get(f"{item}/_edit", headers=vi)
        assert "Cập nhật câu hỏi" in edit.text
        assert 'value="2026-12-06T23:00:00"' in edit.text
        assert 'value="1234"' in edit.text
        rows = await client.post(
            f"{QUESTION}:query",
            headers=vi | {"HX-Request": "true"},
            data={"q": "{}", "partial": "rows"},
        )
        assert rows.status_code == 200, rows.text
        assert rows.headers["Content-Language"] == "vi-VN"
        assert "7 thg 12, 2026" in rows.text
        assert "Chỉnh sửa" in rows.text
        english = await client.get(item)
        assert english.headers["Content-Language"] == "en"
        assert "Back to records" in english.text


@pytest.mark.parametrize("polls", ["read_schema_only"], indirect=True)
async def test_read_schema_only_choices(polls):
    api = f"/v0{QUESTION}"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mount_obox(polls)), base_url="http://test"
    ) as client:
        headers = await login(client)
        fields = {"text": "Favorite color?", "pubDate": "2026-12-06T09:00:00"}
        nested = {"choices": [{"text": "Blue"}]}
        assert (await client.post(api, headers=headers, json=fields | nested)).status_code == 422
        created = await client.post(api, headers=headers, json=fields)
        assert created.status_code == 201, created.text
        question = created.json()
        assert question["choices"] == []
        url = f"{api}/{question['id']}"
        assert (await client.patch(url, headers=headers, json=nested)).status_code == 422
        for path in [f"{QUESTION}/_new", f"{QUESTION}/{question['id']}/_edit"]:
            form = await client.get(path)
            assert form.status_code == 200
            assert 'name="choices"' not in form.text
            assert "data-inline-rows" not in form.text


async def test_question_inline_crud(polls):
    app = mount_obox(polls)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        headers = await login(client)
        new = await client.get(f"{QUESTION}/_new")
        assert new.status_code == 200
        assert "Save and add another" in new.text
        assert "Save and continue editing" in new.text
        rows = new.text.split("<tbody data-inline-rows>")[1].split("</tbody>")[0]
        assert rows.count("data-inline-row") == 2
        assert rows.count('name="inline.choices.votes"') == 2
        assert "Add another Choice" in new.text
        form = {
            "_csrf": headers["X-CSRF-Token"],
            "text": "Favorite season?",
            "pub_date": "2026-12-06T09:00",
        }
        created = await client.post(
            f"{QUESTION}/_new",
            data={
                **form,
                "inline.choices.id": ["", "", ""],
                "inline.choices.text": ["Winter", "Summer", ""],
                "inline.choices.votes": ["5", "0", "0"],
            },
        )
        assert created.status_code == 303, created.text
        assert created.headers["Location"] == f"{QUESTION}/1"
        assert (await client.get(f"{CHOICE}/1")).json()["votes"] == 5
        detail = await client.get(f"{QUESTION}/1")
        assert detail.status_code == 200
        assert '<div class="card-body d-grid gap-3">' in detail.text
        assert '<dt class="form-label">Pub Date</dt>' in detail.text
        assert 'aria-label="Choices"' in detail.text
        assert '<td class="record-value">Winter</td>' in detail.text
        assert '<td class="record-value">5</td>' in detail.text
        assert 'name="text"' not in detail.text
        assert "data-inline-add" not in detail.text

        changed = await client.post(
            f"{QUESTION}/1/_edit",
            data={
                **form,
                "_save": "update",
                "inline.choices.id": ["1", "2", ""],
                "inline.choices.text": ["Spring", "Summer", "Autumn"],
                "inline.choices.votes": ["9", "0", "0"],
                "inline.choices.delete": "2",
            },
        )
        assert changed.status_code == 303, changed.text
        assert changed.headers["Location"] == f"{QUESTION}/1/_edit"
        choices = (await client.get(CHOICE)).json()["data"]
        assert {(row["text"], row["votes"]) for row in choices} == {("Spring", 9), ("Autumn", 0)}
        unrelated = await client.post(
            f"{QUESTION}/_new",
            data={
                **form,
                "_save": "create",
                "text": "Another question",
                "inline.choices.id": "",
                "inline.choices.text": "Other",
                "inline.choices.votes": "0",
            },
        )
        assert unrelated.status_code == 303
        assert unrelated.headers["Location"] == f"{QUESTION}/_new"
        by_text = {row["text"]: row["id"] for row in (await client.get(CHOICE)).json()["data"]}

        invalid = await client.post(
            f"{QUESTION}/1/_edit",
            data={
                **form,
                "text": "Rejected",
                "inline.choices.id": ["1", str(by_text["Autumn"])],
                "inline.choices.text": ["Would change", "   "],
                "inline.choices.votes": ["2", "1"],
            },
        )
        assert invalid.status_code == 422, invalid.text
        assert "Would change" in invalid.text
        assert (await client.get(f"/v0{QUESTION}/1")).json()["text"] == "Favorite season?"
        assert (await client.get(f"{CHOICE}/1")).json()["text"] == "Spring"
        foreign = await client.post(
            f"{QUESTION}/1/_edit",
            data={
                **form,
                "inline.choices.id": str(by_text["Other"]),
                "inline.choices.text": "Tampered",
                "inline.choices.votes": "3",
            },
        )
        assert foreign.status_code == 422, foreign.text
        assert (await client.get(f"{CHOICE}/{by_text['Other']}")).json()["text"] == "Other"

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as editor:
            token = (await login(editor, "editor"))["X-CSRF-Token"]
            edit = await editor.get(f"{QUESTION}/1/_edit")
            assert edit.status_code == 200
            assert "Save and add another" not in edit.text
            assert "Save and continue editing" in edit.text
            denied = await editor.post(
                f"{QUESTION}/1/_edit",
                data={
                    **form,
                    "_csrf": token,
                    "text": "Forbidden change",
                    "inline.choices.id": "1",
                    "inline.choices.text": "No access",
                    "inline.choices.votes": "0",
                },
            )
            assert denied.status_code == 403, denied.text
            assert (await client.get(f"/v0{QUESTION}/1")).json()["text"] == "Favorite season?"

        confirmation = await client.get(f"{QUESTION}/1/_delete")
        assert confirmation.status_code == 200
        assert '<div class="card-body d-grid gap-3">' in confirmation.text
        assert "Favorite season?" in confirmation.text
        assert "Choices will also be deleted." in confirmation.text
        assert '<td class="record-value">Spring</td>' in confirmation.text
        assert 'name="inline.choices.delete"' not in confirmation.text
        assert 'name="text"' not in confirmation.text
        removed = await client.post(f"{QUESTION}/1/_delete", data={"_csrf": form["_csrf"]})
        assert removed.status_code == 303, removed.text
        assert (await client.get(f"/v0{QUESTION}/1")).status_code == 404
        assert [row["text"] for row in (await client.get(CHOICE)).json()["data"]] == ["Other"]


async def test_question_inline_schema_api(polls):
    api = f"/v0{QUESTION}"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mount_obox(polls)), base_url="http://test"
    ) as client:
        headers = await login(client)
        created = await client.post(
            api,
            headers=headers,
            json={
                "text": "Favorite color?",
                "pubDate": "2026-12-06T09:00:00",
                "choices": [{"text": " Blue "}, {"text": "Green"}],
            },
        )
        assert created.status_code == 201, created.text
        question = created.json()
        url = f"{api}/{question['id']}"
        blue, green = question["choices"]
        assert blue == {"id": blue["id"], "text": "Blue", "votes": 0}

        changed = await client.patch(url, headers=headers, json={"text": "Pick a color"})
        assert changed.status_code == 200, changed.text
        assert changed.json()["choices"] == [blue, green]

        invalid = await client.patch(
            url, headers=headers, json={"text": "Invalid", "choices": [{"text": "  "}]}
        )
        assert invalid.status_code == 422, invalid.text
        assert (await client.get(url)).json() == changed.json()

        foreign = await client.patch(
            url,
            headers=headers,
            json={"text": "Invalid", "choices": [{"id": -1, "text": "Unknown choice"}]},
        )
        assert foreign.status_code == 422, foreign.text
        assert (await client.get(url)).json() == changed.json()

        replaced = await client.patch(
            url,
            headers=headers,
            json={"choices": [{**blue, "text": "Navy"}, {"text": "Orange"}]},
        )
        assert replaced.status_code == 200, replaced.text
        navy, orange = replaced.json()["choices"]
        assert navy == {**blue, "text": "Navy"}
        assert orange["text"] == "Orange"
        assert (await client.get(f"{CHOICE}/{green['id']}")).status_code == 404

        contract = (await client.get("/openapi.json")).json()
        create = contract["paths"][api]["post"]["requestBody"]
        schema = create["content"]["application/json"]["schema"]
        assert schema["properties"]["choices"]["items"]["$ref"] == "#/$defs/ChoiceSchema"


@pytest.mark.skipif(not os.getenv("OBOX_BROWSER"), reason="set OBOX_BROWSER=1")
async def test_question_inline_browser(polls):
    from playwright.async_api import async_playwright, expect

    async with serve(polls) as url, async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel=os.getenv("OBOX_CHROMIUM_CHANNEL"))
        page = await browser.new_page()
        page.set_default_timeout(6000)
        await page.add_init_script("window.documentSentinel = crypto.randomUUID();")
        await page.goto(url + "/_obox")
        sentinel = await page.evaluate("window.documentSentinel")
        await page.get_by_role("link", name="Sign in", exact=True).click()
        await page.get_by_label("Username").fill("admin")
        await page.get_by_label("Password").fill(PASSWORD)
        await page.get_by_role("button", name="Sign in").click()
        assert await page.evaluate("window.documentSentinel") == sentinel, "login"
        await (
            page.get_by_role("navigation", name="Applications")
            .get_by_role("link", name="Polls")
            .click()
        )
        await page.get_by_role("link", name="Question", exact=True).click()
        assert await page.evaluate("window.documentSentinel") == sentinel, "open grid"
        await page.get_by_role("link", name="New record").click()
        await page.get_by_label("Text", exact=True).fill("Choose a color")
        await page.get_by_label("Pub Date").fill("2026-12-06T09:00")
        choices = page.get_by_role("textbox", name="Choice text")
        await expect(choices).to_have_count(2)
        await expect(page.get_by_role("spinbutton", name="Choice votes").first).to_have_value("0")
        await choices.first.fill("Blue")
        assert await page.evaluate("window.documentSentinel") == sentinel, "open form"
        add = page.get_by_role("button", name="Add another Choice")
        await add.click()
        await choices.last.fill("Green")
        async with page.expect_response(lambda response: response.url.endswith("/_edit")) as edit:
            assert await add.locator(".ti-plus").evaluate("""async icon => {
                const glyph = getComputedStyle(icon, '::before').content.slice(1, -1);
                return glyph.length === 1 &&
                    (await document.fonts.load('16px tabler-icons', glyph)).length > 0;
            }""")
            await page.get_by_role("button", name="Save and continue editing").click()
            assert await page.evaluate("window.documentSentinel") == sentinel, "save new record"
        assert (await edit.value).ok
        await expect(page).to_have_url(url + f"{QUESTION}/1/_edit")
        await expect(choices).to_have_count(2)
        assert await page.evaluate("window.documentSentinel") == sentinel, "open edit form"
        await choices.first.fill("Orange")
        await page.get_by_role("checkbox", name="Remove", exact=True).last.check()
        await page.get_by_role("button", name="Save", exact=True).click()
        table = page.get_by_role("table", name="Choices")
        await expect(table.get_by_role("columnheader", name="Choice text")).to_be_visible()
        await expect(table.get_by_role("cell", name="Orange", exact=True)).to_be_visible()
        await expect(page.get_by_text("Green", exact=True)).to_have_count(0)
        assert await page.evaluate("window.documentSentinel") == sentinel
        await page.get_by_role("link", name="Edit", exact=True).click()
        await page.get_by_label("Text", exact=True).fill("Pick another color")
        await page.get_by_role("button", name="Save and add another").click()
        await expect(page).to_have_url(url + f"{QUESTION}/_new")
        await expect(page.get_by_label("Text", exact=True)).to_have_value("")
        assert await page.evaluate("window.documentSentinel") == sentinel
        await browser.close()
