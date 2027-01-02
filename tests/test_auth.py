import asyncio
import re

import obox
import pytest
from obox.cli import cli
from obox.contrib import auth
from obox.core import Context, Registry
from obox.data import Model
from sqlalchemy import select
from test_app import PASSWORD, login
from typer.testing import CliRunner


class NoWhitespace:
    def validate(self, password: str, user: auth.User | None) -> None:
        if any(char.isspace() for char in password):
            raise auth.PasswordError("Password must not contain spaces.")


class NoUsername:
    def validate(self, password: str, user: auth.User | None) -> None:
        if user and user.username.casefold() in password.casefold():
            raise auth.PasswordError("Password must not contain the username.")


class AsyncValidator:
    async def validate(self, password: str, user: auth.User | None) -> None:
        return None


class MissingValidator:
    pass


class RemoteBackend(auth.AuthBackend):
    async def authenticate(self, ctx, username: str, password: str):
        if username == "remote" and password == "secret":
            return await self.get_or_create(ctx, username, display_name=username, is_superuser=True)
        return None


class InactiveBackend(RemoteBackend):
    async def authenticate(self, ctx, username: str, password: str):
        if username == "remote" and password == "secret":
            return await self.get_or_create(
                ctx, username, display_name=username, is_superuser=True, is_active=False
            )
        return None


class FailingBackend(auth.AuthBackend):
    async def authenticate(self, ctx, username: str, password: str):
        raise RuntimeError("directory unavailable")


class FallbackBackend(auth.PasswordBackend):
    async def authenticate(self, ctx, username: str, password: str):
        return await super().authenticate(ctx, username, password)


def config(**overrides):
    return obox.Settings(
        SECRET_KEY="test",
        INSTALLED_APPS=["obox.auth", "obox.files", "checksheet"],
        **overrides,
    )


async def post_login(c, username: str, password: str):
    body = (await c.get("/auth/login")).text
    csrf = re.search('name="csrf" value="([^"]+)', body)[1]
    return await c.post(
        "/auth/login",
        data={"username": username, "password": password},
        headers={"X-CSRF-Token": csrf},
    )


@pytest.mark.parametrize(("length", "status"), [(7, 422), (8, 303)])
async def test_default_password_minimum(make_client, length, status):
    async with make_client() as c:
        await login(c, "admin")
        response = await c.post("/auth/password", data={"old": PASSWORD, "password": "x" * length})
        assert response.status_code == status, response.text


async def test_all_password_validators_run_and_use_user(make_client):
    validators = [
        {"NAME": "obox.auth.MinLength", "OPTIONS": {"min_length": 12}},
        f"{__name__}.NoWhitespace",
        f"{__name__}.NoUsername",
    ]
    async with make_client(PASSWORD_VALIDATORS=validators) as c:
        await login(c, "admin")
        response = await c.post(
            "/auth/password",
            data={"old": PASSWORD, "password": "admin "},
            headers={"Accept-Language": "en"},
        )
        assert response.status_code == 422
        assert "Password must be at least 12 characters." in response.text
        assert "Password must not contain spaces." in response.text
        assert "Password must not contain the username." in response.text


async def test_password_validator_message_is_translated(make_client):
    validators = [{"NAME": "obox.auth.MinLength", "OPTIONS": {"min_length": 12}}]
    async with make_client(PASSWORD_VALIDATORS=validators) as c:
        await login(c, "admin")
        response = await c.post(
            "/auth/password",
            data={"old": PASSWORD, "password": "short"},
            headers={"Accept-Language": "vi"},
        )
        assert response.status_code == 422
        assert "Mật khẩu phải có ít nhất 12 ký tự." in response.text


async def test_async_password_validator(make_client):
    async with make_client(PASSWORD_VALIDATORS=[f"{__name__}.AsyncValidator"]) as c:
        await login(c, "admin")
        response = await c.post("/auth/password", data={"old": PASSWORD, "password": "x"})
        assert response.status_code == 303


def test_invalid_auth_configuration_fails_during_app_creation():
    with pytest.raises(ValueError, match="Invalid auth component"):
        obox.create_app(config(AUTH_BACKEND="missing.module.Backend"))
    with pytest.raises(ValueError, match="AUTH_BACKEND must extend"):
        obox.create_app(config(AUTH_BACKEND="obox.auth.User"))
    with pytest.raises(ValueError, match="implement validate"):
        obox.create_app(config(PASSWORD_VALIDATORS=[f"{__name__}.MissingValidator"]))


async def test_incorrect_old_password_is_distinct(make_client):
    async with make_client() as c:
        await login(c, "admin")
        response = await c.post(
            "/auth/password",
            data={"old": "wrong-password", "password": "short"},
            headers={"Accept-Language": "en"},
        )
        assert response.status_code == 422
        assert 'name="old"' in response.text
        assert 'role="alert"' in response.text
        assert "error-page-icon" not in response.text
        assert "Current password is incorrect" in response.text
        assert "Password must be at least" not in response.text


async def test_invalid_login_rerenders_form_with_error(make_client):
    async with make_client() as c:
        body = (await c.get("/auth/login?next=/auth/profile")).text
        csrf = re.search('name="csrf" value="([^"]+)', body)[1]
        response = await c.post(
            "/auth/login?next=/auth/profile",
            data={"csrf": csrf, "username": "admin", "password": "wrong-password"},
            headers={"Accept-Language": "vi"},
        )
        assert response.status_code == 422
        assert "error-page-icon" not in response.text
        assert 'class="card card-body mx-auto account-form"' in response.text
        assert 'role="alert"' in response.text
        assert "Tên người dùng hoặc mật khẩu không đúng" in response.text
        assert 'name="username" value="admin"' in response.text
        assert "wrong-password" not in response.text

        english = await c.post(
            "/auth/login",
            data={"csrf": csrf, "username": "admin", "password": "wrong-password"},
            headers={"Accept-Language": "en"},
        )
        assert english.status_code == 422
        assert "Invalid username or password" in english.text

        json_response = await c.post(
            "/auth/login",
            data={"csrf": csrf, "username": "admin", "password": "wrong-password"},
            headers={"Accept": "application/json", "Accept-Language": "en"},
        )
        assert json_response.status_code == 422
        assert json_response.json() == {"detail": "Invalid username or password"}

        next_csrf = re.search('name="csrf" value="([^"]+)', response.text)[1]
        success = await c.post(
            "/auth/login?next=/auth/profile",
            data={"csrf": next_csrf, "username": "admin", "password": PASSWORD},
        )
        assert success.status_code == 303
        assert success.headers["location"] == "/auth/profile"


async def test_remote_backend_creates_unusable_user_and_authenticates(make_client):
    async with make_client(AUTH_BACKEND=f"{__name__}.RemoteBackend") as c:
        response = await post_login(c, "remote", "secret")
        assert response.status_code == 303
        async with c.reg.database.session() as db:
            user = await db.scalar(select(auth.User).where(auth.User.username == "remote"))
            assert user
            assert user.password_hash == auth.UNUSABLE
        page = await c.get("/auth/login")
        assert page.status_code == 200, page.text
        assert 'href="/auth/password"' not in page.text
        assert "remote" in page.text


async def test_remote_backend_rejects_bad_credentials(make_client):
    async with make_client(AUTH_BACKEND=f"{__name__}.RemoteBackend") as c:
        response = await post_login(c, "remote", "wrong")
        assert response.status_code == 422


async def test_inactive_backend_user_is_rejected(make_client):
    async with make_client(AUTH_BACKEND=f"{__name__}.InactiveBackend") as c:
        response = await post_login(c, "remote", "secret")
        assert response.status_code == 422


async def test_password_route_is_hidden_for_remote_backend(make_client):
    async with make_client(AUTH_BACKEND=f"{__name__}.RemoteBackend") as c:
        await post_login(c, "remote", "secret")
        page = await c.get("/auth/login")
        csrf = re.search('name="csrf" value="([^"]+)', page.text)[1]
        assert (await c.get("/auth/password")).status_code == 404
        response = await c.post(
            "/auth/password",
            data={"csrf": csrf, "old": "secret", "password": "changed-password"},
        )
        assert response.status_code == 404


async def test_password_change_is_throttled(make_client):
    async with make_client() as c:
        await login(c, "admin")
        responses = [
            await c.post(
                "/auth/password",
                data={"old": "wrong-password", "password": "new-password"},
            )
            for _ in range(9)
        ]
        assert [response.status_code for response in responses] == [422] * 8 + [429]


async def test_remote_backend_throttle_applies_to_login(make_client):
    async with make_client(AUTH_BACKEND=f"{__name__}.RemoteBackend") as c:
        body = (await c.get("/auth/login")).text
        csrf = re.search('name="csrf" value="([^"]+)', body)[1]
        responses = [
            await c.post(
                "/auth/login",
                data={"username": "remote", "password": "wrong"},
                headers={"X-CSRF-Token": csrf},
            )
            for _ in range(9)
        ]
        assert [response.status_code for response in responses] == [422] * 8 + [429]


async def test_password_backend_fallback(make_client):
    async with make_client(AUTH_BACKEND=f"{__name__}.FallbackBackend") as c:
        response = await post_login(c, "admin", PASSWORD)
        assert response.status_code == 303


async def test_password_backend_treats_unknown_hashes_as_bad_credentials(make_client):
    async with make_client() as c:
        body = (await c.get("/auth/login")).text
        csrf = re.search('name="csrf" value="([^"]+)', body)[1]
        async with c.reg.database.session() as db:
            user = await db.scalar(select(auth.User).where(auth.User.username == "admin"))
            for encoded in (auth.UNUSABLE, "", "not-a-hash"):
                user.password_hash = encoded
                await db.commit()
                response = await c.post(
                    "/auth/login",
                    data={"username": "admin", "password": PASSWORD},
                    headers={"X-CSRF-Token": csrf},
                )
                assert response.status_code == 422


async def test_missing_user_still_checks_dummy_hash(make_client, monkeypatch):
    async with make_client() as c:
        calls = []

        def check(password, encoded):
            calls.append((password, encoded))
            return False

        monkeypatch.setattr(auth, "check_hash", check)
        async with c.reg.database.session() as db:
            ctx = Context(c.reg, db)
            assert await c.reg.auth_backend.authenticate(ctx, "missing", "guess") is None
        assert len(calls) == 1
        assert calls[0][1] != auth.UNUSABLE


async def test_backend_infrastructure_errors_propagate(make_client):
    async with make_client(AUTH_BACKEND=f"{__name__}.FailingBackend") as c:
        with pytest.raises(RuntimeError, match="directory unavailable"):
            await post_login(c, "remote", "secret")


def _cli_settings(tmp_path, **overrides):
    values = {
        "SECRET_KEY": "test",
        "INSTALLED_APPS": ["obox.auth", "obox.files", "checksheet"],
        "DATABASES": {"default": f"sqlite+aiosqlite:///{tmp_path / 'cli.db'}"},
    }
    values.update(overrides)
    cfg = obox.Settings(**values)
    reg = Registry(cfg)

    async def initialize():
        async with reg.database.engines["default"].begin() as conn:
            await conn.run_sync(Model.metadata.create_all)
        await reg.database.dispose()

    asyncio.run(initialize())
    return cfg


def _cli_user(cfg, username):
    reg = Registry(cfg)

    async def find():
        async with reg.database.session() as db:
            return await db.scalar(select(auth.User).where(auth.User.username == username))

    try:
        return asyncio.run(find())
    finally:
        asyncio.run(reg.database.dispose())


def test_cli_createuser_applies_password_validators(tmp_path, monkeypatch):
    cfg = _cli_settings(
        tmp_path,
        LANGUAGE="en",
        PASSWORD_VALIDATORS=[{"NAME": "obox.auth.MinLength", "OPTIONS": {"min_length": 12}}],
    )
    monkeypatch.setattr("obox.cli.registry", lambda: Registry(cfg))
    result = CliRunner().invoke(
        cli, ["createsuperuser"], input="cli-user\nshort\nshort\n"
    )
    assert result.exit_code != 0
    assert "at least 12 characters" in result.output
    assert _cli_user(cfg, "cli-user") is None


def test_cli_skips_password_prompt_for_remote_backend(tmp_path, monkeypatch):
    cfg = _cli_settings(tmp_path, AUTH_BACKEND=f"{__name__}.RemoteBackend")
    monkeypatch.setattr("obox.cli.registry", lambda: Registry(cfg))
    result = CliRunner().invoke(cli, ["createsuperuser"], input="cli-remote\n\n")
    assert result.exit_code == 0, result.output
    user = _cli_user(cfg, "cli-remote")
    assert user
    assert user.password_hash == auth.UNUSABLE


class RedirectBackend(auth.PasswordBackend):
    password_form = False
    password_required = False
    login_links = [("Company login", "company")]

    def routes(self):
        return [
            auth.AuthRoute("company", self.start, "company"),
            auth.AuthRoute("company/callback", self.callback, "callback", ("GET", "POST")),
        ]

    async def start(self, ctx):
        from starlette.responses import RedirectResponse

        ctx.request.session["example"] = True
        return RedirectResponse(ctx.request.url_for("callback"))

    async def callback(self, ctx):
        from fastapi import HTTPException

        if not ctx.request.session.pop("example", False):
            raise HTTPException(403)
        user = await self.get_or_create(ctx, "remote", display_name="Remote")
        return await auth.login(ctx, user, "//example.org")


class ConflictBackend(RedirectBackend):
    def routes(self):
        return [auth.AuthRoute("login", self.start, "collision")]


async def test_redirect_flow(make_client):
    async with make_client(AUTH_BACKEND=f"{__name__}.RedirectBackend") as c:
        body = (await c.get("/auth/login")).text
        assert 'href="/auth/company"' in body
        assert 'name="password"' not in body
        assert (await c.post("/auth/login")).status_code == 403
        assert (await c.post("/auth/company/callback")).status_code == 403
        start = await c.get("/auth/company")
        response = await c.get(start.headers["location"])
        assert response.headers["location"] == "/"
        assert (await c.get("/auth/profile")).status_code == 200
        assert (await c.get("/auth/password")).status_code == 404
        async with c.reg.database.session() as db:
            assert await c.reg.auth_backend.get_or_create(Context(c.reg, db), "admin") is None
            assert await db.scalar(select(auth.User.last_login_at).filter_by(username="remote"))


def test_route_collision():
    with pytest.raises(ValueError, match="auth route"):
        obox.create_app(config(AUTH_BACKEND=f"{__name__}.ConflictBackend"))


def test_optional_password_cli(tmp_path, monkeypatch):
    cfg = _cli_settings(tmp_path, AUTH_BACKEND=f"{__name__}.RedirectBackend")
    monkeypatch.setattr("obox.cli.registry", lambda: Registry(cfg))
    monkeypatch.setenv("OBOX_SUPERUSER_USERNAME", "owner")
    monkeypatch.delenv("OBOX_SUPERUSER_PASSWORD", raising=False)
    result = CliRunner().invoke(
        cli, ["createsuperuser", "--noinput", "--email", "owner@example.org"]
    )
    assert result.exit_code == 0, result.output
    user = _cli_user(cfg, "owner")
    assert user.email == "owner@example.org"
    assert user.is_superuser
    assert not user.has_password


async def test_user_grants(make_client):
    roles = {
        "inspector": ["auth.user.view", "auth.user.update", "auth.role.update", "auth.role.delete"],
        "approver": ["checksheet.execution.approve"],
    }
    async with make_client(ROLES=roles) as c:
        await login(c, "inspector")
        async with c.reg.database.session() as db:
            ids = {role.name: role.id for role in await db.scalars(select(auth.Role))}
        base = {"username": "inspector", "display_name": "Changed", "is_active": "on"}
        for uid, change in [
            (2, {"roles": ids["admin"]}),
            (2, {"is_active": ""}),
            (1, {"username": "admin", "password": PASSWORD, "confirm_password": PASSWORD}),
            (4, {"username": "approver", "email": "x@example.org", "roles": ids["approver"]}),
        ]:
            response = await c.post(f"/auth/user/{uid}/update", data={**base, **change})
            assert response.status_code == 403, response.text
        url = "/auth/role/" + str(ids["approver"])
        for action in ("update", "delete"):
            assert (await c.post(url + "/" + action, data={"name": "approver"})).status_code == 403
        async with c.reg.database.session() as db:
            assert (await db.get(auth.User, 2)).display_name == "inspector"
            assert (await db.get(auth.User, 4)).email is None
            assert (await db.get(auth.User, 1)).session_version == 1
        c.reg.settings.ROLES["inspector"] = ["auth.user.view"]
        await auth.sync(c.reg)
        assert (await c.get("/auth/user/2/update")).status_code == 200
        await auth.sync(c.reg, reapply=True)
        assert (await c.get("/auth/user/2/update")).status_code == 403


async def test_logout_invalidates_cookie(client):
    cookies = dict(client.cookies)
    assert (await client.post("/auth/logout")).status_code == 303
    client.cookies.update(cookies)
    assert (await client.get("/auth/profile")).status_code == 303


async def test_session_activity(make_client, monkeypatch):
    import time

    async with make_client(SESSION_IDLE=4, SESSION_MAX=10) as c:
        now = time.time()
        monkeypatch.setattr(time, "time", lambda: now)
        await login(c, "admin")
        for _ in range(3):
            now += 3
            assert (await c.get("/auth/profile")).status_code == 200
        now += 2
        assert (await c.get("/auth/profile")).status_code == 303


async def test_request_limits(make_client):
    async with make_client(MAX_REQUEST_SIZE=128, AUTH_BACKEND=f"{__name__}.RemoteBackend") as c:

        async def stream():
            yield b"x" * 100
            yield b"x" * 100

        for body in [b"x" * 200, stream()]:
            response = await c.post(
                "/auth/login",
                content=body,
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
            assert response.status_code == 413
        for i in range(30):
            assert (await post_login(c, str(i), "wrong")).status_code == 422
        assert (await post_login(c, "extra", "wrong")).status_code == 429
