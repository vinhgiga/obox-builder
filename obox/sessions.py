from __future__ import annotations

import json
import secrets
import time
from base64 import b64decode, b64encode
from collections.abc import Iterator, MutableMapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from itsdangerous import BadSignature, TimestampSigner
from sqlalchemy import Boolean, DateTime, Integer, String, Text, delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped

from .db import Model, col, utcnow
from .settings import Settings, build_backend

if TYPE_CHECKING:
    from .db import Database

__all__ = [
    "CookieSessionBackend",
    "DatabaseSessionBackend",
    "SessionBackend",
    "SessionData",
    "SessionRecord",
    "build_session_backend",
    "cleanup_expired_sessions",
    "revoke_user_sessions",
]


class SessionRecord(Model):
    """Server-side HTTP session stored in the `default` database (§9)."""

    model_config = {"table": "obox_session", "database": "default"}

    session_key: Mapped[str] = col(String(128), unique=True)
    user_id: Mapped[int | None] = col(Integer, nullable=True, index=True)
    data_json: Mapped[str] = col(Text, default="{}")
    remember_me: Mapped[bool] = col(Boolean, default=False)
    created_at: Mapped[datetime] = col(DateTime(timezone=True), default=utcnow)
    last_active_at: Mapped[datetime] = col(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = col(DateTime(timezone=True), index=True)


class SessionData(MutableMapping[str, Any]):
    """Mutable session state tracking modification, rotation, and flash messages (§9)."""

    def __init__(
        self,
        initial: dict[str, Any] | None = None,
        *,
        session_key: str | None = None,
        remember_me: bool = False,
    ) -> None:
        self._data: dict[str, Any] = dict(initial) if initial else {}
        self.session_key: str | None = session_key
        self.remember_me: bool = remember_me
        self.modified: bool = False
        self.rotated: bool = False
        self.old_session_key: str | None = None
        self.deleted: bool = False

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self._data[key] = value
        self.modified = True
        self.deleted = False

    def __delitem__(self, key: str) -> None:
        del self._data[key]
        self.modified = True

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def clear(self) -> None:
        self._data.clear()
        self.modified = True
        self.deleted = True

    def rotate(self) -> str:
        """Rotate session ID on login to prevent session fixation (§9)."""
        if self.session_key and not self.old_session_key:
            self.old_session_key = self.session_key
        self.session_key = secrets.token_urlsafe(32)
        self.rotated = True
        self.modified = True
        self.deleted = False
        return self.session_key

    def add_message(self, level: str, text: str) -> None:
        msgs = list(cast("list[dict[str, str]]", self._data.get("_messages", [])))
        msgs.append({"level": level, "text": text})
        self._data["_messages"] = msgs
        self.modified = True
        self.deleted = False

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


class SessionBackend:
    """Abstract HTTP session persistence backend (§9)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def load(self, cookie_value: str | None) -> SessionData:
        raise NotImplementedError

    async def save(self, session: SessionData) -> tuple[str | None, int | None]:
        """Persist session and return (cookie_value_or_None_to_delete, max_age)."""
        raise NotImplementedError


class DatabaseSessionBackend(SessionBackend):
    """Server-side sessions stored in the `default` database (§9)."""

    def __init__(self, settings: Settings, database: Database) -> None:
        super().__init__(settings)
        self.database = database

    async def load(self, cookie_value: str | None) -> SessionData:
        if not cookie_value or len(cookie_value) > 128:
            return SessionData()
        now = datetime.now(UTC)
        async with self.database.session("default") as db:
            rec = await db.scalar(
                select(SessionRecord).where(SessionRecord.session_key == cookie_value)
            )
            if rec is None:
                return SessionData()
            created = (
                rec.created_at.replace(tzinfo=UTC)
                if rec.created_at.tzinfo is None
                else rec.created_at
            )
            last_active = (
                rec.last_active_at.replace(tzinfo=UTC)
                if rec.last_active_at.tzinfo is None
                else rec.last_active_at
            )
            expires = (
                rec.expires_at.replace(tzinfo=UTC)
                if rec.expires_at.tzinfo is None
                else rec.expires_at
            )
            max_life = (
                self.settings.SESSION_REMEMBER_MAX if rec.remember_me else self.settings.SESSION_MAX
            )
            if (
                now >= expires
                or (now - last_active).total_seconds() > self.settings.SESSION_IDLE
                or (now - created).total_seconds() > max_life
            ):
                await db.delete(rec)
                await db.commit()
                return SessionData()
            try:
                payload = cast("dict[str, Any]", json.loads(rec.data_json))
            except ValueError:
                payload = {}
            session = SessionData(
                payload,
                session_key=rec.session_key,
                remember_me=rec.remember_me,
            )
            if (now - last_active).total_seconds() >= max(60, self.settings.SESSION_IDLE / 4):
                rec.last_active_at = now
                rec.expires_at = min(
                    created + timedelta(seconds=max_life),
                    now + timedelta(seconds=self.settings.SESSION_IDLE),
                )
                await db.commit()
            return session

    async def save(self, session: SessionData) -> tuple[str | None, int | None]:
        now = datetime.now(UTC)
        async with self.database.session("default") as db:
            if session.old_session_key:
                await db.execute(
                    delete(SessionRecord).where(
                        SessionRecord.session_key == session.old_session_key
                    )
                )
            if session.deleted and not session:
                if session.session_key:
                    await db.execute(
                        delete(SessionRecord).where(
                            SessionRecord.session_key == session.session_key
                        )
                    )
                await db.commit()
                return None, 0
            if not session.modified and not session.rotated:
                return session.session_key, None
            key = session.session_key or secrets.token_urlsafe(32)
            session.session_key = key
            max_life = (
                self.settings.SESSION_REMEMBER_MAX
                if session.remember_me
                else self.settings.SESSION_MAX
            )
            idle = self.settings.SESSION_IDLE
            ttl = max_life if session.remember_me else min(max_life, idle)
            expires = now + timedelta(seconds=ttl)
            uid_raw = session.get("uid")
            user_id = int(uid_raw) if isinstance(uid_raw, int) else None
            encoded = json.dumps(session.as_dict(), default=str)
            rec = await db.scalar(select(SessionRecord).where(SessionRecord.session_key == key))
            if rec is None:
                db.add(
                    SessionRecord(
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
                rec.user_id = user_id
                rec.data_json = encoded
                rec.remember_me = session.remember_me
                rec.last_active_at = now
                rec.expires_at = expires
            await db.commit()
            return key, ttl if session.remember_me else idle


class CookieSessionBackend(SessionBackend):
    """Optional signed-cookie session backend (§9)."""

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
        max_life = self.settings.SESSION_REMEMBER_MAX if remember else self.settings.SESSION_MAX
        start = float(data.get("start", now))
        active = float(data.get("active", now))
        if now - start > max_life or now - active > self.settings.SESSION_IDLE:
            return SessionData()
        return SessionData(data, remember_me=remember)

    async def save(self, session: SessionData) -> tuple[str | None, int | None]:
        if session.deleted and not session:
            return None, 0
        if not session.modified and not session.rotated:
            return None, None
        payload = session.as_dict()
        payload["_remember"] = session.remember_me
        payload.setdefault("start", time.time())
        payload["active"] = time.time()
        raw = b64encode(json.dumps(payload, default=str).encode("utf-8"))
        signed = self._signer.sign(raw).decode("utf-8")
        max_age = (
            self.settings.SESSION_REMEMBER_MAX
            if session.remember_me
            else self.settings.SESSION_IDLE
        )
        return signed, max_age


def build_session_backend(settings: Settings, database: Database) -> SessionBackend:
    spec = settings.SESSION_BACKEND
    if isinstance(spec, str):
        if spec == "database":
            return DatabaseSessionBackend(settings, database)
        if spec == "cookie":
            return CookieSessionBackend(settings)
        backend = build_backend(spec)
    else:
        backend = build_backend(spec)
    if not isinstance(backend, SessionBackend):
        raise TypeError("SESSION_BACKEND must extend obox.sessions.SessionBackend")
    return backend


async def revoke_user_sessions(db: AsyncSession, user_id: int) -> int:
    """Revoke all server-side sessions belonging to `user_id` (§9)."""
    res = await db.execute(delete(SessionRecord).where(SessionRecord.user_id == user_id))
    return int(getattr(res, "rowcount", 0) or 0)


async def cleanup_expired_sessions(db: AsyncSession) -> int:
    """Remove expired session records from the database (§9)."""
    now = datetime.now(UTC)
    res = await db.execute(delete(SessionRecord).where(SessionRecord.expires_at <= now))
    return int(getattr(res, "rowcount", 0) or 0)
