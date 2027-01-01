"""Testing helpers for isolated Obox applications (§31)."""

from __future__ import annotations

import os
import secrets
import tempfile
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import date, datetime
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, cast

import httpx
from sqlalchemy import select
from sqlalchemy.schema import CreateSchema, DropSchema

from . import auth
from .core import Context, Registry, Settings, context
from .db import Model
from .sessions import SessionData
from .web import OboxApp, create_app

if TYPE_CHECKING:
    pass

__all__ = ["TestApp"]


class TestApp:
    """Async test harness with isolated DB, media root, force_login, API tokens, and CSRF (§31)."""

    __test__ = False

    app: OboxApp
    reg: Registry
    client: httpx.AsyncClient
    today: date

    def __init__(
        self,
        settings: Settings | ModuleType,
        *,
        tmp_path: Path | None = None,
        setup: Callable[[OboxApp], Any] | None = None,
        database_url: str | None = None,
        **overrides: Any,
    ) -> None:
        self._base_settings = settings
        self._tmp_path = tmp_path
        self._temp_dir: tempfile.TemporaryDirectory[str] | None = None
        self._setup = setup
        self._database_url = database_url if database_url is not None else os.getenv("OBOX_TEST_DB")
        self._overrides = overrides
        self._schema: str | None = None
        self._schema_created = False

    def _cookie_name(self) -> str:
        return self.reg.settings.SESSION_COOKIE_NAME

    def _raw_cookie(self) -> str | None:
        cname = self._cookie_name()
        for item in self.client.cookies.jar:
            if item.name in (cname, "session") and item.value:
                return item.value
        return None

    async def _load_session(self) -> SessionData:
        return await self.reg.session_backend.load(self._raw_cookie())

    async def _save_session(self, data: SessionData) -> str | None:
        data.modified = True
        cookie_val, _ = await self.reg.session_backend.save(data)
        cname = self._cookie_name()
        self.client.cookies.delete(cname)
        if cookie_val:
            self.client.cookies.set(cname, cookie_val, domain="test.local", path="/")
        return cookie_val

    async def _sync_csrf(self) -> str | None:
        sess = await self._load_session()
        token = sess.get("csrf")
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
            raw.setdefault("SECRET_KEY", secrets.token_hex(24))
            raw.update(updates)
            cfg = Settings(**raw)
        self.app = create_app(cfg)
        if self._setup is not None:
            self._setup(self.app)
        self.reg = cast("Registry", self.app.state.registry)
        self.today = Context(self.reg, None).today()

        # Create tables across all non-replica DBs (incl. managed=False models, UC6.19)
        try:
            for alias, engine in self.reg.database.engines.items():
                if alias in self.reg.database.replicas.values():
                    continue
                async with engine.begin() as conn:
                    if alias == "default" and self._schema:
                        await conn.execute(CreateSchema(self._schema))
                        self._schema_created = True
                    from sqlalchemy import Table

                    tables: list[Table] = [
                        cast("Table", m.__table__)
                        for name, m in self.reg.database.models.items()
                        if self.reg.database.aliases[name] == alias
                    ]
                    if alias == "default":
                        target_tables: list[Table] | None = tables or None

                        def _create_default(
                            sync_conn: Any,
                            tbls: list[Table] | None = target_tables,
                        ) -> None:
                            Model.metadata.create_all(sync_conn, tables=tbls)

                        await conn.run_sync(_create_default)
                    elif tables:

                        def _create_extra(
                            sync_conn: Any,
                            tbls: list[Table] = tables,
                        ) -> None:
                            Model.metadata.create_all(sync_conn, tables=tbls)

                        await conn.run_sync(_create_extra)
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

    def session(self, alias: str | None = None) -> Any:
        return self.reg.database.session(alias)

    def context(self, **kw: Any) -> Any:
        return context(reg=self.reg, **kw)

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
        async with self.session("default") as db:
            user = self.reg.user_model(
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

    async def create_token(
        self,
        user: auth.User,
        name: str = "test-token",
        *,
        permissions: Sequence[str] | None = None,
        expires_at: datetime | None = None,
    ) -> tuple[auth.APIToken, str]:
        async with self.context(user=user) as ctx:
            return await auth.create_api_token(
                ctx, user, name, permissions=permissions, expires_at=expires_at
            )

    async def set_csrf(self, token: str | None = None) -> str:
        csrf = token or secrets.token_urlsafe(32)
        sess = await self._load_session()
        sess["csrf"] = csrf
        await self._save_session(sess)
        self.client.headers["X-CSRF-Token"] = csrf
        return csrf

    async def force_login(self, user: auth.User | str) -> auth.User:
        if isinstance(user, str):
            async with self.session("default") as db:
                found = await db.scalar(
                    select(self.reg.user_model).where(self.reg.user_model.username == user)
                )
            if found is None:
                raise ValueError(f"Unknown user {user!r}")
            account = found
        else:
            account = user
        now = time.time()
        csrf = secrets.token_urlsafe(32)
        sess = SessionData(
            {
                "uid": account.id,
                "version": account.session_version,
                "start": now,
                "active": now,
                "csrf": csrf,
            }
        )
        sess.rotate()
        await self._save_session(sess)
        self.client.headers["X-CSRF-Token"] = csrf
        return account

    async def login(self, username: str, password: str) -> httpx.Response:
        self.logout()
        await self.set_csrf()
        response = await self.client.post(
            "/auth/login", data={"username": username, "password": password}
        )
        await self._sync_csrf()
        return response

    def logout(self) -> None:
        self.client.cookies.clear()
        self.client.headers.pop("X-CSRF-Token", None)
        self.client.headers.pop("Authorization", None)

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        response = await self.client.request(method, url, **kwargs)
        await self._sync_csrf()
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
