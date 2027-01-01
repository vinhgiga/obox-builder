from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import DateTime, Integer, String, Text, delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped

from .db import Model, col, utcnow

if TYPE_CHECKING:
    from .core import Context

__all__ = [
    "HistoryEntry",
    "get_history",
    "purge_old_history",
    "record_history",
]


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return str(obj)
    return str(obj)


class HistoryEntry(Model):
    """Per-record audit history written in the same transaction (§26)."""

    model_config = {"table": "obox_history", "database": "default"}

    table_name: Mapped[str] = col(String(128), index=True)
    record_id: Mapped[str] = col(String(64), index=True)
    action: Mapped[str] = col(String(32))
    user_id: Mapped[int | None] = col(Integer, nullable=True, index=True)
    username: Mapped[str] = col(String(150), default="")
    old_values_json: Mapped[str] = col(Text, default="{}")
    new_values_json: Mapped[str] = col(Text, default="{}")
    created_at: Mapped[datetime] = col(DateTime(timezone=True), default=utcnow, index=True)

    @property
    def old_values(self) -> dict[str, Any]:
        return cast("dict[str, Any]", json.loads(self.old_values_json))

    @property
    def new_values(self) -> dict[str, Any]:
        return cast("dict[str, Any]", json.loads(self.new_values_json))

    @property
    def changes(self) -> list[tuple[str, Any, Any]]:
        old = self.old_values
        new = self.new_values
        keys = list(dict.fromkeys([*old.keys(), *new.keys()]))
        return [(k, old.get(k), new.get(k)) for k in keys if old.get(k) != new.get(k)]


async def record_history(
    ctx: Context,
    obj: Model,
    action: str,
    *,
    old_values: Mapping[str, Any],
    new_values: Mapping[str, Any],
) -> HistoryEntry | None:
    """Record a history entry inside the current transaction (§26)."""
    if ctx.database.aliases.get(obj.__tablename__, "default") != "default":
        return None
    excluded = set(type(obj).__history_exclude__) | {"password_hash"}
    if action == "update":
        old_diff: dict[str, Any] = {}
        new_diff: dict[str, Any] = {}
        for key in set(old_values) | set(new_values):
            if key in excluded:
                continue
            ov = old_values.get(key)
            nv = new_values.get(key)
            if ov != nv:
                old_diff[key] = ov
                new_diff[key] = nv
        if not old_diff and not new_diff:
            return None
        old_clean, new_clean = old_diff, new_diff
    else:
        old_clean = {k: v for k, v in old_values.items() if k not in excluded}
        new_clean = {k: v for k, v in new_values.items() if k not in excluded}

    user_id = getattr(ctx.user, "id", None)
    username = (
        getattr(ctx.user, "display_name", None)
        or getattr(ctx.user, "username", None)
        or ("system" if ctx.elevated else "anonymous")
    )
    entry = HistoryEntry(
        table_name=obj.__tablename__,
        record_id=str(getattr(obj, "id", "")),
        action=action,
        user_id=user_id,
        username=str(username),
        old_values_json=json.dumps(old_clean, default=_json_default),
        new_values_json=json.dumps(new_clean, default=_json_default),
    )
    ctx.db.add(entry)
    await ctx.db.flush()
    return entry


async def get_history(
    db: AsyncSession,
    model: type[Model],
    record_id: Any,
    *,
    limit: int = 100,
) -> list[HistoryEntry]:
    stmt = (
        select(HistoryEntry)
        .where(
            HistoryEntry.table_name == model.__tablename__,
            HistoryEntry.record_id == str(record_id),
        )
        .order_by(HistoryEntry.created_at.desc(), HistoryEntry.id.desc())
        .limit(limit)
    )
    return list(await db.scalars(stmt))


async def purge_old_history(db: AsyncSession, retention_days: int) -> int:
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    res = await db.execute(delete(HistoryEntry).where(HistoryEntry.created_at < cutoff))
    return int(getattr(res, "rowcount", 0) or 0)
