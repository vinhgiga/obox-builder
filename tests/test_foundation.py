import httpx
from obox.contrib.auth.models import Role, role_permissions, user_roles
from obox.core.principal import SUPERUSER_PERMISSION
from obox.migrations import Migrations
from sqlalchemy import insert, inspect, select, text

from tests.fixture_app.models import Article, Author, Notice, Tag, article_tags

PASSWORD = "fixture-password"  # noqa: S105
API = "/v0/fixture-app"
HTML = "/fixture-app"


async def login(
    client: httpx.AsyncClient, username: str = "admin", *, password: str = PASSWORD
) -> dict[str, str]:
    csrf = (await client.get("/v0/auth/csrf")).json()["csrfToken"]
    response = await client.post(
        "/v0/auth/login",
        json={"username": username, "password": password},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 204, response.text
    token = (await client.get("/v0/auth/csrf")).json()["csrfToken"]
    assert token != csrf
    return {"X-CSRF-Token": token}


async def test_generated_routes_and_schema(framework_app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=framework_app), base_url="http://test"
    ) as client:
        assert (await client.get(f"{API}/article")).status_code == 401
        assert (await client.post(f"{API}/notice:query", json={})).status_code == 200
        assert (await client.get(f"{API}/notice")).status_code == 401
        assert (await client.get(f"{HTML}/notice")).status_code == 303
        assert (await client.patch(f"{API}/notice/1", json={})).status_code == 401
        assert (
            await client.post(f"{API}/notice", json={"displayTitle": "Hello"})
        ).status_code == 403
        headers = await login(client)
        result = await client.post(f"{API}/notice", headers=headers, json={"displayTitle": "Hello"})
        assert result.status_code == 201, result.text
        assert result.json() == {"id": 1, "displayTitle": "Hello"}
        assert (
            await client.post(
                f"{API}/notice", headers=headers, json={"id": 2, "displayTitle": "Hi"}
            )
        ).status_code == 422
        query = await client.post(f"{API}/notice:query", json={"where": {"displayTitle": "Hello"}})
        assert query.json()["data"] == [{"id": 1, "displayTitle": "Hello"}]
        assert (await client.get(f"{API}/notice/1")).json()["displayTitle"] == "Hello"
        contract = (await client.get("/openapi.json")).json()
        create = contract["paths"][f"{API}/notice"]["post"]["requestBody"]
        assert set(create["content"]["application/json"]["schema"]["properties"]) == {
            "displayTitle"
        }
        responses = contract["paths"][f"{API}/notice"]["post"]["responses"]
        ref = responses["201"]["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[-1]
        assert set(contract["components"]["schemas"][ref]["properties"]) == {"id", "displayTitle"}
        assert (
            await client.post(f"{API}/article/sync-data", headers=headers, json={"daysBack": 3})
        ).json() == {"days_back": 3, "is_user": 1}
        assert (await client.get("/user")).status_code == 200
        assert (await client.get("/role")).status_code == 200
        anonymous = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=framework_app), base_url="http://test"
        )
        async with anonymous:
            assert (await anonymous.get(f"{HTML}/notice/1")).status_code == 200
            assert (await anonymous.get(f"{HTML}/notice/1/edit")).status_code == 303
            public_token = (await anonymous.get("/v0/auth/csrf")).json()["csrfToken"]
            assert (
                await anonymous.post(
                    f"{API}/notice",
                    json={"displayTitle": "Guest"},
                    headers={"X-CSRF-Token": public_token},
                )
            ).status_code == 201


async def test_query_relations_scope_and_grid(framework, framework_app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=framework_app), base_url="http://test"
    ) as client:
        headers = await login(client)
        author = await client.post(f"{API}/author", json={"displayName": "Alice"}, headers=headers)
        tag = await client.post(f"{API}/tag", json={"label": "Python"}, headers=headers)
        assert author.status_code == tag.status_code == 201
        for title, score, tags in (
            ("Async patterns", 30, [1]),
            ("Scopes", 2, []),
            ("Hidden article", -1, []),
        ):
            created = await client.post(
                f"{API}/article",
                headers=headers,
                json={
                    "title": title,
                    "createdAt": "2026-01-04T07:00:00+07:00",
                    "score": score,
                    "authorId": 1,
                    "keywords": ["async", "python"],
                    "tags": tags,
                },
            )
            assert created.status_code == 201, created.text
        assert "secret" not in created.json()
        assert (await client.get(f"{API}/article/3")).status_code == 404
        query = {
            "where": {
                "AND": [
                    {"tags": {"some": {"label": "Python"}}},
                    {"keywords": {"hasEvery": ["async", "python"]}},
                ]
            },
            "orderBy": [{"author": {"displayName": "asc"}}, {"score": "desc"}],
            "include": {"tags": {"select": {"label": True}}},
            "withTotal": True,
        }
        result = await client.post(f"{API}/article:query", json=query)
        assert result.status_code == 200, result.text
        assert result.json()["meta"]["total"] == 1
        assert result.json()["data"][0]["tags"] == [{"label": "Python"}]
        assert result.json()["data"][0]["tagCount"] == 1
        if framework.engine.dialect.name == "postgresql":
            async with framework.engine.begin() as connection:
                await connection.execute(
                    text(
                        "CREATE INDEX fixture_article_fulltext "
                        "ON fixture_app_article USING gin (to_tsvector('simple', title))",
                    )
                )
        fulltext = await client.post(
            f"{API}/article:query",
            json={
                "search": {"query": "async", "fields": ["title"], "match": "fulltext"},
            },
        )
        if framework.engine.dialect.name == "postgresql":
            assert fulltext.status_code == 200, fulltext.text
            assert [row["title"] for row in fulltext.json()["data"]] == ["Async patterns"]
        else:
            assert fulltext.status_code == 400
            assert fulltext.json()["error"]["code"] == "INVALID_QUERY"
        rendered = await client.post(f"{HTML}/article:query", json=query)
        assert rendered.status_code == 200, rendered.text
        assert "Async patterns" in rendered.text
        assert "Scopes" not in rendered.text
        grouped = await client.post(
            f"{API}/article:query",
            json={
                "by": [{"field": "createdAt", "interval": "week"}],
                "_sum": {"score": True},
                "having": {"score": {"_sum": {"gt": 10}}},
            },
        )
        assert grouped.json()["data"] == [{"createdAt": "2025-12-29", "_sum": {"score": 32}}]
        relational_group = await client.post(
            f"{API}/article:query",
            json={
                "by": ["author.displayName"],
                "_count": {"_all": True},
            },
        )
        assert relational_group.json()["data"] == [
            {"author.displayName": "Alice", "_count": {"_all": 2}}
        ]
        total = await client.post(f"{API}/article:query", json={"by": [], "_count": {"_all": True}})
        assert total.json()["data"] == [{"_count": {"_all": 2}}]
        cursor = await client.post(
            f"{API}/article:query",
            json={
                "cursor": {"id": 1},
                "orderBy": [{"id": "asc"}],
                "skip": 1,
            },
        )
        assert [row["id"] for row in cursor.json()["data"]] == [2]
        select_author = await client.post(
            f"{API}/author:query", json={"include": {"articles": True}}
        )
        assert len(select_author.json()["data"][0]["articles"]) == 2
        edit = await client.patch(
            f"{API}/article/1", headers=headers, json={"tags": [], "score": 31}
        )
        assert edit.status_code == 200, edit.text
        assert edit.json()["score"] == 31
        for payload, status, code in [
            ({"where": {"secret": "x"}}, 400, "FIELD_NOT_ALLOWED"),
            ({"where": {"score": "2"}}, 400, "INVALID_QUERY"),
            ({"take": 101}, 400, "INVALID_QUERY"),
            ({"where": {"AND": [{"score": 1} for _ in range(51)]}}, 422, "QUERY_TOO_COMPLEX"),
            ({"search": {"query": "alice", "fields": ["author.title"]}}, 400, "FIELD_NOT_ALLOWED"),
        ]:
            error = await client.post(f"{API}/article:query", json=payload)
            assert error.status_code == status, error.text
            assert error.json()["error"]["code"] == code
        assert (await client.get(f"{HTML}/article/1/edit")).status_code == 200
        assert (await client.delete(f"{API}/article/1", headers=headers)).status_code == 204


async def test_admin_role_revocation(framework_app):
    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=framework_app), base_url="http://test"
        ) as admin,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=framework_app),
            base_url="http://test",
        ) as reader,
    ):
        admin_headers = await login(admin)
        await login(reader, "reader")
        assert (await reader.get(f"{API}/article")).status_code == 403
        assert (await reader.get("/user")).status_code == 403
        assert (await reader.get("/role")).status_code == 403
        grid = await admin.get("/user")
        assert "<table " in grid.text
        assert 'value="user-create"' in grid.text
        assert 'href="/user/2"' in grid.text
        assert 'href="/user/2/reset-password"' in grid.text
        assert 'value="role-create"' in (await admin.get("/role")).text
        csrf = admin_headers["X-CSRF-Token"]
        rejected = await admin.post(
            "/role",
            data={
                "_csrf": csrf,
                "action": "role-create",
                "name": "Reserved",
                "permissions": SUPERUSER_PERMISSION,
            },
        )
        assert rejected.status_code == 422
        created = await admin.post(
            "/role",
            data={
                "_csrf": csrf,
                "action": "role-create",
                "name": "Readers",
                "permissions": "fixture_app.article.list",
            },
        )
        assert created.status_code == 303, created.text
        assert created.headers["Location"] == "/role"
        roles = (await admin.get("/role")).text
        assert 'value="fixture_app.article.list" checked' in roles
        assert 'value="admin.auth.superuser"' not in roles
        membership = {"_csrf": csrf, "action": "user-role", "user": "2", "roles": "1"}
        assert (await admin.post("/role", data=membership)).status_code == 422
        assigned = await admin.post("/user", data=membership)
        assert assigned.status_code == 303, assigned.text
        assert assigned.headers["Location"] == "/user"
        assert "<td>Readers</td>" in (await admin.get("/user")).text
        assert 'name="roles" value="1" checked' in (await admin.get("/user/2")).text
        assert '<dd class="mb-0">Readers</dd>' in (await reader.get("/profile")).text
        assert (await reader.get(f"{API}/article")).status_code == 200
        revoked = await admin.post(
            "/role",
            data={"_csrf": csrf, "action": "role-save", "role": "1", "name": "Readers"},
        )
        assert revoked.status_code == 303
        assert (await reader.get(f"{API}/article")).status_code == 403


async def test_password_pages(framework_app):
    transport = httpx.ASGITransport(app=framework_app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as admin,
        httpx.AsyncClient(transport=transport, base_url="http://test") as reader,
        httpx.AsyncClient(transport=transport, base_url="http://test") as other_session,
    ):
        for path in ("/profile", "/reset-password", "/user/2/reset-password"):
            anonymous = await reader.get(path)
            assert anonymous.headers["Location"] == "/obox/auth/login"
        admin_token = (await login(admin))["X-CSRF-Token"]
        await login(reader, "reader")
        assert (await reader.get("/user/2/reset-password")).status_code == 403
        assert (await admin.get("/user/1/reset-password")).status_code == 403
        assert (await admin.get("/user/2147483648/reset-password")).status_code == 404
        assert 'name="current_password"' in (await reader.get("/reset-password")).text
        assert 'name="current_password"' not in (await admin.get("/user/2/reset-password")).text

        temporary = "temporary-password"
        form = {"password": temporary, "confirm_password": temporary}
        assert (await admin.post("/user/2/reset-password", data=form)).status_code == 403
        reset = await admin.post("/user/2/reset-password", data={**form, "_csrf": admin_token})
        assert reset.headers["Location"] == "/user/2"
        assert (await reader.get("/profile")).status_code == 303
        assert (await admin.get("/profile")).status_code == 200

        csrf = (await login(reader, "reader", password=temporary))["X-CSRF-Token"]
        await login(other_session, "reader", password=temporary)
        new_password = "replacement-password"  # noqa: S105
        password_form = {"_csrf": csrf, "password": new_password, "confirm_password": new_password}
        rejected = await reader.post(
            "/reset-password", data={**password_form, "current_password": PASSWORD}
        )
        assert rejected.status_code == 422
        assert "Current password is incorrect" in rejected.text
        mismatch = await reader.post(
            "/reset-password",
            data={**password_form, "current_password": temporary, "confirm_password": PASSWORD},
        )
        assert mismatch.status_code == 422
        assert "Passwords do not match" in mismatch.text
        saved = await reader.post(
            "/reset-password", data={**password_form, "current_password": temporary}
        )
        assert saved.headers["Location"] == "/profile"
        assert (await reader.get("/profile")).status_code == 200
        assert (await reader.get("/v0/auth/csrf")).json()["csrfToken"] != csrf
        assert (await other_session.get("/profile")).status_code == 303
        await login(other_session, "reader", password=new_password)


async def test_fixture_tables_are_isolated(framework):
    async with framework.engine.connect() as connection:
        tables = await connection.run_sync(lambda conn: set(inspect(conn).get_table_names()))
    assert {
        Article.__tablename__,
        Author.__tablename__,
        Notice.__tablename__,
        Tag.__tablename__,
        article_tags.name,
        "obox_user",
        "obox_auth_version",
    } <= tables


async def test_superuser_permission_migration(framework, framework_app):
    migrations = Migrations(framework.registry, framework.engine)
    legacy_revision = "obox_auth_0001"
    legacy_permission = "obox.superuser"
    await migrations.downgrade("history", "base")
    await migrations.downgrade("auth", legacy_revision)
    async with framework.sessions.begin() as session:
        role = Role(name="Legacy")
        session.add(role)
        await session.flush()
        await session.execute(insert(user_roles).values(user_id=2, role_id=role.id))
        await session.execute(
            insert(role_permissions).values(
                role_id=role.id,
                permission=legacy_permission,
            )
        )
    await migrations.upgrade("auth", "head")
    async with framework.sessions() as session:
        assert await session.scalar(select(role_permissions.c.permission)) == SUPERUSER_PERMISSION

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=framework_app),
        base_url="http://test",
    ) as reader:
        await login(reader, "reader")
        assert (await reader.get("/openapi.json")).status_code == 200
        assert (await reader.get("/user")).status_code == 403
        assert (await reader.get("/role")).status_code == 403

    await migrations.downgrade("auth", legacy_revision)
    async with framework.sessions() as session:
        assert await session.scalar(select(role_permissions.c.permission)) == legacy_permission
    await migrations.upgrade("auth", "head")
    await migrations.upgrade("history", "head")
