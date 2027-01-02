from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from enum import Enum
from typing import Any, cast

from sqlalchemy import DateTime, Integer, String, Text, delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped

from obox.infra.runtime import utcnow

from .model import Model, col


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Enum):
        return obj.value
    return obj.isoformat() if isinstance(obj, (datetime, date)) else str(obj)


class HistoryEntry(Model):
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
        old, new = self.old_values, self.new_values
        return [
            (k, old.get(k), new.get(k))
            for k in dict.fromkeys([*old, *new])
            if old.get(k) != new.get(k)
        ]


async def record_history(
    ctx: Any,
    obj: Model,
    action: str,
    *,
    old_values: Mapping[str, Any],
    new_values: Mapping[str, Any],
) -> HistoryEntry | None:
    if ctx.database.aliases.get(obj.__tablename__, "default") != "default":
        return None
    excluded = set(type(obj).__history_exclude__) | {"password_hash"}
    if action == "update":
        old_clean: dict[str, Any] = {}
        new_clean: dict[str, Any] = {}
        for key in (set(old_values) | set(new_values)) - excluded:
            if old_values.get(key) != new_values.get(key):
                old_clean[key], new_clean[key] = old_values.get(key), new_values.get(key)
        if not old_clean and not new_clean:
            return None
    else:
        old_clean = {k: v for k, v in old_values.items() if k not in excluded}
        new_clean = {k: v for k, v in new_values.items() if k not in excluded}
    username = (
        getattr(ctx.user, "display_name", None)
        or getattr(ctx.user, "username", None)
        or ("system" if ctx.elevated else "anonymous")
    )
    entry = HistoryEntry(
        table_name=obj.__tablename__,
        record_id=str(getattr(obj, "id", "")),
        action=action,
        user_id=getattr(ctx.user, "id", None),
        username=str(username),
        old_values_json=json.dumps(old_clean, default=_json_default),
        new_values_json=json.dumps(new_clean, default=_json_default),
    )
    ctx.db.add(entry)
    await ctx.db.flush()
    return entry


async def get_history(
    db: AsyncSession, model: type[Model], record_id: Any, *, limit: int = 100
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
