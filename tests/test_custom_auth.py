import json
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from obox import Obox
from obox.apps.registry import Registry
from obox.auth import AuthConfig, AuthResult, User
from sqlalchemy import select

from tests.test_cli import cli
from tests.test_foundation import PASSWORD

PREFIX = "/backoffice"
AUTH_API = f"{PREFIX}/v0/auth"
LOGIN = f"{PREFIX}/obox/auth/login"
PROFILE = f"{PREFIX}/profile"
APP_HOME = "/obox/apps/fixture-app"
POLICY_ERROR = "Use at least 20 characters"


class CompanyAuthConfig(AuthConfig):
    login_template = "fixture_app/login.html"

    async def authenticate_credentials(self, session, credentials):
        if credentials.get("tenant") != "company":
            return None
        return await super().authenticate_credentials(session, credentials)

    async def validate_password(self, password, *, username):
        return POLICY_ERROR if len(password) < 20 else None

    async def login_destination(self, session, principal):
        return APP_HOME if principal.has_perm("fixture_app.article.list") else None


class SingleSignOnConfig(AuthConfig):
    password_login = False
    login_links = [("Company SSO", "company_sso")]
    login_router = f"{__name__}.adapter_router"

    async def login_destination(self, session, principal):
        return APP_HOME


def adapter_router(obox):
    router = APIRouter()

    @router.get("/auth/company", name="company_sso")
    async def sign_in(request: Request, explicit_response: bool = False) -> Response:
        identity = request.headers.get("X-Test-Identity")
        if identity not in {"reader", "missing"}:
            raise HTTPException(401)
        async with obox.sessions() as session:
            user_id = await session.scalar(select(User.id).where(User.username == identity))
        response = Response(status_code=204, headers={"Set-Cookie": "adapter=1; Path=/"})
        return await obox.sign_in(
            request, response if explicit_response else None, user_id=user_id or 9999
        )

    return router


class HostAuthConfig(AuthConfig):
    login_links = [("Host sign in", "host_login")]
    login_router = f"{__name__}.host_router"
    request_auth = f"{__name__}.resolve_host_session"
    logout_route = "host_logout"


def host_router(_obox):
    router = APIRouter()

    @router.get("/host/login", name="host_login")
    async def host_login() -> Response:
        return Response()

    @router.get("/host/logout", name="host_logout")
    async def host_logout_page() -> Response:
        return Response()

    @router.post("/host/logout")
    async def host_logout() -> Response:
        response = Response()
        response.delete_cookie("host_session", path=PREFIX)
        return response

    return router


async def resolve_host_session(request, session):
    identity = request.cookies.get("host_session")
    if identity == "guest":
        return AuthResult(None, "guest-csrf")
    if identity != "admin":
        return AuthResult()
    user_id = await session.scalar(select(User.id).where(User.username == "admin"))
    return AuthResult(user_id, "host-csrf")


def selected_settings(framework, config):
    return framework.config.model_copy(
        update={
            "apps": [
                f"{__name__}.{config.__name__}",
                "obox.contrib.history",
                "tests.fixture_app.apps.FixtureConfig",
            ]
        }
    )


@asynccontextmanager
async def configured_auth(framework, config):
    obox = Obox(selected_settings(framework, config))
    host = FastAPI()
    host.include_router(obox.router, prefix=PREFIX)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=host), base_url="http://test"
        ) as client:
            yield client
    finally:
        await obox.engine.dispose()


async def csrf(client):
    return (await client.get(f"{AUTH_API}/csrf")).json()["csrfToken"]


def credentials(username="admin"):
    return {"username": username, "password": PASSWORD, "tenant": "company"}


async def api_login(client, username="admin"):
    response = await client.post(
        f"{AUTH_API}/login",
        json=credentials(username),
        headers={"X-CSRF-Token": await csrf(client)},
    )
    assert response.status_code == 204
    return await csrf(client)


async def test_custom_login_form_and_destination(framework, monkeypatch):
    async with configured_auth(framework, CompanyAuthConfig) as client:
        page = await client.get(LOGIN)
        assert 'name="tenant"' in page.text
        fields = credentials()
        refused = await client.post(LOGIN, data=fields)
        assert refused.status_code == 403
        fields["_csrf"] = await csrf(client)
        refused = await client.post(LOGIN, data={**fields, "tenant": "other"})
        assert refused.status_code == 401
        assert 'name="tenant"' in refused.text
        signed_in = await client.post(LOGIN, data=fields, headers={"HX-Request": "true"})
        assert json.loads(signed_in.headers["HX-Location"])["path"] == f"{PREFIX}{APP_HOME}"
        assert (await client.get(PROFILE)).status_code == 200

        fields = {**credentials("reader"), "_csrf": await csrf(client)}
        assert (await client.post(LOGIN, data=fields)).headers["Location"] == f"{PREFIX}/obox"
        real_destination = CompanyAuthConfig.login_destination
        for path, expected in (
            ("https://foreign.example/", "/obox"),
            ("//foreign.example/", "/obox"),
            ("/%5Cevil", "/obox"),
            ("/../outside", "/obox"),
            ("/obox?search=đã lưu", "/obox?search=%C4%91%C3%A3%20l%C6%B0u"),
        ):

            async def destination(self, session, principal, *, value=path):
                return value

            monkeypatch.setattr(CompanyAuthConfig, "login_destination", destination)
            fields["_csrf"] = await csrf(client)
            response = await client.post(LOGIN, data=fields)
            assert response.headers["Location"] == f"{PREFIX}{expected}"

        monkeypatch.setattr(CompanyAuthConfig, "login_destination", real_destination)
        assert await api_login(client)


async def test_custom_password_policy(framework):
    async with configured_auth(framework, CompanyAuthConfig) as client:
        token = await api_login(client)
        create = await client.post(
            f"{PREFIX}/user",
            data={"_csrf": token, "action": "user-create", "name": "new", "password": PASSWORD},
        )
        assert create.status_code == 422
        assert POLICY_ERROR in create.text
        async with framework.sessions() as session:
            reader = await session.scalar(select(User).where(User.username == "reader"))
            assert reader is not None
            reader_path = f"{PREFIX}/user/{reader.id}/reset-password"
        form = {"_csrf": token, "password": PASSWORD, "confirm_password": PASSWORD}
        reset = await client.post(reader_path, data=form)
        assert reset.status_code == 422
        assert POLICY_ERROR in reset.text
        changed = await client.post(
            f"{PREFIX}/reset-password", data={**form, "current_password": PASSWORD}
        )
        assert changed.status_code == 422
        assert POLICY_ERROR in changed.text
        strong = "a valid test passphrase"
        saved = await client.post(
            reader_path, data={**form, "password": strong, "confirm_password": strong}
        )
        assert saved.status_code == 303
        assert (await client.get(PROFILE)).status_code == 200


def test_cli_uses_selected_password_policy(tmp_path: Path):
    (tmp_path / "settings.py").write_text(
        "from obox.auth import AuthConfig\n"
        "from obox.conf import Settings as BaseSettings\n"
        "class StrongAuth(AuthConfig):\n"
        "    async def validate_password(self, password, *, username):\n"
        f"        return {POLICY_ERROR!r} if len(password) < 20 else None\n"
        "class Settings(BaseSettings):\n"
        "    apps: list[str] = ['settings.StrongAuth']\n",
        encoding="utf-8",
    )
    cli(tmp_path, "migrate", "auth", as_module=True)
    assert POLICY_ERROR in cli(
        tmp_path,
        "createsuperuser",
        "--username",
        "owner",
        "--password",
        PASSWORD,
        expected=1,
        as_module=True,
    )


def test_duplicate_auth_configs(framework):
    settings = selected_settings(framework, CompanyAuthConfig)
    settings.apps.append("obox.contrib.auth")
    with pytest.raises(ValueError, match=r"Duplicate or reserved app name obox\.contrib\.auth"):
        Registry(settings)


async def test_packaged_sso_adapter_rotates_session(framework):
    async with configured_auth(framework, SingleSignOnConfig) as client:
        login = await client.get(LOGIN)
        callback = f"{PREFIX}/auth/company"
        assert f'href="{callback}"' in login.text
        assert 'name="password"' not in login.text
        assert (await client.post(LOGIN, data=credentials())).status_code == 405
        assert (await client.post(f"{AUTH_API}/login", json=credentials())).status_code == 404
        response = await client.get(callback, headers={"X-Test-Identity": "reader"})
        assert response.headers["Location"] == f"{PREFIX}{APP_HOME}"
        assert f"Path={PREFIX}" in response.headers["Set-Cookie"]
        old_cookie = client.cookies["obox_session"]
        old_csrf = await csrf(client)
        rejected = await client.get(callback, headers={"X-Test-Identity": "missing"})
        assert rejected.status_code == 401
        assert "Set-Cookie" not in rejected.headers
        assert client.cookies["obox_session"] == old_cookie
        response = await client.get(
            callback, params={"explicit_response": "true"}, headers={"X-Test-Identity": "reader"}
        )
        assert response.status_code == 204
        assert len(response.headers.get_list("Set-Cookie")) == 2
        assert await csrf(client) != old_csrf
        client.cookies.set("obox_session", old_cookie, domain="test.local", path=PREFIX)
        assert (await client.get(PROFILE)).headers["Location"] == LOGIN


async def test_host_session_controls_identity_and_csrf(framework):
    async with configured_auth(framework, HostAuthConfig) as client:
        assert (await client.get(f"{AUTH_API}/csrf")).status_code == 403
        assert (await client.get(PROFILE)).headers["Location"] == LOGIN
        assert f'href="{PREFIX}/host/login"' in (await client.get(LOGIN)).text
        assert (await client.post(f"{AUTH_API}/login", json=credentials())).status_code == 404
        client.cookies.set("host_session", "guest", domain="test.local", path=PREFIX)
        assert await csrf(client) == "guest-csrf"
        notice = f"{PREFIX}/v0/fixture-app/notice"
        payload = {"displayTitle": "Guest notice"}
        assert (await client.post(notice, json=payload)).status_code == 403
        created = await client.post(notice, json=payload, headers={"X-CSRF-Token": "guest-csrf"})
        assert created.status_code == 201
        assert "Set-Cookie" not in created.headers
        client.cookies.set("host_session", "admin", domain="test.local", path=PREFIX)
        assert await csrf(client) == "host-csrf"
        profile = await client.get(PROFILE)
        assert profile.status_code == 200
        assert f'href="{PREFIX}/host/logout"' in profile.text
        assert (await client.post(f"{AUTH_API}/logout")).status_code == 404
        await client.post(f"{PREFIX}/host/logout")
        assert (await client.get(PROFILE)).headers["Location"] == LOGIN
        async with framework.sessions.begin() as session:
            admin = await session.scalar(select(User).where(User.username == "admin"))
            assert admin is not None
            admin.active = False
        client.cookies.set("host_session", "admin", domain="test.local", path=PREFIX)
        assert (await client.get(f"{PREFIX}/v0/fixture-app/article")).status_code == 401
