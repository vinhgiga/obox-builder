from __future__ import annotations

import hashlib
import inspect
import json
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from functools import wraps
from typing import Any, cast

from sqlalchemy import (
    Column,
    DateTime,
    Integer,
    String,
    Table,
    Text,
    delete,
    insert,
    select,
    update,
)

from .runtime import DEFAULT_METADATA, INFRA_TABLES, UnitOfWork, build_backend, current
from .settings import Settings

cache_table = Table(
    "obox_cache",
    DEFAULT_METADATA,
    Column("id", Integer, primary_key=True),
    Column("cache_key", String(255), unique=True, nullable=False),
    Column("value_json", Text, nullable=False),
    Column("tags_json", Text, nullable=False, default="[]"),
    Column("expires_at", DateTime(timezone=True), nullable=True),
)
INFRA_TABLES.append(cache_table)


class CacheBackend:
    def __init__(self, default_ttl: int = 300) -> None:
        self.default_ttl = default_ttl

    async def get(self, key: str, default: Any = None) -> Any:
        raise NotImplementedError

    async def set(
        self, key: str, value: Any, *, ttl: int | None = None, tags: Sequence[str] = ()
    ) -> None:
        raise NotImplementedError

    async def delete(self, key: str) -> None:
        raise NotImplementedError

    async def get_or_set(
        self,
        key: str,
        factory: Callable[[], Any] | Callable[[], Awaitable[Any]],
        *,
        ttl: int | None = None,
        tags: Sequence[str] = (),
    ) -> Any:
        sentinel = object()
        existing = await self.get(key, sentinel)
        if existing is not sentinel:
            return existing
        value = factory()
        if inspect.isawaitable(value):
            value = await value
        await self.set(key, value, ttl=ttl, tags=tags)
        return value

    async def invalidate_tag(self, tag: str) -> int:
        raise NotImplementedError

    async def clear(self) -> None:
        raise NotImplementedError


class MemoryCache(CacheBackend):
    def __init__(self, default_ttl: int = 300, max_size: int = 2048) -> None:
        super().__init__(default_ttl=default_ttl)
        self.max_size = max_size
        self._store: OrderedDict[str, tuple[float | None, Any, set[str]]] = OrderedDict()
        self._tags: dict[str, set[str]] = {}

    def _evict_key(self, key: str) -> None:
        entry = self._store.pop(key, None)
        if entry is None:
            return
        for tag in entry[2]:
            if (members := self._tags.get(tag)) is not None:
                members.discard(key)
                if not members:
                    del self._tags[tag]

    async def get(self, key: str, default: Any = None) -> Any:
        entry = self._store.get(key)
        if entry is None:
            return default
        if entry[0] is not None and time.monotonic() >= entry[0]:
            self._evict_key(key)
            return default
        self._store.move_to_end(key)
        return entry[1]

    async def set(
        self, key: str, value: Any, *, ttl: int | None = None, tags: Sequence[str] = ()
    ) -> None:
        self._evict_key(key)
        eff = self.default_ttl if ttl is None else ttl
        expires = time.monotonic() + eff if eff > 0 else None
        tag_set = set(tags)
        self._store[key] = (expires, value, tag_set)
        for tag in tag_set:
            self._tags.setdefault(tag, set()).add(key)
        while len(self._store) > self.max_size:
            self._evict_key(next(iter(self._store)))

    async def delete(self, key: str) -> None:
        self._evict_key(key)

    async def invalidate_tag(self, tag: str) -> int:
        keys = list(self._tags.get(tag, ()))
        for key in keys:
            self._evict_key(key)
        return len(keys)

    async def clear(self) -> None:
        self._store.clear()
        self._tags.clear()


class DatabaseCache(CacheBackend):
    def __init__(self, database: Any, default_ttl: int = 300) -> None:
        super().__init__(default_ttl=default_ttl)
        self.database = database

    async def get(self, key: str, default: Any = None) -> Any:
        now = datetime.now(UTC)
        async with self.database.session("default") as db:
            row = (
                (await db.execute(select(cache_table).where(cache_table.c.cache_key == key)))
                .mappings()
                .first()
            )
            if row is None:
                return default
            if (exp := row["expires_at"]) is not None:
                exp = exp.replace(tzinfo=UTC) if exp.tzinfo is None else exp
                if exp <= now:
                    await db.execute(delete(cache_table).where(cache_table.c.cache_key == key))
                    await UnitOfWork.commit_session(db)
                    return default
            return json.loads(row["value_json"])

    async def set(
        self, key: str, value: Any, *, ttl: int | None = None, tags: Sequence[str] = ()
    ) -> None:
        eff = self.default_ttl if ttl is None else ttl
        expires_at = datetime.now(UTC) + timedelta(seconds=eff) if eff > 0 else None
        encoded, encoded_tags = json.dumps(value, default=str), json.dumps(sorted(set(tags)))
        async with UnitOfWork.session(self.database, "default") as db:
            exists = await db.scalar(select(cache_table.c.id).where(cache_table.c.cache_key == key))
            if exists is None:
                await db.execute(
                    insert(cache_table).values(
                        cache_key=key,
                        value_json=encoded,
                        tags_json=encoded_tags,
                        expires_at=expires_at,
                    )
                )
            else:
                await db.execute(
                    update(cache_table)
                    .where(cache_table.c.cache_key == key)
                    .values(value_json=encoded, tags_json=encoded_tags, expires_at=expires_at)
                )

    async def delete(self, key: str) -> None:
        async with UnitOfWork.session(self.database, "default") as db:
            await db.execute(delete(cache_table).where(cache_table.c.cache_key == key))

    async def invalidate_tag(self, tag: str) -> int:
        async with self.database.session("default") as db:
            rows = (await db.execute(select(cache_table.c.id, cache_table.c.tags_json))).all()
            ids = [r[0] for r in rows if tag in cast("list[str]", json.loads(r[1]))]
            if ids:
                await db.execute(delete(cache_table).where(cache_table.c.id.in_(ids)))
                await UnitOfWork.commit_session(db)
            return len(ids)

    async def clear(self) -> None:
        async with UnitOfWork.session(self.database, "default") as db:
            await db.execute(delete(cache_table))


def build_cache_backend(settings: Settings, database: Any) -> CacheBackend:
    spec = settings.CACHE_BACKEND
    if spec == "memory":
        return MemoryCache(default_ttl=settings.CACHE_DEFAULT_TTL, max_size=settings.CACHE_MAX_SIZE)
    if spec == "database":
        return DatabaseCache(database, default_ttl=settings.CACHE_DEFAULT_TTL)
    backend = build_backend(spec)
    if not isinstance(backend, CacheBackend):
        raise TypeError("CACHE_BACKEND must extend obox.cache.CacheBackend")
    return backend


def _scoped_key(
    base: str,
    *,
    include_locale: bool = True,
    include_scope: bool = True,
    extra: Iterable[Any] = (),
) -> str:
    ctx = current.get(None)
    parts: list[str] = [base]
    if ctx is not None:
        if include_locale:
            parts.append(f"lang={ctx.locale.language}")
        if include_scope:
            if uid := getattr(ctx.user, "id", None):
                perms = ",".join(sorted(ctx.grants)) if not ctx.user.is_superuser else "*"
                parts.append(f"u={uid}:p={hashlib.sha256(perms.encode()).hexdigest()[:12]}")
            else:
                parts.append("anon")
    parts.extend(repr(item) for item in extra)
    raw = "|".join(parts)
    return raw if len(raw) <= 220 else f"{base[:64]}:{hashlib.sha256(raw.encode()).hexdigest()}"


def cached(
    *,
    ttl: int | None = None,
    tags: Sequence[str] = (),
    key_prefix: str | None = None,
    vary_locale: bool = True,
    vary_scope: bool = True,
) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
    def decorator(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        prefix = key_prefix or f"{fn.__module__}.{fn.__qualname__}"

        @wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            ctx = current.get(None)
            if ctx is None:
                return await fn(*args, **kwargs)
            key = _scoped_key(
                prefix,
                include_locale=vary_locale,
                include_scope=vary_scope,
                extra=(args, sorted(kwargs.items())),
            )
            return await ctx.reg.cache.get_or_set(
                key, lambda: fn(*args, **kwargs), ttl=ttl, tags=tags
            )

        return wrapper

    return decorator


async def cache_fragment(
    name: str,
    render_fn: Callable[[], str | Awaitable[str]],
    *,
    ttl: int | None = None,
    tags: Sequence[str] = (),
    allow_authenticated: bool = False,
) -> str:
    ctx = current.get(None)
    if ctx is None or (getattr(ctx.user, "id", None) and not allow_authenticated):
        result = render_fn()
        return await result if inspect.isawaitable(result) else result
    key = _scoped_key(f"frag:{name}", include_locale=True, include_scope=False)
    return str(await ctx.reg.cache.get_or_set(key, render_fn, ttl=ttl, tags=tags))
