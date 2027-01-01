from __future__ import annotations

import hashlib
import inspect
import json
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from functools import wraps
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import DateTime, String, Text, delete, select
from sqlalchemy.orm import Mapped

from .db import Model, col
from .settings import Settings, build_backend

if TYPE_CHECKING:
    from .db import Database

__all__ = [
    "CacheBackend",
    "CacheEntry",
    "DatabaseCache",
    "MemoryCache",
    "build_cache_backend",
    "cache_fragment",
    "cached",
]


class CacheEntry(Model):
    model_config = {"table": "obox_cache", "database": "default"}

    cache_key: Mapped[str] = col(String(255), unique=True)
    value_json: Mapped[str] = col(Text)
    tags_json: Mapped[str] = col(Text, default="[]")
    expires_at: Mapped[datetime | None] = col(DateTime(timezone=True), nullable=True)


class CacheBackend:
    """Async cache backend supporting TTL and tag-based invalidation (§10)."""

    def __init__(self, default_ttl: int = 300) -> None:
        self.default_ttl = default_ttl

    async def get(self, key: str, default: Any = None) -> Any:
        raise NotImplementedError

    async def set(
        self,
        key: str,
        value: Any,
        *,
        ttl: int | None = None,
        tags: Sequence[str] = (),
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
    """Per-process async in-memory LRU cache with TTL and tag invalidation."""

    def __init__(self, default_ttl: int = 300, max_size: int = 2048) -> None:
        super().__init__(default_ttl=default_ttl)
        self.max_size = max_size
        self._store: OrderedDict[str, tuple[float | None, Any, set[str]]] = OrderedDict()
        self._tags: dict[str, set[str]] = {}

    def _evict_key(self, key: str) -> None:
        entry = self._store.pop(key, None)
        if entry is None:
            return
        _, _, entry_tags = entry
        for tag in entry_tags:
            members = self._tags.get(tag)
            if members is not None:
                members.discard(key)
                if not members:
                    del self._tags[tag]

    async def get(self, key: str, default: Any = None) -> Any:
        entry = self._store.get(key)
        if entry is None:
            return default
        expires, value, _ = entry
        if expires is not None and time.monotonic() >= expires:
            self._evict_key(key)
            return default
        self._store.move_to_end(key)
        return value

    async def set(
        self,
        key: str,
        value: Any,
        *,
        ttl: int | None = None,
        tags: Sequence[str] = (),
    ) -> None:
        self._evict_key(key)
        effective_ttl = self.default_ttl if ttl is None else ttl
        expires = time.monotonic() + effective_ttl if effective_ttl > 0 else None
        tag_set = set(tags)
        self._store[key] = (expires, value, tag_set)
        for tag in tag_set:
            self._tags.setdefault(tag, set()).add(key)
        while len(self._store) > self.max_size:
            oldest_key = next(iter(self._store))
            self._evict_key(oldest_key)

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
    """Database-backed cache stored in the `default` database (`obox_cache`)."""

    def __init__(self, database: Database, default_ttl: int = 300) -> None:
        super().__init__(default_ttl=default_ttl)
        self.database = database

    async def get(self, key: str, default: Any = None) -> Any:
        now = datetime.now(UTC)
        async with self.database.session("default") as db:
            entry = await db.scalar(select(CacheEntry).where(CacheEntry.cache_key == key))
            if entry is None:
                return default
            if entry.expires_at is not None:
                exp = (
                    entry.expires_at.replace(tzinfo=UTC)
                    if entry.expires_at.tzinfo is None
                    else entry.expires_at
                )
                if exp <= now:
                    await db.delete(entry)
                    await db.commit()
                    return default
            return json.loads(entry.value_json)

    async def set(
        self,
        key: str,
        value: Any,
        *,
        ttl: int | None = None,
        tags: Sequence[str] = (),
    ) -> None:
        effective_ttl = self.default_ttl if ttl is None else ttl
        expires_at = (
            datetime.now(UTC) + timedelta(seconds=effective_ttl) if effective_ttl > 0 else None
        )
        encoded = json.dumps(value, default=str)
        encoded_tags = json.dumps(sorted(set(tags)))
        async with self.database.session("default") as db:
            entry = await db.scalar(select(CacheEntry).where(CacheEntry.cache_key == key))
            if entry is None:
                db.add(
                    CacheEntry(
                        cache_key=key,
                        value_json=encoded,
                        tags_json=encoded_tags,
                        expires_at=expires_at,
                    )
                )
            else:
                entry.value_json = encoded
                entry.tags_json = encoded_tags
                entry.expires_at = expires_at
            await db.commit()

    async def delete(self, key: str) -> None:
        async with self.database.session("default") as db:
            await db.execute(delete(CacheEntry).where(CacheEntry.cache_key == key))
            await db.commit()

    async def invalidate_tag(self, tag: str) -> int:
        async with self.database.session("default") as db:
            rows = list(await db.scalars(select(CacheEntry)))
            removed = 0
            for row in rows:
                tags = cast("list[str]", json.loads(row.tags_json))
                if tag in tags:
                    await db.delete(row)
                    removed += 1
            if removed:
                await db.commit()
            return removed

    async def clear(self) -> None:
        async with self.database.session("default") as db:
            await db.execute(delete(CacheEntry))
            await db.commit()


def build_cache_backend(settings: Settings, database: Database) -> CacheBackend:
    spec = settings.CACHE_BACKEND
    if isinstance(spec, str):
        if spec == "memory":
            return MemoryCache(
                default_ttl=settings.CACHE_DEFAULT_TTL,
                max_size=settings.CACHE_MAX_SIZE,
            )
        if spec == "database":
            return DatabaseCache(database, default_ttl=settings.CACHE_DEFAULT_TTL)
        backend = build_backend(spec)
    else:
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
    from .core import current

    ctx = current.get(None)
    parts: list[str] = [base]
    if ctx is not None:
        if include_locale:
            parts.append(f"lang={ctx.locale.language}")
        if include_scope:
            uid = getattr(ctx.user, "id", None)
            if uid:
                perms = ",".join(sorted(ctx.grants)) if not ctx.user.is_superuser else "*"
                parts.append(f"u={uid}:p={hashlib.sha256(perms.encode()).hexdigest()[:12]}")
            else:
                parts.append("anon")
    parts.extend(repr(item) for item in extra)
    raw = "|".join(parts)
    if len(raw) <= 220:
        return raw
    return f"{base[:64]}:{hashlib.sha256(raw.encode()).hexdigest()}"


def cached(
    *,
    ttl: int | None = None,
    tags: Sequence[str] = (),
    key_prefix: str | None = None,
    vary_locale: bool = True,
    vary_scope: bool = True,
) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
    """Decorator caching async function results with TTL and tag invalidation (§10)."""

    def decorator(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        prefix = key_prefix or f"{fn.__module__}.{fn.__qualname__}"

        @wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            from .core import current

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
                key,
                lambda: fn(*args, **kwargs),
                ttl=ttl,
                tags=tags,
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
    """Cache rendered HTML fragments; shared caches never store authenticated HTML (§10)."""
    from .core import current

    ctx = current.get(None)
    if ctx is None:
        result = render_fn()
        return await result if inspect.isawaitable(result) else result
    if getattr(ctx.user, "id", None) and not allow_authenticated:
        result = render_fn()
        return await result if inspect.isawaitable(result) else result
    key = _scoped_key(f"frag:{name}", include_locale=True, include_scope=False)
    value = await ctx.reg.cache.get_or_set(key, render_fn, ttl=ttl, tags=tags)
    return str(value)
