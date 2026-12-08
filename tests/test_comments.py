import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from obox import Obox
from obox.apps.registry import Registry
from obox.conf import Settings
from obox.contrib.auth import create_user
from obox.contrib.auth.models import Role, User, role_permissions, user_roles
from obox.contrib.comments.models import Comment, Discussion, Follow, Notification, Reaction
from obox.contrib.comments.service import collect_notifications
from obox.contrib.files.models import File
from obox.contrib.jobs.models import Task
from obox.migrations import Migrations
from sqlalchemy import delete, func, insert, select, update

from tests.comments_app.models import Entry
from tests.comments_app.views import EntryResource, EntryView
from tests.conftest import POSTGRES, mount_obox, serve
from tests.test_files import PNG, PNG_SIZE, append
from tests.test_foundation import PASSWORD, login

ENTRY = uuid4()
EXCLUSIVE = uuid4()
API = f"/v0/comments_app/entry/{ENTRY}"
THREAD = f"{API}/comments"
HTML = f"/comments_app/entry/{ENTRY}"
FEED = "/v0/_obox/comments"
INBOX = "/_obox/notifications"
FILES = "/_obox/files/comments_app/entry/comments"
FRAGMENT = {"X-Obox-Comments-Fragment": "true"}
APPS = [
    "obox.contrib.auth",
    "obox.contrib.history",
    "obox.contrib.files",
    "obox.contrib.comments",
    "obox.contrib.jobs",
    "tests.comments_app",
]


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgresql",
            marks=pytest.mark.skipif(not POSTGRES, reason="set OBOX_TEST_DATABASE_URL"),
        ),
    ]
)
async def comments_app(tmp_path, request):
    app = Obox(
        Settings(
            apps=APPS,
            secure_cookies=False,
            media_root=tmp_path / "media",
            supported_locales=["vi"],
            database_url=POSTGRES
            if request.param == "postgresql"
            else f"sqlite:///{tmp_path / 'comments.db'}",
        )
    )
    migrations = Migrations(app.registry, app.engine)
    await migrations.upgrade(None, "head")
    async with app.engine.begin() as connection:
        await connection.run_sync(Entry.__table__.create)
    async with app.sessions.begin() as session:
        session.add_all([Entry(id=ENTRY, title="Shared"), Entry(id=EXCLUSIVE, title="Exclusive")])
        await create_user(session, "admin", PASSWORD, superuser=True)
        for username, write in [("reader", False), ("writer", True), ("outsider", True)]:
            user = await create_user(session, username, PASSWORD)
            role = Role(name=username)
            session.add(role)
            await session.flush()
            await session.execute(insert(user_roles), {"user_id": user.id, "role_id": role.id})
            permissions = ["files.attachment.access"]
            for resource in ("entry", "api_only", "html_only"):
                permissions.append(f"comments_app.{resource}.comments")
                if write:
                    permissions.append(f"comments_app.{resource}.comment")
            await session.execute(
                insert(role_permissions),
                [{"role_id": role.id, "permission": name} for name in permissions],
            )
    try:
        await migrations.check()
        yield app
    finally:
        if request.param == "postgresql":
            async with app.engine.begin() as connection:
                await connection.run_sync(Entry.__table__.drop)
            for label in ("jobs", "comments", "files", "history", "auth"):
                await migrations.downgrade(label, "base")
        await app.engine.dispose()


def client(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mount_obox(app)), base_url="http://test"
    )


async def users(app):
    async with app.sessions() as session:
        return dict((await session.execute(select(User.username, User.id))).tuples().all())


def test_comments_registry(monkeypatch):
    registry = Registry(Settings(apps=[name for name in APPS if name != "obox.contrib.files"]))
    assert not registry.files_enabled
    assert "comments_app.entry.comment" in registry.permissions
    monkeypatch.setattr(EntryResource, "comments", False)
    with pytest.raises(ValueError, match="comments route requires comments = True"):
        Registry(Settings(apps=APPS))
    monkeypatch.setattr(EntryResource, "comments", True)
    monkeypatch.setattr(EntryView, "public_apis", ["comments"])
    with pytest.raises(ValueError, match="comments cannot be public"):
        Registry(Settings(apps=APPS))


async def test_comments_openapi_and_router_prefix(comments_app):
    app = FastAPI()
    app.include_router(comments_app.router, prefix="/work")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as browser:
        spec = (await browser.get("/openapi.json")).json()["paths"]
        route = spec["/work/v0/comments_app/entry/{item_id}/comments"]
        before = next(item for item in route["get"]["parameters"] if item["name"] == "before")
        assert before["schema"]["anyOf"][0]["type"] == "integer"
        assert "201" in route["post"]["responses"]
        csrf = (await browser.get("/work/v0/auth/csrf")).json()["csrfToken"]
        assert (
            await browser.post(
                "/work/v0/auth/login",
                headers={"X-CSRF-Token": csrf},
                json={"username": "admin", "password": PASSWORD},
            )
        ).status_code == 204
        detail = await browser.get(f"/work{HTML}?comments", headers={"Accept-Language": "vi"})
        assert f'/work{HTML}/comments"' in detail.text
        assert "Bình luận" in detail.text


async def test_thread_permissions_replies_and_inbox(comments_app):
    ids = await users(comments_app)
    async with (
        client(comments_app) as admin,
        client(comments_app) as reader,
        client(comments_app) as writer,
        client(comments_app) as outsider,
    ):
        assert (await admin.get(THREAD)).status_code == 401
        admin_csrf = await login(admin)
        reader_csrf = await login(reader, "reader")
        writer_csrf = await login(writer, "writer")
        await login(outsider, "outsider")
        assert (await reader.get(HTML)).status_code == 403
        assert (await reader.get(f"{HTML}/comments")).status_code == 200
        assert (await outsider.get(THREAD)).status_code == 404
        assert (await reader.get(f"{THREAD}/mentions")).status_code == 403
        assert (
            await reader.post(THREAD, headers=reader_csrf, json={"text": "Denied"})
        ).status_code == 403
        assert (await writer.post(THREAD, json={"text": "Missing CSRF"})).status_code == 403
        suggestions = (await writer.get(f"{THREAD}/mentions")).json()
        assert {item["username"] for item in suggestions} == {"admin", "reader", "writer"}
        invalid = await writer.post(
            THREAD, headers=writer_csrf, json={"text": f"@[{ids['outsider']}]"}
        )
        assert invalid.status_code == 422
        assert (
            await reader.put(f"{API}/following", headers=reader_csrf, json={"level": "all"})
        ).status_code == 200
        response = await writer.post(
            THREAD, headers=writer_csrf, json={"text": f"Original @[{ids['reader']}]"}
        )
        assert response.status_code == 201, response.text
        root = response.json()["id"]
        path = f"{THREAD}/{root}"
        assert response.json()["mentioned"][str(ids["reader"])]["username"] == "reader"
        assert (await reader.get(f"{INBOX}/count")).json() == {"unread": 1}
        assert (await writer.get(f"{INBOX}/count")).json() == {"unread": 0}
        # A reader with no detail permission can open the standalone comments page.
        inbox = await reader.get(INBOX)
        assert "Original @reader" in inbox.text
        notice = await reader.post(f"{INBOX}/1/read", headers={**reader_csrf, **FRAGMENT})
        assert notice.json() == {"location": f"{HTML}/comments"}

        emoji = "%F0%9F%91%8D"
        for _ in range(2):
            assert (
                await admin.put(f"{path}/reactions/{emoji}", headers=admin_csrf)
            ).status_code == 204
        assert (await admin.put(f"{path}/resolved", headers=admin_csrf)).status_code == 204
        assert (await admin.get(THREAD)).json()["data"] == []
        resolved = (await admin.get(THREAD, params={"status": "resolved"})).json()["data"][0]
        assert resolved["reactions"] == [{"emoji": "👍", "count": 1, "reacted": True}]
        assert (
            await admin.post(THREAD, headers=admin_csrf, json={"text": "FAQ", "parentId": root})
        ).status_code == 409
        assert (await admin.delete(f"{path}/resolved", headers=admin_csrf)).status_code == 204
        reply = (
            await admin.post(
                THREAD, headers=admin_csrf, json={"text": "Find this reply", "parentId": root}
            )
        ).json()
        assert (await admin.get(THREAD, params={"q": "this reply"})).json()["data"][0]["replies"][
            0
        ]["id"] == reply["id"]
        assert (await writer.get(f"{INBOX}/count")).json() == {"unread": 1}
        assert (
            await writer.patch(
                path, headers=writer_csrf, json={"text": f"Edited @[{ids['reader']}]"}
            )
        ).json()["editedAt"]
        assert (await reader.get(f"{INBOX}/count")).json() == {"unread": 1}
        assert (
            await writer.patch(
                path, headers=writer_csrf, json={"text": f"Edited @[{ids['admin']}]"}
            )
        ).status_code == 200
        assert (await admin.get(f"{INBOX}/count")).json() == {"unread": 1}
        assert (await writer.delete(path, headers=writer_csrf)).status_code == 204
        remaining = (await admin.get(THREAD)).json()["data"][0]
        assert remaining["deleted"]
        assert not remaining["text"]
        assert not remaining["reactions"]
        assert (
            await admin.delete(f"{THREAD}/{reply['id']}", headers=admin_csrf)
        ).status_code == 204
        assert (await admin.get(THREAD)).json()["data"] == []
        assert (
            await reader.put(f"{API}/following", headers=reader_csrf, json={"level": "none"})
        ).status_code == 200
        assert (
            await admin.post(THREAD, headers=admin_csrf, json={"text": f"Muted @[{ids['reader']}]"})
        ).status_code == 201
        assert (await reader.get(f"{INBOX}/count")).json() == {"unread": 1}


async def test_comment_files_hook_and_cleanup(comments_app):
    async with client(comments_app) as admin, client(comments_app) as writer:
        csrf = await login(admin)
        other_csrf = await login(writer, "writer")
        response = await admin.post(
            FILES,
            headers=csrf,
            json={"filename": "photo.png", "size": PNG_SIZE, "recordId": str(ENTRY)},
        )
        assert response.status_code == 201, response.text
        key = response.json()["id"]
        assert (await append(admin, csrf, f"{FILES}/{key}", 0, PNG)).status_code == 200
        assert (
            await writer.post(THREAD, headers=other_csrf, json={"text": "", "attachments": [key]})
        ).status_code == 422
        failure = await admin.post(
            THREAD, headers=csrf, json={"text": "rollback: everything", "attachments": [key]}
        )
        assert failure.status_code == 500
        async with comments_app.sessions() as session:
            assert await session.scalar(select(func.count()).select_from(Comment)) == 0
            assert await session.scalar(select(func.count()).select_from(Follow)) == 0
            assert await session.scalar(select(func.count()).select_from(Task)) == 0
        response = await admin.post(THREAD, headers=csrf, json={"text": "", "attachments": [key]})
        assert response.status_code == 201, response.text
        assert response.json()["attachments"][0]["id"] == key
        assert (await writer.get(f"{FILES}/{key}?preview=1")).content == PNG
        assert (
            await writer.get(f"/_obox/files/comments_app/api_only/comments/{key}")
        ).status_code == 404
        assert (await admin.get(f"{HTML}?comments")).status_code == 200
        fragment = await admin.get(f"{HTML}/comments", headers=FRAGMENT)
        assert fragment.status_code == 200
        assert "photo.png" in fragment.text
        assert (
            await admin.delete(f"/v0/comments_app/removal/{ENTRY}", headers=csrf)
        ).status_code == 204
        assert (await writer.get(f"{FILES}/{key}")).status_code == 404
        async with comments_app.sessions() as session:
            assert await session.scalar(select(File.status)) == "retired"
            assert await session.scalar(select(func.count()).select_from(Discussion)) == 0
            assert await session.scalar(select(func.count()).select_from(Task)) == 1


async def test_feed_paginates_scoped_uuid_records_and_api_only_notices(comments_app):
    ids = await users(comments_app)
    async with (
        client(comments_app) as admin,
        client(comments_app) as outsider,
        client(comments_app) as reader,
    ):
        csrf = await login(admin)
        await login(outsider, "outsider")
        reader_csrf = await login(reader, "reader")
        exclusive_thread = f"/v0/comments_app/api_only/{EXCLUSIVE}/comments"
        posted = await admin.post(
            exclusive_thread, headers=csrf, json={"text": f"API only @[{ids['reader']}]"}
        )
        assert posted.status_code == 201, posted.text
        notice = await reader.post(f"{INBOX}/1/read", headers={**reader_csrf, **FRAGMENT})
        assert notice.json() == {"location": ""}
        assert "API only @reader" in (await reader.get(INBOX)).text
        async with comments_app.sessions.begin() as session:
            hidden = Discussion(
                resource="comments_app.entry", table_name=Entry.__tablename__, record_id=str(ENTRY)
            )
            session.add(hidden)
            await session.flush()
            visible = await session.scalar(
                select(Discussion.id).where(Discussion.resource == "comments_app.api_only")
            )
            now = datetime.now(UTC)
            await session.execute(
                insert(Comment),
                [
                    {
                        "discussion_id": discussion,
                        "author_id": ids["admin"],
                        "text": "bulk match",
                        "attachments": [],
                        "created_at": now,
                    }
                    for discussion in [*[visible] * 51, *[hidden.id] * 102]
                ],
            )
            role_id = await session.scalar(select(Role.id).where(Role.name == "reader"))
            await session.execute(
                delete(role_permissions).where(
                    role_permissions.c.role_id == role_id,
                    role_permissions.c.permission == "comments_app.api_only.comments",
                )
            )
        unavailable = (await reader.get(INBOX)).text
        assert "This record is unavailable." in unavailable
        assert "API only" not in unavailable
        first = (await outsider.get(FEED, params={"q": "bulk match"})).json()
        assert len(first["data"]) == 50
        assert {row["resource"] for row in first["data"]} == {"comments_app.api_only"}
        second = (
            await outsider.get(
                FEED, params={"q": "bulk match", "before": first["meta"]["nextBefore"]}
            )
        ).json()
        assert len(second["data"]) == 1
        assert second["meta"]["nextBefore"] is None
        async with comments_app.sessions.begin() as session:
            await session.execute(
                update(Notification).values(read_at=datetime.now(UTC) - timedelta(days=181))
            )
            assert (
                await collect_notifications(session, datetime.now(UTC) - timedelta(days=180)) == 1
            )


async def test_concurrent_reaction_and_record_delete(comments_app):
    async with client(comments_app) as admin:
        csrf = await login(admin)
        initial = await admin.post(THREAD, headers=csrf, json={"text": "Root"})
        path = f"{THREAD}/{initial.json()['id']}/reactions/%F0%9F%91%8D"
        results = await asyncio.gather(*(admin.put(path, headers=csrf) for _ in range(3)))
        assert [result.status_code for result in results] == [204, 204, 204]
        async with comments_app.sessions() as session:
            assert await session.scalar(select(func.count()).select_from(Reaction)) == 1
        post, deleted = await asyncio.gather(
            admin.post(THREAD, headers=csrf, json={"text": "Racing post"}),
            admin.delete(f"/v0/comments_app/removal/{ENTRY}", headers=csrf),
        )
        assert post.status_code in {201, 404}
        assert deleted.status_code == 204
        async with comments_app.sessions() as session:
            assert await session.scalar(select(func.count()).select_from(Comment)) == 0


@pytest.mark.skipif(not os.getenv("OBOX_BROWSER"), reason="set OBOX_BROWSER")
async def test_browser_comments(comments_app):
    if comments_app.engine.dialect.name != "sqlite":
        pytest.skip("browser exercises the same HTML on both databases")
    playwright_api = pytest.importorskip("playwright.async_api")
    async with serve(comments_app) as http, playwright_api.async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel=os.getenv("OBOX_CHROMIUM_CHANNEL"))
        try:
            page = await browser.new_page(viewport={"width": 1200, "height": 850})
            issues = []
            page.on("pageerror", lambda error: issues.append(str(error)))
            await page.goto(f"{http}/_obox/auth/login")
            await page.get_by_label("Username").fill("admin")
            await page.get_by_label("Password").fill(PASSWORD)
            await page.get_by_role("button", name="Sign in").click()
            await page.wait_for_url(f"{http}/_obox")
            await page.goto(f"{http}{HTML}?comments")
            editor = page.get_by_label("Write a comment")
            await editor.fill("Browsed @rea")
            await page.get_by_role("button", name="@reader").click()
            await page.locator("[data-comment-form] input[data-pick]").set_input_files(
                {"name": "photo.png", "mimeType": "image/png", "buffer": PNG}
            )
            await page.get_by_role("link", name="photo.png").wait_for()
            await editor.press("Control+Enter")
            await (
                page.locator(".comment-text .comment-mention").filter(has_text="@reader").wait_for()
            )
            await page.get_by_role("link", name="History").click()
            await page.locator("#record-history-panel").wait_for(state="visible")
            await page.locator("#record-comments-panel").wait_for(state="hidden")
            await page.set_viewport_size({"width": 420, "height": 850})
            await page.locator("[data-comments-open]").click()
            await page.locator(".comment-text").get_by_text("Browsed", exact=False).wait_for()
            assert (await page.locator("#record-comments-panel").bounding_box())["y"] > (
                await page.locator(".record-form").bounding_box()
            )["y"]
            await page.get_by_role("button", name="Resolve", exact=True).click()
            await page.get_by_text("No comments found.").wait_for()
            await page.get_by_label("Discussion status").select_option("resolved")
            await page.get_by_role("button", name="Reopen").wait_for()
            reader = await browser.new_page(viewport={"width": 420, "height": 850})
            await reader.goto(f"{http}/_obox/auth/login")
            await reader.get_by_label("Username").fill("reader")
            await reader.get_by_label("Password").fill(PASSWORD)
            await reader.get_by_role("button", name="Sign in").click()
            await reader.wait_for_url(f"{http}/_obox")
            await reader.locator("[data-unread]").filter(has_text="1").wait_for()
            await reader.locator("[data-comment-bell] summary").click()
            await reader.get_by_text("Browsed @reader").wait_for()
            await reader.get_by_role("button", name="Open comments").click()
            await reader.wait_for_url(f"{http}{HTML}/comments?status=resolved")
            await reader.locator("[data-unread]").wait_for(state="hidden")
            assert issues == []
        finally:
            await browser.close()
