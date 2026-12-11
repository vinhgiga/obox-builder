import asyncio
from datetime import UTC, datetime

import httpx
import pytest
from obox.apps.registry import Registry
from obox.conf import Settings
from obox.contrib.auth.models import Role, User, role_permissions, user_roles
from obox.contrib.history.models import history_table
from obox.migrations import Migrations
from obox.resource.meta import Resource
from sqlalchemy import Insert, event, insert, inspect, select, update

from tests.fixture_app.models import Article, Notice
from tests.fixture_app.views import ArticleResource, NoticeView
from tests.test_foundation import API, HTML, login

NOTICE = f"{API}/notice"
ARTICLE = f"{API}/article"


async def article(client, headers, **overrides):
    author = await client.post(f"{API}/author", json={"displayName": "Alice"}, headers=headers)
    assert author.status_code == 201, author.text
    return await client.post(
        ARTICLE,
        headers=headers,
        json={
            "authorId": author.json()["id"],
            "createdAt": "2026-12-07T00:00:00",
            "title": "<script>First</script>",
            **overrides,
        },
    )


async def test_history_attribution_atomicity_and_concurrent_updates(framework, framework_app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=framework_app), base_url="http://test"
    ) as client:
        headers = await login(client)
        created = await article(client, headers)
        assert created.status_code == 201, created.text
        record = f"{ARTICLE}/{created.json()['id']}"
        path = f"{record}/history"

        def reject_history(_connection, clause, *_):
            if isinstance(clause, Insert) and clause.table is history_table:
                raise RuntimeError("history insert failed after the statement executed")

        event.listen(framework.engine.sync_engine, "after_execute", reject_history)
        try:
            result = await client.patch(record, headers=headers, json={"title": "Rollback"})
        finally:
            event.remove(framework.engine.sync_engine, "after_execute", reject_history)
        assert result.status_code == 500, result.text
        assert (await client.get(record)).json()["title"] == "<script>First</script>"

        result = await client.patch(
            record, headers=headers, json={"title": "<script>First</script>"}
        )
        assert result.status_code == 200, result.text
        updates = await asyncio.gather(
            client.patch(record, headers=headers, json={"title": "Second"}),
            client.patch(record, headers=headers, json={"title": "Third"}),
        )
        assert all(result.status_code == 200 for result in updates), [r.text for r in updates]
        page = await client.get(path)
        assert page.status_code == 200, page.text
        latest, earlier, original = page.json()["data"]
        assert original["action"] == "create"
        assert original["at"].endswith("Z")
        assert original["requestId"] == created.headers["X-Request-ID"]
        assert original["source"] == "api"
        assert original["recordId"] == str(created.json()["id"])
        assert original["changes"] == {
            "title": {"new": "<script>First</script>"},
            "score": {"new": 0},
            "keywords": {"new": []},
            "authorId": {"new": created.json()["authorId"]},
        }
        assert earlier["changes"]["title"]["old"] == "<script>First</script>"
        assert latest["changes"]["title"]["old"] == earlier["changes"]["title"]["new"]
        assert (await client.get(record)).json()["title"] == latest["changes"]["title"]["new"]
        assert {entry["requestId"] for entry in (latest, earlier)} == {
            result.headers["X-Request-ID"] for result in updates
        }
        assert latest["actor"]["type"] == "user"
        assert latest["actor"]["id"]
        async with framework.sessions.begin() as session:
            await session.execute(
                update(User).where(User.username == "admin").values(username="Renamed")
            )
        assert (await client.get(path)).json()["data"][0]["actor"]["label"] == "admin"

        result = await client.patch(record, headers=headers, json={"title": "x" * 16_384})
        assert result.status_code == 200, result.text
        truncated = (await client.get(path)).json()["data"][0]["changes"]["title"]["new"]
        assert truncated == {"truncated": True, "bytes": 16_386}


async def test_history_permissions_and_reused_record_id(framework, framework_app):
    transport = httpx.ASGITransport(app=framework_app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as admin,
        httpx.AsyncClient(transport=transport, base_url="http://test") as reader,
    ):
        csrf = (await reader.get("/v0/auth/csrf")).json()["csrfToken"]
        created = await reader.post(
            NOTICE, headers={"X-CSRF-Token": csrf}, json={"displayTitle": "Original"}
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["id"]
        notice = f"{NOTICE}/{item_id}"
        path = f"{notice}/history"
        assert (await reader.get(path)).status_code == 401
        await login(reader, "reader")
        assert (await reader.get(path)).status_code == 403

        async with framework.sessions.begin() as session:
            user_id = await session.scalar(select(User.id).where(User.username == "reader"))
            role = Role(name="History reader")
            session.add(role)
            await session.flush()
            await session.execute(insert(user_roles), {"role_id": role.id, "user_id": user_id})
            await session.execute(
                insert(role_permissions),
                [
                    {"role_id": role.id, "permission": f"fixture_app.{name}.history"}
                    for name in ("notice", "article")
                ],
            )
        first = (await reader.get(path)).json()["data"][0]
        assert first["actor"] == {"type": "anonymous", "id": None, "label": None}
        assert first["source"] == "public"
        assert first["requestId"] == created.headers["X-Request-ID"]
        assert first["changes"] == {"displayTitle": {"new": "Original"}}

        headers = await login(admin)
        assert (await admin.delete(notice, headers=headers)).status_code == 204
        deleted = (await reader.get(path)).json()["data"]
        assert [entry["action"] for entry in deleted] == ["delete", "create"]
        assert deleted[0]["changes"] == {"displayTitle": {"old": "Original"}}

        async with framework.sessions.begin() as session:
            session.add(Notice(id=item_id, title_text="Replacement"))
        assert (await reader.get(path)).json() == {"data": [], "meta": {"nextBefore": None}}
        updated = await admin.patch(notice, headers=headers, json={"displayTitle": "Current"})
        assert updated.status_code == 200, updated.text
        assert (await admin.delete(notice, headers=headers)).status_code == 204
        assert [entry["action"] for entry in (await reader.get(path)).json()["data"]] == [
            "delete",
            "update",
        ]

        created = await article(admin, headers)
        assert created.status_code == 201, created.text
        scoped = f"{ARTICLE}/{created.json()['id']}"
        assert (await reader.get(f"{scoped}/history")).status_code == 200
        assert (await admin.delete(scoped, headers=headers)).status_code == 204
        assert (await reader.get(f"{scoped}/history")).status_code == 404
        assert (await admin.get(f"{scoped}/history")).json()["data"][0]["action"] == "delete"
        hidden = await article(admin, headers, score=-1)
        assert hidden.status_code == 201, hidden.text
        assert (await admin.get(f"{ARTICLE}/{hidden.json()['id']}/history")).status_code == 404
        assert (await admin.get(f"{NOTICE}/99999/history")).status_code == 404


async def test_history_pagination_html_and_current_fields(framework, framework_app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=framework_app), base_url="http://test"
    ) as client:
        headers = await login(client)
        created = await article(client, headers)
        assert created.status_code == 201, created.text
        item_id = created.json()["id"]
        path = f"{ARTICLE}/{item_id}/history"
        html = f"{HTML}/article/{item_id}/history"
        async with framework.sessions.begin() as session:
            await session.execute(
                insert(history_table),
                [
                    {
                        "resource": "fixture_app.article",
                        "record_id": str(item_id),
                        "action": "update",
                        "at": datetime.now(UTC),
                        "source": "api",
                        "request_id": f"request-{index}",
                        "changes": {"title": {"old": str(index), "new": str(index + 1)}},
                    }
                    for index in range(51)
                ],
            )
        resource = next(
            page.resource for page in framework.registry.pages if page.name == "article"
        )
        resource.history.remove("score")
        page = (await client.get(path)).json()
        assert len(page["data"]) == 50
        cursor = page["meta"]["nextBefore"]
        assert [entry["id"] for entry in page["data"]] == sorted(
            (entry["id"] for entry in page["data"]), reverse=True
        )
        assert page["data"][-1]["id"] == cursor
        tail = (await client.get(path, params={"before": cursor})).json()
        assert len(tail["data"]) == 2
        assert tail["meta"]["nextBefore"] is None
        assert "score" not in tail["data"][-1]["changes"]
        assert (await client.get(path, params={"before": "invalid"})).status_code == 400
        assert (await client.get(path, params={"before": 2**63})).status_code == 400
        assert (await client.get(path, params={"before": 1})).json()["data"] == []

        detail = await client.get(f"{HTML}/article/{item_id}")
        assert f'hx-get="{html}"' in detail.text
        first = await client.get(html, headers={"HX-Request": "true"})
        assert first.status_code == 200, first.text
        assert f'?before={cursor}' in first.text
        older = await client.get(html, headers={"HX-Request": "true"}, params={"before": cursor})
        assert "&lt;script&gt;First&lt;/script&gt;" in older.text
        assert "<script>First</script>" not in older.text
        assert "Load more" not in older.text


@pytest.mark.parametrize("legacy_history", [False, True])
async def test_history_upgrade_keeps_existing_records(framework, framework_app, legacy_history):
    migrations = Migrations(framework.registry, framework.engine)
    await migrations.downgrade("history", "base")
    await migrations.downgrade("auth", "obox_auth_0002")
    async with framework.engine.connect() as connection:
        assert not await connection.run_sync(lambda conn: inspect(conn).has_table("obox_history"))
    async with framework.sessions.begin() as session:
        item = Notice(title_text="Before 0.3")
        session.add(item)
        await session.flush()
        record = f"{NOTICE}/{item.id}"
    await migrations.upgrade("auth", "head")
    if legacy_history:
        async with framework.engine.begin() as connection:
            await connection.run_sync(history_table.create)
            await connection.execute(
                insert(history_table).values(
                    resource="fixture_app.notice",
                    record_id=str(item.id),
                    action="create",
                    at=datetime.now(UTC),
                    source="api",
                    request_id="legacy-request",
                    changes={"title_text": {"new": "Before 0.3"}},
                )
            )
    await migrations.upgrade("history", "head")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=framework_app), base_url="http://test"
    ) as client:
        headers = await login(client)
        existing = await client.get(f"{record}/history")
        assert existing.status_code == 200, existing.text
        assert [entry["requestId"] for entry in existing.json()["data"]] == (
            ["legacy-request"] if legacy_history else []
        )
        updated = await client.patch(record, headers=headers, json={"displayTitle": "After 0.3"})
        assert updated.status_code == 200, updated.text
        entries = (await client.get(f"{record}/history")).json()["data"]
        assert entries[0]["changes"] == {"displayTitle": {"old": "Before 0.3", "new": "After 0.3"}}


@pytest.mark.parametrize("fields", [["missing"], ["secret"], ["tags"], ["title", "title"]])
def test_history_rejects_invalid_columns(monkeypatch, fields):
    monkeypatch.setattr(ArticleResource, "history", fields)
    with pytest.raises(ValueError, match="history requires distinct readable columns"):
        Resource(Article, ArticleResource, "fixture_app.article")


def test_history_route_cannot_be_public(monkeypatch):
    monkeypatch.setattr(NoticeView, "public_apis", ["history"])
    with pytest.raises(ValueError, match="history cannot be public"):
        Registry(
            Settings(
                apps=["obox.contrib.auth", "obox.contrib.history", "tests.fixture_app"],
                _env_file=None,
            )
        )


def test_history_requires_extension():
    with pytest.raises(ValueError, match=r"history requires a provider in Settings\.apps"):
        Registry(Settings(apps=["obox.contrib.auth", "tests.fixture_app"], _env_file=None))


def test_history_app_requires_auth():
    with pytest.raises(ValueError, match=r"Unknown app dependency 'obox\.contrib\.auth'"):
        Registry(Settings(apps=["obox.contrib.history"], _env_file=None))
