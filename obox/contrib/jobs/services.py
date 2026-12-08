import inspect
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from obox.contrib.jobs.models import Task, TaskAttempt, utcnow
from obox.contrib.jobs.registry import NAME, TaskDefinition, encode_json, get_task

QUEUED = ("PENDING", "RETRY")
TERMINAL = ("SUCCESS", "FAILURE", "REVOKED")
RETRYABLE = ("FAILURE", "REVOKED")


def utc(value: datetime, field: str) -> datetime:
    if value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


async def enqueue(
    db: AsyncSession,
    name: str | TaskDefinition,
    *,
    args: Sequence[Any] = (),
    kwargs: dict[str, Any] | None = None,
    eta: datetime | None = None,
    expires: datetime | None = None,
    priority: int | None = None,
    queue: str | None = None,
    dedup_key: str | None = None,
) -> Task:
    """Add a task to the caller's transaction and return its record."""
    definition = get_task(name) if isinstance(name, str) else name
    queue = definition.queue if queue is None else queue
    priority = definition.priority if priority is None else priority
    priority = 0 if priority is None else priority
    expires = definition.expires if expires is None else expires
    expires = utc(expires, "expires") if expires is not None else None
    eta = utc(eta, "eta") if eta is not None else utcnow()
    if not NAME.fullmatch(queue):
        raise ValueError("Queue names must contain 1 to 155 safe characters")
    if type(priority) is not int or not 0 <= priority <= 255:
        raise ValueError("priority must be an integer from 0 to 255")
    if dedup_key is not None and not 1 <= len(dedup_key) <= 255:
        raise ValueError("dedup_key must contain 1 to 255 characters")
    if not isinstance(args, (tuple, list)):
        raise ValueError("Use an array of args")
    kwargs = {} if kwargs is None else kwargs
    inspect.signature(definition.func).bind(*args, **kwargs)
    args, kwargs = json.loads(encode_json([args, kwargs]))

    dialect = db.get_bind().dialect.name
    if dialect not in ("postgresql", "sqlite"):
        raise ValueError("Background jobs require SQLite or PostgreSQL")
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    statement = (
        insert(Task)
        .values(
            id=str(uuid4()),
            name=definition.name,
            queue=queue,
            args=args,
            kwargs=kwargs,
            eta=eta,
            expires=expires,
            priority=priority,
            dedup_key=dedup_key,
            max_retries=definition.max_retries,
        )
        .on_conflict_do_nothing(index_elements=[Task.dedup_key])
        .returning(Task)
    )
    while True:
        if row := await db.scalar(statement):
            return row
        row = await db.scalar(
            sa.select(Task)
            .where(Task.dedup_key == dedup_key)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if row is None:
            continue  # A concurrent purge removed the conflicting record.
        payload = json.dumps([args, kwargs], sort_keys=True)
        if (row.name, row.queue, row.expires, row.priority) != (
            definition.name,
            queue,
            expires,
            priority,
        ) or json.dumps([row.args, row.kwargs], sort_keys=True) != payload:
            raise ValueError("dedup_key already belongs to a different task or arguments")
        return row


async def retry(db: AsyncSession, task_id: str) -> bool:
    """Requeue a failed or revoked task with a fresh retry budget and the same ID."""
    name = await db.scalar(
        sa.select(Task.name).where(Task.id == task_id, Task.status.in_(RETRYABLE))
    )
    if name is None:
        return False
    now = utcnow()
    budget = get_task(name).max_retries
    return (
        await db.scalar(
            sa.update(Task)
            .where(Task.id == task_id, Task.status.in_(RETRYABLE))
            .values(
                status="RETRY",
                retries=Task.retries + 1,
                max_retries=Task.retries + 1 + budget,
                eta=now,
                expires=sa.case((Task.expires <= now, None), else_=Task.expires),
                date_done=None,
                traceback=None,
                result=None,
                worker=None,
            )
            .returning(Task.id)
        )
        is not None
    )


async def close_attempts(
    db: AsyncSession,
    ids: Sequence[str],
    status: str,
    now: datetime,
    traceback: str | None = None,
) -> None:
    if ids:
        await db.execute(
            sa.update(TaskAttempt)
            .where(TaskAttempt.task_id.in_(ids), TaskAttempt.status == "STARTED")
            .values(status=status, date_done=now, traceback=traceback)
        )


async def revoke(db: AsyncSession, task_id: str) -> bool:
    """Revoke queued work or invalidate the lease of a running task."""
    now = utcnow()
    updated = await db.scalar(
        sa.update(Task)
        .where(Task.id == task_id, Task.status.in_((*QUEUED, "STARTED")))
        .values(status="REVOKED", date_done=now, lock_token=None, locked_until=None)
        .returning(Task.id)
    )
    if updated is not None:
        await close_attempts(db, [updated], "REVOKED", now)
    return updated is not None


async def purge(db: AsyncSession, cutoff: datetime) -> int:
    deleted = await db.scalars(
        sa.delete(Task).where(Task.status.in_(TERMINAL), Task.date_done < cutoff).returning(Task.id)
    )
    return len(deleted.all())
