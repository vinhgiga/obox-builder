"""Testing helpers for isolated Obox applications."""

from __future__ import annotations

import json
import os
import secrets
import tempfile
import time
import uuid
from base64 import b64decode, b64encode
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, cast

import httpx
from itsdangerous import BadSignature, TimestampSigner
from sqlalchemy import select
from sqlalchemy.schema import CreateSchema, DropSchema

from . import auth
from .core import Context, Registry, Settings
from .db import Model
from .web import create_app

if TYPE_CHECKING:
    from fastapi import FastAPI

__all__ = ["TestApp"]


class TestApp:
    """Async test harness with isolated database, media root, force_login, and CSRF handling."""

    __test__ = False

    app: FastAPI
    reg: Registry
    client: httpx.AsyncClient
    today: date

    def __init__(
        self,
        settings: Settings | ModuleType,
        *,
        tmp_path: Path | None = None,
        setup: Callable[[FastAPI], Any] | None = None,
        database_url: str | None = None,
        **overrides: Any,
    ):
        self._base_settings = settings
        self._tmp_path = tmp_path
        self._temp_dir: tempfile.TemporaryDirectory[str] | None = None
        self._setup = setup
        self._database_url = database_url if database_url is not None else os.getenv("OBOX_TEST_DB")
        self._overrides = overrides
        self._schema: str | None = None
        self._schema_created = False

    def _signer(self) -> TimestampSigner:
        return TimestampSigner(self.reg.settings.SECRET_KEY)

    def _encode_session(self, data: dict[str, Any]) -> str:
        raw = b64encode(json.dumps(data).encode("utf-8"))
        return self._signer().sign(raw).decode("utf-8")

    def _set_session(self, data: dict[str, Any]) -> None:
        self.client.cookies.delete("session")
        self.client.cookies.set(
            "session", self._encode_session(data), domain="test.local", path="/"
        )

    def _decode_session(self) -> dict[str, Any]:
        cookie: str | None = None
        for item in self.client.cookies.jar:
            if item.name == "session" and item.value:
                cookie = item.value
        if not cookie:
            return {}
        try:
            raw = self._signer().unsign(cookie.encode("utf-8"))
            return cast("dict[str, Any]", json.loads(b64decode(raw)))
        except (BadSignature, ValueError):
            return {}

    def _sync_csrf(self) -> str | None:
        token = self._decode_session().get("csrf")
        if isinstance(token, str) and token:
            self.client.headers["X-CSRF-Token"] = token
            return token
        self.client.headers.pop("X-CSRF-Token", None)
        return None

    async def __aenter__(self) -> TestApp:
        if self._tmp_path is None:
            self._temp_dir = tempfile.TemporaryDirectory()
            root = Path(self._temp_dir.name)
        else:
            root = self._tmp_path

        updates: dict[str, Any] = {
            "DEBUG": True,
            "MEDIA_ROOT": root / "media",
        }
        if self._database_url:
            schema = "test_" + uuid.uuid4().hex
            self._schema = schema
            updates["DATABASES"] = {
                "default": {
                    "url": self._database_url,
                    "options": {"connect_args": {"server_settings": {"search_path": schema}}},
                }
            }
        else:
            updates["DATABASES"] = {"default": f"sqlite+aiosqlite:///{root / 'db.sqlite3'}"}
        updates.update(self._overrides)

        if isinstance(self._base_settings, Settings):
            cfg = self._base_settings.model_copy(update=updates)
        else:
            raw: dict[str, Any] = {
                k: getattr(self._base_settings, k)
                for k in Settings.model_fields
                if hasattr(self._base_settings, k)
            }
            raw.setdefault("SECRET_KEY", secrets.token_hex(16))
            raw.update(updates)
            cfg = Settings(**raw)
        self.app = create_app(cfg)
        if self._setup is not None:
            self._setup(self.app)
        self.reg = cast("Registry", self.app.state.registry)
        self.today = Context(self.reg, cast("Any", None)).today()

        engine = self.reg.database.engines["default"]
        try:
            async with engine.begin() as conn:
                if self._schema:
                    await conn.execute(CreateSchema(self._schema))
                    self._schema_created = True
                await conn.run_sync(Model.metadata.create_all)
            await auth.sync(self.reg)
            self.client = httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app),
                base_url="http://test",
            )
            await self.client.__aenter__()
        except BaseException:
            await self.__aexit__(None, None, None)
            raise
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        client = getattr(self, "client", None)
        if client is not None:
            await client.__aexit__(None, None, None)
        reg = getattr(self, "reg", None)
        if reg is not None:
            engine = reg.database.engines["default"]
            if self._schema_created and self._schema:
                async with engine.begin() as conn:
                    await conn.execute(DropSchema(self._schema, cascade=True))
                self._schema_created = False
            await reg.database.dispose()
        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None

    def session(self, alias: str | None = None):
        return self.reg.database.session(alias)

    async def create_user(
        self,
        username: str,
        *,
        password: str | None = None,
        display_name: str | None = None,
        email: str | None = None,
        superuser: bool = False,
        roles: Sequence[str] = (),
        active: bool = True,
    ) -> auth.User:
        password_hash = auth.passwords.hash(password) if password is not None else auth.UNUSABLE
        async with self.session() as db:
            user = auth.User(
                username=username,
                display_name=display_name or username,
                email=email,
                password_hash=password_hash,
                is_superuser=superuser,
                is_active=active,
            )
            db.add(user)
            await db.flush()
            for role_name in roles:
                role = await db.scalar(select(auth.Role).where(auth.Role.name == role_name))
                if role is None:
                    raise ValueError(f"Unknown role {role_name!r}")
                db.add(auth.UserRole(user_id=user.id, role_id=role.id))
            await db.commit()
            return user

    def set_csrf(self, token: str | None = None) -> str:
        csrf = token or secrets.token_urlsafe()
        session = self._decode_session()
        session["csrf"] = csrf
        self._set_session(session)
        self.client.headers["X-CSRF-Token"] = csrf
        return csrf

    async def force_login(self, user: auth.User | str) -> auth.User:
        if isinstance(user, str):
            async with self.session() as db:
                found = await db.scalar(select(auth.User).where(auth.User.username == user))
            if found is None:
                raise ValueError(f"Unknown user {user!r}")
            account = found
        else:
            account = user
        now = time.time()
        csrf = secrets.token_urlsafe()
        payload = {
            "uid": account.id,
            "version": account.session_version,
            "start": now,
            "active": now,
            "csrf": csrf,
        }
        self._set_session(payload)
        self.client.headers["X-CSRF-Token"] = csrf
        return account

    async def login(self, username: str, password: str) -> httpx.Response:
        self.logout()
        self.set_csrf()
        response = await self.client.post(
            "/auth/login", data={"username": username, "password": password}
        )
        self._sync_csrf()
        return response

    def logout(self) -> None:
        self.client.cookies.clear()
        self.client.headers.pop("X-CSRF-Token", None)

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        response = await self.client.request(method, url, **kwargs)
        self._sync_csrf()
        return response

    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.request("POST", url, **kwargs)

    async def put(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.request("PUT", url, **kwargs)

    async def patch(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.request("PATCH", url, **kwargs)

    async def delete(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.request("DELETE", url, **kwargs)
