import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy import and_, case, func, insert, literal, select

from obox.contrib.history.models import history_table
from obox.core.errors import not_found
from obox.db.base import Base
from obox.query.operators import value_as
from obox.query.state import invalid
from obox.resource import ModelResource
from obox.resource.context import ResourceContext
from obox.resource.meta import Resource
from obox.resource.service import FinishWrite, Records

type Source = Literal["ui", "api", "public"]

PAGE_SIZE = 50
MAX_VALUE_BYTES = 16 * 1024
VALUE = TypeAdapter(Any, config=ConfigDict(ser_json_bytes="base64", ser_json_inf_nan="strings"))


@dataclass(frozen=True, slots=True)
class HistoryOrigin:
    request_id: str
    source: Source


class HistoryActor(BaseModel):
    type: Literal["user", "anonymous"]
    id: str | None
    label: str | None


class HistoryEntry(BaseModel):
    id: int
    record_id: str = Field(serialization_alias="recordId")
    action: Literal["create", "update", "delete"]
    at: datetime
    actor: HistoryActor
    source: Source
    request_id: str = Field(serialization_alias="requestId")
    changes: dict[str, dict[str, Any]]


class HistoryMeta(BaseModel):
    next_before: int | None = Field(serialization_alias="nextBefore")


class HistoryPage(BaseModel):
    data: list[HistoryEntry]
    meta: HistoryMeta


def snapshot(resource: Resource, item: Base) -> dict[str, str]:
    return {
        name: json.dumps(
            json.loads(VALUE.dump_json(getattr(item, name))),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        for name in resource.history
    }


def stored_value(value: str) -> Any:
    size = len(value.encode())
    return {"truncated": True, "bytes": size} if size > MAX_VALUE_BYTES else json.loads(value)


async def append_history(
    ctx: ResourceContext,
    resource: Resource,
    origin: HistoryOrigin,
    item: Base,
    action: str,
    before: dict[str, str],
    after: dict[str, str],
) -> None:
    changes = {
        name: {
            side: stored_value(values[name])
            for side, values in (("old", before), ("new", after))
            if name in values
        }
        for name in resource.history
        if before.get(name) != after.get(name)
    }
    if changes:
        user = ctx.user
        await ctx.session.execute(
            insert(history_table),
            {
                "resource": resource.key,
                "record_id": str(getattr(item, resource.pk.name)),
                "action": action,
                "at": datetime.now(UTC),
                "actor_id": user.id if user is not None else None,
                "actor_label": user.username if user is not None else None,
                "source": origin.source,
                "request_id": origin.request_id,
                "changes": changes,
            },
        )


async def prepare_history(
    records: Records, action: str, item: Base | None, *, origin: HistoryOrigin
) -> tuple[Base | None, FinishWrite | None]:
    resource, ctx = records.resource, records.ctx
    if not resource.history:
        return item, None
    if item is not None and ctx.session.get_bind().dialect.name == "postgresql":
        item = await records.get(getattr(item, resource.pk.name), lock=True)
    before = snapshot(resource, item) if item is not None else {}

    async def finish(saved: Base) -> None:
        after = {}
        if action != "delete":
            await ctx.session.refresh(saved, attribute_names=resource.history)
            after = snapshot(resource, saved)
        await append_history(ctx, resource, origin, saved, action, before, after)

    return item, finish


async def read_history(
    ctx: ResourceContext, resource: Resource, item_id: str, cursor: str | None
) -> HistoryPage:
    before = None
    if cursor is not None:
        try:
            before = int(cursor)
        except ValueError as error:
            raise invalid("Expected a positive history entry ID", "before") from error
        if not 0 < before <= 2**63 - 1:
            raise invalid("Expected a positive history entry ID", "before")

    value = value_as(item_id, resource.pk.python_type, "id")
    record = select(resource.pk.attribute).where(resource.pk.attribute == value)
    visible = record.where(*await resource.scope(ctx)).exists()
    can_read_deleted = resource.config.scope is ModelResource[Base].scope or bool(
        ctx.user and ctx.user.is_superuser
    )

    table = history_table
    columns = table.c
    record_history = and_(columns.resource == resource.key, columns.record_id == str(value))
    edges = (
        select(columns.id, columns.action)
        .where(record_history, columns.action.in_(("create", "delete")))
        .order_by(columns.id.desc())
        .limit(2)
        .cte("history_edges")
    )
    # A create starts a lifetime and a delete ends it, even if the PK is reused.
    start = (
        select(case((edges.c.action == "create", edges.c.id - 1), else_=edges.c.id))
        .order_by(edges.c.id.desc())
        .limit(1)
    )
    deleted = and_(
        literal(can_read_deleted),
        ~record.exists(),
        select(edges.c.action).order_by(edges.c.id.desc()).limit(1).scalar_subquery() == "delete",
    )
    access = select(
        case(
            (visible, func.coalesce(start.scalar_subquery(), 0)),
            (deleted, func.coalesce(start.offset(1).scalar_subquery(), 0)),
        ).label("after")
    ).cte("history_access")
    conditions = [record_history, columns.id > access.c.after]
    if before is not None:
        conditions.append(columns.id < before)
    # The initial row distinguishes an empty history page from an inaccessible record.
    rows = (
        await ctx.session.execute(
            select(table, access.c.after)
            .select_from(access.outerjoin(table, and_(*conditions)))
            .order_by(columns.id.desc())
            .limit(PAGE_SIZE + 1)
        )
    ).mappings().all()
    if rows[0]["after"] is None:
        raise not_found()
    entries = [
        HistoryEntry(
            id=row["id"],
            record_id=row["record_id"],
            action=row["action"],
            at=(
                row["at"].replace(tzinfo=UTC)
                if row["at"].tzinfo is None
                else row["at"].astimezone(UTC)
            ),
            actor=HistoryActor(
                type="anonymous" if row["actor_id"] is None else "user",
                id=None if row["actor_id"] is None else str(row["actor_id"]),
                label=row["actor_label"],
            ),
            source=row["source"],
            request_id=row["request_id"],
            changes={
                resource.public_name(name): row["changes"][name]
                for name in resource.history
                if name in row["changes"]
            },
        )
        for row in rows[:PAGE_SIZE]
        if row["id"] is not None
    ]
    next_before = entries[-1].id if len(rows) > PAGE_SIZE else None
    return HistoryPage(data=entries, meta=HistoryMeta(next_before=next_before))
