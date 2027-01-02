"""Low-level runtime primitives shared across all layers (Layer 0)."""

from __future__ import annotations

import importlib
import inspect
import json
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from types import ModuleType
from typing import Any, Literal, cast

from sqlalchemy import DateTime, MetaData, Table, TypeDecorator
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

current: ContextVar[Any] = ContextVar("obox_ctx", default=None)

Color = Literal[
    "primary",
    "secondary",
    "success",
    "danger",
    "warning",
    "info",
    "blue",
    "azure",
    "indigo",
    "purple",
    "pink",
    "red",
    "orange",
    "yellow",
    "lime",
    "green",
    "teal",
    "cyan",
    "dark",
    "light",
    "muted",
]

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s",
    "pk": "pk_%(table_name)s",
}
DEFAULT_METADATA = MetaData(naming_convention=NAMING_CONVENTION)
INFRA_TABLES: list[Table] = []

_MODULE_ALIASES: dict[str, str] = {
    "obox.auth": "obox.contrib.auth",
    "obox.files": "obox.contrib.attachments",
    "obox.uploads": "obox.contrib.attachments",
    "obox.comments": "obox.contrib.comments",
    "obox.tasks": "obox.contrib.tasks",
    "obox.middleware": "obox.core.middleware",
    "obox.mail": "obox.infra.mail",
    "obox.cache": "obox.infra.cache",
    "obox.sessions": "obox.infra.sessions",
    "obox.storage": "obox.infra.storage",
    "obox.i18n": "obox.infra.i18n",
    "obox.migrate": "obox.infra.migrate",
    "obox.assets": "obox.infra.assets",
    "obox.excel": "obox.infra.excel",
    "obox.settings": "obox.infra.settings",
}


def resolve_module_name(name: str) -> str:
    return _MODULE_ALIASES.get(name, name)


def import_string(dotted_path: str) -> Any:
    """Import an attribute from a dotted module path ('pkg.mod.Attr' or 'pkg.mod:Attr')."""
    if ":" in dotted_path:
        module_path, _, attr = dotted_path.partition(":")
    else:
        module_path, _, attr = dotted_path.rpartition(".")
    if not module_path or not attr:
        raise ValueError(f"Invalid dotted path {dotted_path!r}")
    return getattr(importlib.import_module(resolve_module_name(module_path)), attr)


def build_backend(spec: str | dict[str, Any] | Any) -> Any:
    """Instantiate a backend from a dotted path, {'NAME': ..., 'OPTIONS': ...} dict, or object."""
    if isinstance(spec, str):
        name, options = spec, {}
    elif isinstance(spec, dict):
        spec_dict = cast("dict[str, Any]", spec)
        name = spec_dict.get("NAME") or spec_dict.get("BACKEND")
        options = spec_dict.get("OPTIONS", {})
        if not isinstance(name, str) or not isinstance(options, dict):
            raise ValueError(f"Invalid backend specification {spec!r}")
    else:
        return spec
    try:
        component = import_string(name)
        return component(**options) if callable(component) else component
    except (ImportError, AttributeError, TypeError) as error:
        raise ValueError(f"Invalid backend {name!r}") from error


def optional(name: str) -> ModuleType | None:
    target = resolve_module_name(name)
    try:
        return importlib.import_module(target)
    except ModuleNotFoundError as e:
        if e.name != target:
            raise
        return None


def on(name: str) -> Callable[[Any], Any]:
    def register(fn: Any) -> Any:
        fn._event = name
        return fn

    return register


async def call(fn: Any, *args: Any, **kw: Any) -> Any:
    if fn:
        value = fn(*args, **kw)
        return await value if inspect.isawaitable(value) else value
    return None


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    impl = DateTime(timezone=True)
    cache_ok = True

    @property
    def python_type(self) -> type[datetime]:
        return datetime

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        return value.astimezone(UTC) if value and value.tzinfo else value

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        return value.replace(tzinfo=UTC) if value and not value.tzinfo else value


def _translate_msg(text: Any, params: Mapping[str, object]) -> str:
    if ctx := current.get(None):
        return str(ctx.locale.gettext(text, **params))
    s = str(text)
    return s.format(**params) if params else s


class DomainError(Exception):
    """Base for expected domain exceptions (validation, conflict, filter, protected delete)."""


class LoginRequired(Exception):  # noqa: N818
    """Internal signal raised by Context.require() when HTML requests need login redirect."""


class FilterError(DomainError, ValueError):
    """Invalid filter expression — maps to HTTP 400 Bad Request (§16.5)."""

    def __init__(self, message: str, **values: str) -> None:
        super().__init__(message.format(**values) if values else message)
        self.message = message
        self.values = values


class FormError(DomainError, ValueError):
    """Structured form validation failure mapping field names to messages."""

    def __init__(self, errors: Mapping[str, str], message: str = "") -> None:
        self.errors = dict(errors)
        super().__init__(message or next(iter(self.errors.values()), "Validation error"))


class ValidationError(DomainError, ValueError):
    """A user-facing validation failure (overall, single field, or field mapping)."""

    def __init__(
        self,
        message: Any,
        *,
        field: str | None = None,
        **params: object,
    ) -> None:
        if isinstance(message, Mapping):
            if field is not None:
                raise TypeError("Cannot pass both a field mapping and field=")
            if not message:
                raise ValueError("ValidationError mapping cannot be empty")
            self.errors: dict[str, str] = {
                str(k): _translate_msg(str(v), params)
                for k, v in cast("Mapping[Any, Any]", message).items()
            }
            self.field: str | None = next(iter(self.errors))
            self.message: str = self.errors[self.field]
        else:
            self.message = _translate_msg(message, params)
            self.field = field
            self.errors = {field: self.message} if field is not None else {}
        super().__init__(self.message)


class ConflictError(DomainError, ValueError):
    """A user-facing conflict failure (HTTP 409)."""

    def __init__(self, message: Any, **params: object) -> None:
        self.message = _translate_msg(message, params)
        super().__init__(self.message)


class UnitOfWork:
    """The sole commit/rollback/file-cleanup/on_commit coordinator (§3.3)."""

    def __init__(self, ctx: Any, *, owns_db: bool | None = None) -> None:
        self.ctx = ctx
        self._owns_db = ctx.owns_db if owns_db is None else owns_db
        self._outer = self._committed = self._rolled_back = self._on_commit_ran = False

    @staticmethod
    async def commit_session(db: AsyncSession) -> None:
        await db.commit()

    @staticmethod
    @asynccontextmanager
    async def session(
        database: Any, alias: str | None = None
    ) -> AsyncGenerator[AsyncSession, None]:
        async with database.session(alias) as db:
            try:
                yield db
                await UnitOfWork.commit_session(db)
            except BaseException:
                await db.rollback()
                raise

    async def __aenter__(self) -> UnitOfWork:
        if self.ctx.active_uow is None:
            self.ctx.active_uow = self
            self._outer = True
            return self
        return cast("UnitOfWork", self.ctx.active_uow)

    async def commit(self) -> None:
        if self._committed or self._rolled_back:
            return
        if self.ctx.has_db:
            await self.commit_session(self.ctx.db)
        self._committed = True
        self.ctx.memo["_committed"] = True

    async def rollback(self) -> None:
        self._rolled_back = True
        self.ctx.memo["_rollback"] = True
        if self.ctx.has_db:
            await self.ctx.db.rollback()
        self.ctx.clear_on_commit()

    async def finish_status(self, status_code: int) -> None:
        if self._committed or self._rolled_back:
            return
        if status_code >= 400 or self.ctx.memo.get("_rollback"):
            await self.rollback()
        else:
            await self.commit()

    async def finish(self, response: Response) -> Response:
        if response.status_code >= 400 or self.ctx.memo.get("_rollback"):
            await self.rollback()
            if self.ctx.has_request and getattr(self.ctx.request.state, "obox_api", False):
                response.headers.setdefault("Cache-Control", "no-store")
            return response
        await self.commit()
        if self.ctx.events and (topics := await self.ctx.notify()):
            response.headers["HX-Trigger"] = json.dumps(topics)
        if self.ctx.settings.DEBUG:
            response.headers["X-Obox-Queries"] = str(self.ctx.queries)
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    async def _cleanup(self) -> None:
        committed = self._committed and not self._rolled_back
        reg = self.ctx.reg
        if not committed:
            for p in self.ctx.created:
                p.unlink(missing_ok=True)
            for key in self.ctx.created_storage_keys:
                await reg.storage.delete(key)
        removed_keys = list(self.ctx.db.info.get("removed_files", [])) if self.ctx.has_db else []
        if self._owns_db and self.ctx.has_db:
            await self.ctx.close_db()
        if committed:
            for key in (*removed_keys, *self.ctx.removed_storage_keys):
                await reg.storage.delete(key)
            for p in self.ctx.removed:
                p.unlink(missing_ok=True)
            if not self._on_commit_ran:
                self._on_commit_ran = True
                await self.ctx.run_on_commit()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if not self._outer:
            if exc_type is not None:
                await self.rollback()
            return
        try:
            if self._owns_db:
                if exc_type is not None or self.ctx.memo.get("_rollback"):
                    await self.rollback()
                elif not self._committed and not self._rolled_back:
                    await self.commit()
        finally:
            await self._cleanup()
            self.ctx.active_uow = None
