import asyncio
import base64
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from obox import Obox, Schema
from obox.conf import Settings
from obox.contrib.auth import create_user
from obox.contrib.auth.models import Role, User, role_permissions, user_roles
from obox.contrib.files.models import File
from obox.contrib.files.service import blob_path, collect_files
from obox.migrations import Migrations
from sqlalchemy import insert, select, text, update

from tests.conftest import POSTGRES, mount_obox, serve
from tests.files_app.models import Document
from tests.test_foundation import PASSWORD, login

FILES = "/obox/files/files-app/document/fileIds"
API = "/v0/files-app/document"
HTML = "/files-app/document"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+WnWQAAAAASUVORK5CYII="
)
PNG_SIZE = len(PNG)


@pytest.fixture
def create_only_attachment(request, monkeypatch):
    if not getattr(request, "param", False):
        return
    from tests.files_app.views import DocumentResource

    class DocumentOutput(Schema):
        id: int
        title: str
        file_ids: list[UUID]

    class DocumentCreate(Schema):
        title: str
        other_files: list[UUID]

    monkeypatch.setattr(DocumentResource, "read_schema", DocumentOutput)
    monkeypatch.setattr(DocumentResource, "create_schema", DocumentCreate)


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgresql",
            marks=pytest.mark.skipif(not POSTGRES, reason="set OBOX_TEST_DATABASE_URL"),
        ),
    ]
)
async def files_app(tmp_path, request, create_only_attachment):
    app = Obox(
        Settings(
            apps=[
                "obox.contrib.auth",
                "obox.contrib.history",
                "obox.contrib.files",
                "tests.files_app",
            ],
            database_url=POSTGRES
            if request.param == "postgresql"
            else f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
            media_root=tmp_path / "media",
            secure_cookies=False,
            _env_file=None,
        )
    )
    migrations = Migrations(app.registry, app.engine)
    await migrations.upgrade(None, "head")
    migrations.apps[-1] = replace(migrations.apps[-1], versions=tmp_path / "versions")
    async with app.engine.begin() as connection:
        primary_key = "SERIAL" if request.param == "postgresql" else "INTEGER"
        await connection.execute(
            text(
                f"CREATE TABLE files_app_document (id {primary_key} PRIMARY KEY, "
                "title VARCHAR NOT NULL)"
            )
        )
        await connection.execute(
            text("INSERT INTO files_app_document (id, title) VALUES (100, 'Old')")
        )
    [revision] = await migrations.make("files_app", "attachments")
    assert "sa.JSON()" in revision.read_text(encoding="utf-8")
    await migrations.upgrade("files_app", "head")
    async with app.sessions.begin() as session:
        await create_user(session, "admin", PASSWORD, superuser=True)
        await create_user(session, "reader", PASSWORD)
        user_id = await session.scalar(select(User.id).where(User.username == "reader"))
        role = Role(name="Reader")
        session.add(role)
        await session.flush()
        await session.execute(insert(user_roles), {"role_id": role.id, "user_id": user_id})
        await session.execute(
            insert(role_permissions),
            [
                {"role_id": role.id, "permission": permission}
                for permission in (
                    "files.attachment.access",
                    "files_app.document.read",
                    "files_app.document.create",
                )
            ],
        )
    try:
        yield app
    finally:
        if request.param == "postgresql":
            await migrations.downgrade("files_app", "base")
            async with app.engine.begin() as connection:
                await connection.run_sync(Document.__table__.drop)
            for label in ("files", "history", "auth"):
                await migrations.downgrade(label, "base")
        await app.engine.dispose()


async def start(client, csrf, filename="photo.png", size=PNG_SIZE, **kwargs):
    response = await client.post(
        FILES, headers=csrf, json={"filename": filename, "size": size, **kwargs}
    )
    assert response.status_code == 201, response.text
    return f"{FILES}/{response.json()['id']}"


async def append(client, csrf, path, offset, data):
    return await client.patch(
        path,
        headers={
            **csrf,
            "Upload-Offset": str(offset),
            "Content-Type": "application/offset+octet-stream",
        },
        content=data,
    )


@pytest.mark.parametrize("create_only_attachment", [True], indirect=True)
async def test_upload_field_only_in_create_schema(files_app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mount_obox(files_app)), base_url="http://test"
    ) as client:
        csrf = await login(client)
        path = "/obox/files-create/files-app/document/other_files"
        form = await client.get(f"{HTML}/new")
        assert form.status_code == 200, form.text
        assert f'data-url="{path}"' in form.text
        assert 'name="file_ids"' not in form.text
        payload = {"filename": "photo.png", "size": PNG_SIZE}
        assert (
            await client.post(path, headers=csrf, json=payload | {"recordId": "100"})
        ).status_code == 422
        assert (
            await client.post(path.replace("other_files", "file_ids"), headers=csrf, json=payload)
        ).status_code == 404
        started = await client.post(path, headers=csrf, json=payload)
        assert started.status_code == 201, started.text
        file_id = started.json()["id"]
        upload = f"{path}/{file_id}"
        assert (await append(client, csrf, upload, 0, PNG)).status_code == 200
        assert (await client.get(f"{upload}/state")).json()["status"] == "ready"
        assert (await client.get(upload)).content == PNG

        created = await client.post(
            f"{HTML}/new",
            data={
                "_csrf": csrf["X-CSRF-Token"],
                "title": "Create attachment",
                "other_files": f'["{file_id}"]',
            },
        )
        assert created.status_code == 303, created.text
        item_id = created.headers["location"].rsplit("/", 1)[-1]
        record = await client.get(f"{API}/{item_id}")
        assert record.status_code == 200, record.text
        assert "other_files" not in record.json()
        assert (await client.get(upload)).status_code == 404
        assert (await client.get(f"{upload}/state")).status_code == 404
        async with files_app.sessions() as session:
            file = await session.get(File, UUID(file_id))
            assert file is not None
            assert file.owner_id == item_id


async def test_resume_claim_download_and_cleanup(files_app):
    transport = httpx.ASGITransport(app=mount_obox(files_app))
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as admin,
        httpx.AsyncClient(transport=transport, base_url="http://test") as reader,
    ):
        csrf = await login(admin)
        reader_csrf = await login(reader, "reader")
        assert (await admin.get(f"{API}/100")).json()["fileIds"] == []
        assert (await admin.post(FILES, json={"filename": "a.png", "size": 4})).status_code == 403
        assert (
            await admin.post(FILES, headers=csrf, json={"filename": "a.png", "size": 1025})
        ).status_code == 422
        assert (
            await admin.post(FILES, headers=csrf, json={"filename": "a.svg", "size": 4})
        ).status_code == 422

        first = await start(admin, csrf)
        file_id = first.rsplit("/", 1)[-1]
        assert (await reader.get(f"{first}/state")).status_code == 404
        raced = await asyncio.gather(*(append(admin, csrf, first, 0, PNG[:8]) for _ in range(2)))
        assert sorted(item.status_code for item in raced) == [200, 409]
        assert (await admin.get(f"{first}/state")).json()["offset"] == 8
        path = blob_path(files_app.config.media_root, UUID(file_id))
        path.write_bytes(PNG[:8] + b"uncommitted bytes")
        ready = await append(admin, csrf, first, 8, PNG[8:])
        assert ready.status_code == 200, ready.text
        assert ready.json()["status"] == "ready"
        assert (await admin.get(first)).content == PNG
        preview = await admin.get(f"{first}?preview=1", headers={"Range": "bytes=0-7"})
        assert preview.status_code == 206
        assert preview.content == PNG[:8]

        invalid = await start(admin, csrf, size=3)
        assert (await append(admin, csrf, invalid, 0, b"abc")).status_code == 422
        assert (await admin.get(f"{invalid}/state")).json()["status"] == "failed"
        assert (await admin.get(invalid)).status_code == 404
        assert (
            await reader.post(
                API, headers=reader_csrf, json={"title": "Hijack", "fileIds": [file_id]}
            )
        ).status_code == 422
        assert (
            await admin.post(
                API, headers=csrf, json={"title": "Wrong field", "otherFiles": [file_id]}
            )
        ).status_code == 422

        rejected = await admin.post(
            f"{HTML}/new",
            data={
                "_csrf": csrf["X-CSRF-Token"],
                "title": "Rolled back",
                "file_ids": f'["{file_id}"]',
                "other_files": f'["{uuid4()}"]',
            },
        )
        assert rejected.status_code == 422, rejected.text
        assert "photo.png" in rejected.text
        assert (await admin.get(f"{first}/state")).json()["attached"] is False
        async with files_app.sessions() as session:
            assert (
                await session.scalar(select(Document).where(Document.title == "Rolled back"))
                is None
            )

        second = await start(admin, csrf, filename="second.png")
        second_id = second.rsplit("/", 1)[-1]
        assert (await append(admin, csrf, second, 0, PNG)).status_code == 200
        created = await admin.post(
            API, headers=csrf, json={"title": "restricted", "fileIds": [second_id, file_id]}
        )
        assert created.status_code == 201, created.text
        assert created.json()["fileIds"] == [second_id, file_id]
        item_id = created.json()["id"]
        record = f"{API}/{item_id}"
        assert (await reader.get(first)).status_code == 404
        assert (await admin.put(first, headers=csrf, json={"filename": "renamed.png"})).json()[
            "filename"
        ] == "renamed.png"
        assert "renamed.png" in (await admin.get(f"{HTML}/{item_id}")).text
        dup = await admin.patch(record, headers=csrf, json={"fileIds": [file_id, file_id]})
        assert dup.status_code == 422
        history = (await admin.get(f"{record}/history")).json()["data"]
        assert len(history) == 1
        assert history[0]["changes"]["fileIds"]["new"] == [second_id, file_id]

        updated = await admin.patch(record, headers=csrf, json={"title": "Visible"})
        assert updated.json()["fileIds"] == [second_id, file_id]
        assert (await reader.get(first)).status_code == 200
        assert (
            await reader.put(first, headers=reader_csrf, json={"filename": "blocked.png"})
        ).status_code == 403
        for empty, expected in [(True, 100), (False, item_id)]:
            query = await admin.post(
                f"{API}:query", json={"where": {"fileIds": {"isEmpty": empty}}}
            )
            assert [row["id"] for row in query.json()["data"]] == [expected]
        bad_filter = await admin.post(
            f"{API}:query", json={"where": {"fileIds": {"isEmpty": "yes"}}}
        )
        assert bad_filter.status_code == 400

        cleared = await admin.patch(record, headers=csrf, json={"fileIds": [second_id]})
        assert cleared.json()["fileIds"] == [second_id]
        assert (await admin.get(first)).status_code == 404
        now = datetime.now(UTC)
        async with files_app.sessions.begin() as session:
            await session.execute(update(File).values(updated_at=now - timedelta(days=2)))
        assert (
            await collect_files(
                files_app.sessions, files_app.config.media_root, now - timedelta(days=1)
            )
            == 2
        )
        assert not path.exists()
        assert (await admin.get(second)).status_code == 200
        assert (await admin.delete(record, headers=csrf)).status_code == 204
        assert (await admin.get(second)).status_code == 404


@pytest.mark.skipif(not os.getenv("OBOX_BROWSER"), reason="set OBOX_BROWSER=1")
async def test_attachment_widget_resumes_after_reload(files_app, tmp_path):
    from playwright.async_api import async_playwright, expect

    async with serve(files_app) as url, async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel=os.getenv("OBOX_CHROMIUM_CHANNEL"))
        try:
            page = await browser.new_page()
            await page.goto(f"{url}/obox/auth/login")
            await page.get_by_label("Username").fill("admin")
            await page.get_by_label("Password").fill(PASSWORD)
            await page.get_by_role("button", name="Sign in", exact=True).click()
            await page.wait_for_url(f"{url}/obox")
            await page.goto(f"{url}{HTML}/new")
            widget = page.locator("obox-attachments").first
            upload_url = await widget.get_attribute("data-url")
            assert upload_url == "/obox/files-create/files-app/document/file_ids"
            picker = widget.locator("[data-pick]")
            await page.evaluate("customElements.whenDefined('obox-attachments')")
            original = tmp_path / "first.png"
            original.write_bytes(PNG)
            upload_post = []

            async def interrupt(route):
                if route.request.method == "PATCH":
                    data = route.request.post_data_buffer
                    assert data is not None
                    headers = route.request.headers
                    if headers["upload-offset"] == "0" and not upload_post:
                        upload_post.append(route.request.url)
                        response = await page.request.patch(
                            route.request.url, data=data[:8], headers=headers
                        )
                        assert response.ok, await response.text()
                    await route.fulfill(status=422, json={"error": {"message": "Interrupted"}})
                else:
                    await route.continue_()

            await page.route(f"**{upload_url}/*", interrupt)
            await picker.set_input_files(original)
            await expect(widget.get_by_role("alert")).to_have_text("Interrupted")
            assert len(upload_post) == 1
            await page.unroute(f"**{upload_url}/*", interrupt)
            await page.reload()
            resumed = page.expect_request(
                lambda request: request.method == "PATCH" and request.url == upload_post[0]
            )
            async with resumed as request:
                await picker.set_input_files(original)
            assert (await request.value).headers["upload-offset"] == "8"
            await expect(widget.get_by_role("img", name="first.png")).to_be_visible()
            await expect(widget.locator("li")).to_have_count(1)
            second = tmp_path / "second.png"
            second.write_bytes(PNG)
            await picker.set_input_files(second)
            await expect(widget.locator("li")).to_have_count(2)
            page.once("dialog", lambda dialog: dialog.accept("renamed.png"))
            await widget.get_by_role("button", name="Rename").first.click()
            await expect(widget.get_by_role("link", name="renamed.png")).to_be_visible()
            await widget.get_by_role("button", name="Move up").last.click()
            await page.get_by_label("Title").fill("Browser test")
            await page.get_by_role("button", name="Save", exact=True).click()
            await expect(page.get_by_role("link", name="second.png")).to_be_visible()
            await expect(page.locator("dl a")).to_have_text(["second.png", "renamed.png"])
            await page.goto(f"{url}{HTML}")
            rows = page.locator("[data-grid-row]")
            await expect(rows).to_have_count(2)
            filters = page.locator('[data-menu="filter"]')
            await filters.locator("summary").click()
            await filters.get_by_role("button", name="Add condition", exact=True).click()
            await filters.get_by_label("Filter field").select_option("fileIds")
            await expect(rows).to_have_count(1)
            await expect(rows.first).to_contain_text("Old")
            await filters.get_by_label("Operator").select_option("notEmpty")
            await expect(rows.first).to_contain_text("Browser test")
        finally:
            await browser.close()
