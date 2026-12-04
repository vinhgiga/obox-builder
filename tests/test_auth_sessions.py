from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from http.cookies import SimpleCookie
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI, Request
from obox.contrib.auth.apps import Auth
from obox.contrib.auth.backends import ModelBackend
from obox.contrib.auth.models import APIToken, Base, Role, Session, User, user_roles
from obox.contrib.auth.passwords import hash_password
from obox.contrib.auth.views import safe_redirect_url
from obox.runtime.config import RuntimeConfig
from obox.runtime.runtime import _Runtime

from tests.runtime import build_runtime, runtime_lifespan, sessions_for

PASSWORD = "correct horse battery staple"  # noqa: S105 - test fixture


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        (" /admin?tab=1 ", "/admin?tab=1"),
        ("https://test/admin", "https://test/admin"),
        ("http://test/admin", None),
        ("https://other.test/admin", None),
        ("//other.test/admin", None),
        ("///other.test/admin", None),
        ("/\\other.test/admin", None),
        ("javascript:void(0)", None),
        ("https:/admin", None),
        ("https://[malformed/admin", None),
        ("/over\x00view", None),
        ("/" + "x" * 2048, None),
        ("", None),
    ],
)
def test_login_redirect_policy(target: str, expected: str | None) -> None:
    request = Request(
        {"type": "http", "scheme": "https", "headers": [(b"host", b"test")], "path": "/auth/login"}
    )
    assert safe_redirect_url(request, target) == expected


@asynccontextmanager
async def make_app(path: Path, max_age: int | None = None) -> AsyncIterator[_Runtime]:
    auth = Auth(secure=False) if max_age is None else Auth(secure=False, max_age=max_age)
    sessions = sessions_for(f"sqlite+aiosqlite:///{path}")
    app = build_runtime(
        FastAPI(),
        settings=RuntimeConfig(session_factory=sessions),
        features=[auth],
    )
    try:
        async with runtime_lifespan(app.app):
            yield app
    finally:
        await sessions.kw["bind"].dispose()


async def seed(app: _Runtime) -> None:
    assert app.session_factory.kw["bind"] is not None
    async with app.session_factory.kw["bind"].begin() as connection:
        await connection.run_sync(
            Base.metadata.create_all,
            tables=[
                Role.__table__,
                User.__table__,
                Session.__table__,
                APIToken.__table__,
                user_roles,
            ],
        )
    async with app.session_factory.begin() as db:
        db.add(User(username="alice", password_hash=await hash_password(PASSWORD)))


async def login(client: httpx.AsyncClient, password: str = PASSWORD) -> httpx.Response:
    page = await client.get("/vi/auth/login")
    assert page.status_code == 200
    match = re.search('name="csrfmiddlewaretoken" value="([^"]+)"', page.text)
    assert match is not None
    return await client.post(
        "/vi/auth/login",
        data={"username": "alice", "password": password, "csrfmiddlewaretoken": match[1]},
        follow_redirects=False,
    )


def test_failed_login_returns_authentication_challenge(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with make_app(tmp_path / "login.sqlite3") as app:
            await seed(app)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app.app),
                base_url="http://test",
                follow_redirects=True,
            ) as client:
                response = await login(client, "wrong password")
                assert response.status_code == 401
                assert (
                    response.headers["www-authenticate"]
                    == 'Cookie realm="obox", cookie-name=obox_session, form-action="/vi/auth/login"'
                )

    asyncio.run(scenario())


@pytest.mark.parametrize("max_age", [None, 3600])
def test_session_lifetime_and_restart(tmp_path: Path, max_age: int | None) -> None:

    async def scenario() -> None:
        path = tmp_path / "sessions.sqlite3"
        ttl = 14 * 24 * 60 * 60 if max_age is None else max_age
        now = datetime.now(UTC)
        with patch("obox.contrib.auth.backends.datetime") as clock:
            clock.now.return_value = now
            async with make_app(path, max_age) as app:
                await seed(app)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app.app),
                    base_url="http://test",
                    follow_redirects=True,
                ) as client:
                    response = await login(client)
                    assert response.status_code == 303
                    cookie: SimpleCookie = SimpleCookie()
                    for header in response.headers.get_list("set-cookie"):
                        cookie.load(header)
                    session_cookie = cookie["obox_session"]
                    assert int(session_cookie["max-age"]) == ttl
                    assert session_cookie["httponly"]
                    assert session_cookie["samesite"] == "lax"
                    cookies = httpx.Cookies(client.cookies)
                async with app.session_factory() as db:
                    expiry = await db.scalar(sa.select(Session.expires_at))
                    assert expiry is not None
                    assert expiry.replace(tzinfo=UTC) == now + timedelta(seconds=ttl)
            async with (
                make_app(path, max_age) as restarted,
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=restarted.app),
                    base_url="http://test",
                    cookies=cookies,
                ) as client,
            ):
                for age in (0, ttl - 1):
                    clock.now.return_value = now + timedelta(seconds=age)
                    response = await client.get("/vi/auth/profile")
                    assert response.status_code == 200
                    assert "alice" in response.text
                    assert all(
                        not header.startswith("obox_session=")
                        for header in response.headers.get_list("set-cookie")
                    )
                async with restarted.session_factory() as db:
                    assert await db.scalar(sa.select(Session.expires_at)) == expiry
                clock.now.return_value = now + timedelta(seconds=ttl)
                response = await client.get("/vi/auth/profile")
                assert response.status_code == 303
                assert response.headers["location"] == "/vi/auth/login"

    asyncio.run(scenario())


def test_clear_browser_data_then_refresh_and_login(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with make_app(tmp_path / "clear-data.sqlite3") as app:
            await seed(app)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app.app),
                base_url="http://test",
                follow_redirects=True,
            ) as client:
                response = await login(client)
                assert response.status_code == 303
                assert response.headers["location"] == "/vi/auth/profile"
                assert (await client.get("/vi/auth/account")).status_code == 404
                assert (await client.get("/vi/auth/profile")).status_code == 200
                previous = client.cookies["obox_session"]
                client.cookies.clear()
                page = await client.get("/vi/auth/profile")
                assert page.status_code == 200
                assert page.url.path == "/vi/auth/login"
                assert "csrftoken" in client.cookies
                assert "obox_session" not in client.cookies
                assert "Authentication is required." not in page.text
                assert (await login(client)).status_code == 303
                assert client.cookies["obox_session"] != previous
                profile = await client.get("/vi/auth/profile")
                assert profile.status_code == 200
                assert "alice" in profile.text

    asyncio.run(scenario())


def test_profile_password_change_rotates_session_and_csrf(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with make_app(tmp_path / "profile.sqlite3") as app:
            await seed(app)
            transport = httpx.ASGITransport(app=app.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                assert (await login(client)).status_code == 303
                before = httpx.Cookies(client.cookies)
                page = await client.get("/auth/profile")
                field = re.search('name="csrfmiddlewaretoken" value="([^"]+)"', page.text)
                assert field is not None
                new_password = "new password for the account"  # noqa: S105
                changes = {
                    "csrfmiddlewaretoken": field[1],
                    "current_password": PASSWORD,
                    "password": new_password,
                    "confirm_password": new_password,
                }
                assert (await client.post("/auth/profile", data={})).status_code == 422
                for overrides, message in (
                    ({"current_password": ""}, "This field is required."),
                    ({"current_password": "incorrect"}, "Current password is incorrect."),
                    ({"confirm_password": "different"}, "Passwords do not match."),
                ):
                    invalid = await client.post("/auth/profile", data={**changes, **overrides})
                    assert invalid.status_code == 422
                    assert message in invalid.text
                    assert client.cookies["obox_session"] == before["obox_session"]
                saved = await client.post("/auth/profile", data=changes)
                assert saved.status_code == 303, saved.text
                assert saved.headers["location"] == "/auth/profile?saved=1"
                assert client.cookies["obox_session"] != before["obox_session"]
                assert client.cookies["csrftoken"] != before["csrftoken"]
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://test", cookies=before
                ) as old:
                    assert (await old.get("/v0/auth/me")).status_code == 401
                    assert (await login(old, PASSWORD)).status_code == 401
                csrf = (await client.get("/v0/auth/csrf")).json()["csrfToken"]
                assert (
                    await client.post("/auth/logout", data={"csrfmiddlewaretoken": csrf})
                ).status_code == 303
                assert (await client.get("/v0/auth/me")).status_code == 401
                assert (await login(client, new_password)).status_code == 303

    asyncio.run(scenario())


def test_direct_backend_login_defaults_to_fourteen_days(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with make_app(tmp_path / "backend.sqlite3") as app:
            await seed(app)
            backend = ModelBackend(app.session_factory)
            now = datetime.now(UTC)
            with patch("obox.contrib.auth.backends.datetime") as clock:
                clock.now.return_value = now
                token = await backend.login("alice", PASSWORD)
                assert token is not None
                clock.now.return_value = now + timedelta(days=13)
                assert (await backend.resolve(token)).is_authenticated
                clock.now.return_value = now + timedelta(days=14)
                assert not (await backend.resolve(token)).is_authenticated

    asyncio.run(scenario())
