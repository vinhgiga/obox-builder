from __future__ import annotations

import json
import secrets
import time
from base64 import b64decode, b64encode
from collections.abc import Iterator, MutableMapping
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from itsdangerous import BadSignature, TimestampSigner
from sqlalchemy import (
    Boolean,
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
from sqlalchemy.ext.asyncio import AsyncSession

from .runtime import DEFAULT_METADATA, INFRA_TABLES, UnitOfWork, build_backend, utcnow
from .settings import Settings

session_table = Table(
    "obox_session",
    DEFAULT_METADATA,
    Column("id", Integer, primary_key=True),
    Column("session_key", String(128), unique=True, nullable=False),
    Column("user_id", Integer, nullable=True, index=True),
    Column("data_json", Text, nullable=False, default="{}"),
    Column("remember_me", Boolean, nullable=False, default=False),
    Column("created_at", DateTime(timezone=True), nullable=False, default=utcnow),
    Column("last_active_at", DateTime(timezone=True), nullable=False, default=utcnow),
    Column("expires_at", DateTime(timezone=True), nullable=False, index=True),
)
INFRA_TABLES.append(session_table)


class SessionData(MutableMapping[str, Any]):
    def __init__(
        self,
        initial: dict[str, Any] | None = None,
        *,
        session_key: str | None = None,
        remember_me: bool = False,
    ) -> None:
        self._data: dict[str, Any] = dict(initial) if initial else {}
        self.session_key, self.remember_me = session_key, remember_me
        self.modified = self.rotated = self.deleted = False
        self.old_session_key: str | None = None

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self._data[key] = value
        self.modified, self.deleted = True, False

    def __delitem__(self, key: str) -> None:
        del self._data[key]
        self.modified = True

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def clear(self) -> None:
        self._data.clear()
        self.modified = self.deleted = True

    def rotate(self) -> str:
        if self.session_key and not self.old_session_key:
            self.old_session_key = self.session_key
        self.session_key = secrets.token_urlsafe(32)
        self.rotated = self.modified = True
        self.deleted = False
        return self.session_key

    def add_message(self, level: str, text: str) -> None:
        msgs = list(cast("list[dict[str, str]]", self._data.get("_messages", [])))
        msgs.append({"level": level, "text": text})
        self._data["_messages"] = msgs
        self.modified, self.deleted = True, False

    def pop_messages(self) -> list[dict[str, str]]:
        raw = self._data.pop("_messages", None)
        if not raw:
            return []
        self.modified = True
        return list(cast("list[dict[str, str]]", raw))

    def peek_messages(self) -> list[dict[str, str]]:
        raw = self._data.get("_messages")
        return list(cast("list[dict[str, str]]", raw)) if raw else []

    def as_dict(self) -> dict[str, Any]:
        return dict(self._data)


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


class SessionBackend:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _max_life(self, remember: bool) -> int:
        return self.settings.SESSION_REMEMBER_MAX if remember else self.settings.SESSION_MAX

    async def load(self, cookie_value: str | None) -> SessionData:
        raise NotImplementedError

    async def save(self, session: SessionData) -> tuple[str | None, int | None]:
        raise NotImplementedError


class DatabaseSessionBackend(SessionBackend):
    def __init__(self, settings: Settings, database: Any) -> None:
        super().__init__(settings)
        self.database = database

    async def load(self, cookie_value: str | None) -> SessionData:
        if not cookie_value or len(cookie_value) > 128:
            return SessionData()
        now = datetime.now(UTC)
        async with self.database.session("default") as db:
            rec = (
                (
                    await db.execute(
                        select(session_table).where(session_table.c.session_key == cookie_value)
                    )
                )
                .mappings()
                .first()
            )
            if rec is None:
                return SessionData()
            created, last_active, expires = (
                _as_utc(rec["created_at"]),
                _as_utc(rec["last_active_at"]),
                _as_utc(rec["expires_at"]),
            )
            max_life = self._max_life(bool(rec["remember_me"]))
            if (
                now >= expires
                or (now - last_active).total_seconds() > self.settings.SESSION_IDLE
                or (now - created).total_seconds() > max_life
            ):
                await db.execute(
                    delete(session_table).where(session_table.c.session_key == cookie_value)
                )
                await UnitOfWork.commit_session(db)
                return SessionData()
            try:
                payload = cast("dict[str, Any]", json.loads(rec["data_json"]))
            except ValueError:
                payload = {}
            session = SessionData(
                payload, session_key=rec["session_key"], remember_me=bool(rec["remember_me"])
            )
            if (now - last_active).total_seconds() >= max(60, self.settings.SESSION_IDLE / 4):
                new_exp = min(
                    created + timedelta(seconds=max_life),
                    now + timedelta(seconds=self.settings.SESSION_IDLE),
                )
                await db.execute(
                    update(session_table)
                    .where(session_table.c.session_key == cookie_value)
                    .values(last_active_at=now, expires_at=new_exp)
                )
                await UnitOfWork.commit_session(db)
            return session

    async def save(self, session: SessionData) -> tuple[str | None, int | None]:
        now = datetime.now(UTC)
        async with self.database.session("default") as db:
            if session.old_session_key:
                await db.execute(
                    delete(session_table).where(
                        session_table.c.session_key == session.old_session_key
                    )
                )
            if session.deleted and not session:
                if session.session_key:
                    await db.execute(
                        delete(session_table).where(
                            session_table.c.session_key == session.session_key
                        )
                    )
                await UnitOfWork.commit_session(db)
                return None, 0
            if not session.modified and not session.rotated:
                return session.session_key, None
            key = session.session_key or secrets.token_urlsafe(32)
            session.session_key = key
            max_life, idle = self._max_life(session.remember_me), self.settings.SESSION_IDLE
            ttl = max_life if session.remember_me else min(max_life, idle)
            expires = now + timedelta(seconds=ttl)
            uid_raw = session.get("uid")
            user_id = int(uid_raw) if isinstance(uid_raw, int) else None
            encoded = json.dumps(session.as_dict(), default=str)
            exists = await db.scalar(
                select(session_table.c.id).where(session_table.c.session_key == key)
            )
            if exists is None:
                await db.execute(
                    insert(session_table).values(
                        session_key=key,
                        user_id=user_id,
                        data_json=encoded,
                        remember_me=session.remember_me,
                        created_at=now,
                        last_active_at=now,
                        expires_at=expires,
                    )
                )
            else:
                await db.execute(
                    update(session_table)
                    .where(session_table.c.session_key == key)
                    .values(
                        user_id=user_id,
                        data_json=encoded,
                        remember_me=session.remember_me,
                        last_active_at=now,
                        expires_at=expires,
                    )
                )
            await UnitOfWork.commit_session(db)
            return key, ttl if session.remember_me else idle


class CookieSessionBackend(SessionBackend):
    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self._signer = TimestampSigner(settings.SECRET_KEY)

    async def load(self, cookie_value: str | None) -> SessionData:
        if not cookie_value:
            return SessionData()
        try:
            raw = self._signer.unsign(
                cookie_value.encode("utf-8"),
                max_age=max(self.settings.SESSION_REMEMBER_MAX, self.settings.SESSION_MAX),
            )
            data = cast("dict[str, Any]", json.loads(b64decode(raw)))
        except (BadSignature, ValueError):
            return SessionData()
        now = time.time()
        remember = bool(data.get("_remember", False))
        if (
            now - float(data.get("start", now)) > self._max_life(remember)
            or now - float(data.get("active", now)) > self.settings.SESSION_IDLE
        ):
            return SessionData()
        return SessionData(data, remember_me=remember)

    async def save(self, session: SessionData) -> tuple[str | None, int | None]:
        if session.deleted and not session:
            return None, 0
        if not session.modified and not session.rotated:
            return None, None
        payload = {**session.as_dict(), "_remember": session.remember_me, "active": time.time()}
        payload.setdefault("start", payload["active"])
        raw = b64encode(json.dumps(payload, default=str).encode("utf-8"))
        signed = self._signer.sign(raw).decode("utf-8")
        return signed, (
            self.settings.SESSION_REMEMBER_MAX
            if session.remember_me
            else self.settings.SESSION_IDLE
        )


def build_session_backend(settings: Settings, database: Any) -> SessionBackend:
    spec = settings.SESSION_BACKEND
    if spec == "database":
        return DatabaseSessionBackend(settings, database)
    if spec == "cookie":
        return CookieSessionBackend(settings)
    backend = build_backend(spec)
    if not isinstance(backend, SessionBackend):
        raise TypeError("SESSION_BACKEND must extend obox.sessions.SessionBackend")
    return backend


async def revoke_user_sessions(db: AsyncSession, user_id: int) -> int:
    res = await db.execute(delete(session_table).where(session_table.c.user_id == user_id))
    return int(getattr(res, "rowcount", 0) or 0)


async def cleanup_expired_sessions(db: AsyncSession) -> int:
    res = await db.execute(
        delete(session_table).where(session_table.c.expires_at <= datetime.now(UTC))
    )
    return int(getattr(res, "rowcount", 0) or 0)
