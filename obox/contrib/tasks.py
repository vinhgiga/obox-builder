from __future__ import annotations

import asyncio
import inspect
import json
import logging
import socket
import traceback
import uuid
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import Boolean, DateTime, Integer, String, Text, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped
from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, JSONResponse, Response

from obox.core.pipeline import LOGIN, Endpoint, StaticRoutable, UnitOfWork, wants_json
from obox.core.registry import context
from obox.data.model import Model, col
from obox.infra.runtime import current, utcnow
from obox.views.screens import run_bulk_action_task, run_import_rows_task

if TYPE_CHECKING:
    from obox.core.context import Context
    from obox.core.registry import Registry

logger = logging.getLogger("obox.tasks")


class TaskState(StrEnum):
    """Celery-compatible task lifecycle states (§28)."""

    PENDING = "PENDING"
    RECEIVED = "RECEIVED"
    STARTED = "STARTED"
    RETRY = "RETRY"
    SUCCESS = "SUCCESS"
    FAILURE = "FAILURE"
    REVOKED = "REVOKED"


class TaskRecord(Model):
    """Transactional background job queue stored in `default` database (§28)."""

    model_config = {"table": "obox_task", "database": "default"}

    task_id: Mapped[str] = col(String(64), unique=True)
    name: Mapped[str] = col(String(200), index=True)
    queue: Mapped[str] = col(String(64), default="default", index=True)
    state: Mapped[str] = col(String(16), default=TaskState.PENDING.value, index=True)
    priority: Mapped[int] = col(Integer, default=0, index=True)
    args_json: Mapped[str] = col(Text, default="[]")
    kwargs_json: Mapped[str] = col(Text, default="{}")
    run_at: Mapped[datetime] = col(DateTime(timezone=True), default=utcnow, index=True)
    attempts: Mapped[int] = col(Integer, default=0)
    max_retries: Mapped[int] = col(Integer, default=3)
    timeout: Mapped[int | None] = col(Integer, nullable=True, default=300)
    progress: Mapped[int] = col(Integer, default=0)
    progress_message: Mapped[str] = col(String(255), default="")
    result_json: Mapped[str | None] = col(Text, nullable=True)
    error: Mapped[str | None] = col(Text, nullable=True)
    worker_id: Mapped[str | None] = col(String(128), nullable=True, index=True)
    locked_at: Mapped[datetime | None] = col(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = col(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = col(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = col(DateTime(timezone=True), default=utcnow, index=True)


class WorkerRecord(Model):
    """Active worker heartbeat registry (§28)."""

    model_config = {"table": "obox_worker", "database": "default"}

    worker_id: Mapped[str] = col(String(128), unique=True)
    hostname: Mapped[str] = col(String(255))
    queues: Mapped[str] = col(String(255), default="default")
    concurrency: Mapped[int] = col(Integer, default=4)
    status: Mapped[str] = col(String(32), default="online")
    last_heartbeat: Mapped[datetime] = col(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime] = col(DateTime(timezone=True), default=utcnow)


class PeriodicTaskRecord(Model):
    """Periodic cron task schedule state (§28)."""

    model_config = {"table": "obox_periodic_task", "database": "default"}

    name: Mapped[str] = col(String(200), unique=True)
    task_name: Mapped[str] = col(String(200))
    cron: Mapped[str] = col(String(100))
    queue: Mapped[str] = col(String(64), default="default")
    kwargs_json: Mapped[str] = col(Text, default="{}")
    enabled: Mapped[bool] = col(Boolean, default=True)
    last_run_at: Mapped[datetime | None] = col(DateTime(timezone=True), nullable=True)
    next_run_at: Mapped[datetime | None] = col(DateTime(timezone=True), nullable=True, index=True)


class CronExpression:
    """Standard 5-field cron expression evaluator (minute hour day month weekday)."""

    def __init__(self, expr: str) -> None:
        parts = expr.strip().split()
        if len(parts) != 5:
            raise ValueError(f"Cron expression must have 5 fields: {expr!r}")
        self.expr = expr.strip()
        self.minutes = self._parse_field(parts[0], 0, 59)
        self.hours = self._parse_field(parts[1], 0, 23)
        self.days = self._parse_field(parts[2], 1, 31)
        self.months = self._parse_field(parts[3], 1, 12)
        self.weekdays = self._parse_field(parts[4], 0, 7, wrap_sunday=True)

    @staticmethod
    def _parse_field(
        field_str: str,
        low: int,
        high: int,
        *,
        wrap_sunday: bool = False,
    ) -> set[int]:
        values: set[int] = set()
        for segment in field_str.split(","):
            step = 1
            base = segment
            if "/" in segment:
                base, step_str = segment.split("/", 1)
                step = int(step_str)
                if step < 1:
                    raise ValueError(f"Invalid cron step in {field_str!r}")
            if base == "*":
                start, end = low, high
            elif "-" in base:
                a, b = base.split("-", 1)
                start, end = int(a), int(b)
            else:
                start = end = int(base)
            if start < low or end > high or start > end:
                raise ValueError(f"Cron value out of range in {field_str!r}")
            for val in range(start, end + 1, step):
                values.add(0 if wrap_sunday and val == 7 else val)
        return values

    def matches(self, dt: datetime) -> bool:
        # Python weekday: Mon=0..Sun=6; cron weekday: Sun=0, Mon=1..Sat=6
        cron_dow = (dt.weekday() + 1) % 7
        return (
            dt.minute in self.minutes
            and dt.hour in self.hours
            and dt.day in self.days
            and dt.month in self.months
            and cron_dow in self.weekdays
        )

    def next_run(self, after: datetime) -> datetime:
        cursor = after.astimezone(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1)
        limit = cursor + timedelta(days=366)
        while cursor <= limit:
            if cursor.month not in self.months:
                next_month = 1 if cursor.month == 12 else cursor.month + 1
                next_year = cursor.year + (1 if cursor.month == 12 else 0)
                cursor = cursor.replace(year=next_year, month=next_month, day=1, hour=0, minute=0)
                continue
            if not self.matches(cursor):
                cursor += timedelta(minutes=1)
                continue
            return cursor
        raise ValueError(f"No matching run time found within a year for cron {self.expr!r}")


class TaskContext:
    """Execution handle available inside running tasks for progress updates."""

    def __init__(self, record: TaskRecord, reg: Registry) -> None:
        self.record = record
        self.reg = reg

    async def set_progress(self, percent: int, message: str = "") -> None:
        clamped = max(0, min(100, int(percent)))
        self.record.progress = clamped
        self.record.progress_message = message[:255]
        async with UnitOfWork.session(self.reg.database, "default") as db:
            await db.execute(
                update(TaskRecord)
                .where(TaskRecord.task_id == self.record.task_id)
                .values(progress=clamped, progress_message=message[:255])
            )


current_task: ContextVar[TaskContext | None] = ContextVar("obox_current_task", default=None)

_TASK_REGISTRY: dict[str, Task] = {}


class Task:
    """Registered background task wrapper supporting async and sync callables (§28)."""

    def __init__(
        self,
        fn: Callable[..., Any],
        *,
        name: str | None = None,
        queue: str = "default",
        max_retries: int = 3,
        retry_backoff: float = 2.0,
        timeout: int | None = 300,
        priority: int = 0,
        concurrency: int | None = None,
        cron: str | None = None,
    ) -> None:
        self.fn = fn
        self.name = name or f"{fn.__module__}.{fn.__qualname__}"
        self.queue = queue
        self.max_retries = max_retries
        self.retry_backoff = retry_backoff
        self.timeout = timeout
        self.priority = priority
        self.concurrency = concurrency
        self.cron = cron
        self.is_async = inspect.iscoroutinefunction(fn)
        if cron is not None:
            CronExpression(cron)
        _TASK_REGISTRY[self.name] = self

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if self.is_async:
            return await self.fn(*args, **kwargs)
        return await asyncio.to_thread(self.fn, *args, **kwargs)

    async def enqueue(
        self,
        *args: Any,
        delay: int | float | timedelta | None = None,
        eta: datetime | None = None,
        priority: int | None = None,
        queue: str | None = None,
        db: AsyncSession | None = None,
        **kwargs: Any,
    ) -> TaskRecord:
        """Enqueue task in `default` DB (transactional outbox: visible only after commit)."""
        if eta is not None:
            run_at = eta.astimezone(UTC) if eta.tzinfo else eta.replace(tzinfo=UTC)
        elif delay is not None:
            delta = delay if isinstance(delay, timedelta) else timedelta(seconds=float(delay))
            run_at = datetime.now(UTC) + delta
        else:
            run_at = datetime.now(UTC)

        record = TaskRecord(
            task_id=uuid.uuid4().hex,
            name=self.name,
            queue=queue or self.queue,
            state=TaskState.PENDING.value,
            priority=self.priority if priority is None else priority,
            args_json=json.dumps(list(args), default=str),
            kwargs_json=json.dumps(kwargs, default=str),
            run_at=run_at,
            max_retries=self.max_retries,
            timeout=self.timeout,
        )
        target_db = db if db is not None else getattr(current.get(None), "db", None)
        if target_db is None:
            raise RuntimeError(
                "Task.enqueue() requires an active Obox Context or an explicit db= session"
            )
        target_db.add(record)
        await target_db.flush()
        return record


def task(fn: Callable[..., Any] | None = None, **kw: Any) -> Any:
    """Declare an async or sync background task (§28)."""

    def wrap(target: Callable[..., Any]) -> Task:
        return Task(target, **kw)

    return wrap(fn) if fn is not None else wrap


def get_task(name: str) -> Task | None:
    return _TASK_REGISTRY.get(name)


def list_registered_tasks() -> dict[str, Task]:
    return dict(_TASK_REGISTRY)


async def reclaim_stale_tasks(db: AsyncSession, *, stale_timeout: int = 900) -> int:
    """Re-queue tasks stuck on dead workers past `stale_timeout` seconds (§28)."""
    cutoff = datetime.now(UTC) - timedelta(seconds=stale_timeout)
    res = await db.execute(
        update(TaskRecord)
        .where(
            TaskRecord.state.in_([TaskState.RECEIVED.value, TaskState.STARTED.value]),
            TaskRecord.locked_at < cutoff,
        )
        .values(
            state=TaskState.RETRY.value,
            worker_id=None,
            locked_at=None,
            run_at=datetime.now(UTC),
        )
    )
    return int(getattr(res, "rowcount", 0) or 0)


async def retry_task(db: AsyncSession, task_id: str) -> TaskRecord | None:
    rec = await db.scalar(select(TaskRecord).where(TaskRecord.task_id == task_id))
    if rec is None:
        return None
    rec.state = TaskState.PENDING.value
    rec.run_at = datetime.now(UTC)
    rec.error = None
    rec.worker_id = None
    rec.locked_at = None
    rec.finished_at = None
    await db.flush()
    return rec


async def revoke_task(db: AsyncSession, task_id: str) -> TaskRecord | None:
    rec = await db.scalar(select(TaskRecord).where(TaskRecord.task_id == task_id))
    if rec is None:
        return None
    if rec.state in (TaskState.PENDING.value, TaskState.RETRY.value, TaskState.RECEIVED.value):
        rec.state = TaskState.REVOKED.value
        rec.finished_at = datetime.now(UTC)
        await db.flush()
    return rec


async def purge_old_tasks(db: AsyncSession, retention_days: int = 30) -> int:
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    res = await db.execute(
        delete(TaskRecord).where(
            TaskRecord.state.in_(
                [TaskState.SUCCESS.value, TaskState.FAILURE.value, TaskState.REVOKED.value]
            ),
            TaskRecord.finished_at < cutoff,
        )
    )
    return int(getattr(res, "rowcount", 0) or 0)


class TaskWorker:
    """Async database-backed worker supporting PostgreSQL SKIP LOCKED and SQLite (§28)."""

    def __init__(
        self,
        reg: Registry,
        *,
        queues: Sequence[str] = ("default",),
        concurrency: int = 4,
        poll_interval: float = 0.5,
        stale_timeout: int = 900,
    ) -> None:
        self.reg = reg
        self.queues = list(queues)
        self.concurrency = max(1, concurrency)
        self.poll_interval = poll_interval
        self.stale_timeout = stale_timeout
        self.worker_id = f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"
        self._stop = asyncio.Event()
        self._task_semaphores: dict[str, asyncio.Semaphore] = {}

    def stop(self) -> None:
        self._stop.set()

    def _task_sem(self, task_obj: Task) -> asyncio.Semaphore | None:
        if task_obj.concurrency is None:
            return None
        return self._task_semaphores.setdefault(
            task_obj.name, asyncio.Semaphore(task_obj.concurrency)
        )

    async def register_heartbeat(self, status: str = "online") -> None:
        now = datetime.now(UTC)
        async with UnitOfWork.session(self.reg.database, "default") as db:
            rec = await db.scalar(
                select(WorkerRecord).where(WorkerRecord.worker_id == self.worker_id)
            )
            if rec is None:
                db.add(
                    WorkerRecord(
                        worker_id=self.worker_id,
                        hostname=socket.gethostname(),
                        queues=",".join(self.queues),
                        concurrency=self.concurrency,
                        status=status,
                        last_heartbeat=now,
                        started_at=now,
                    )
                )
            else:
                rec.status = status
                rec.last_heartbeat = now

    async def claim_next(self) -> TaskRecord | None:
        now = datetime.now(UTC)
        engine = self.reg.database.engines["default"]
        is_pg = engine.dialect.name == "postgresql"
        async with self.reg.database.session("default") as db:
            stmt = (
                select(TaskRecord)
                .where(
                    TaskRecord.queue.in_(self.queues),
                    TaskRecord.state.in_([TaskState.PENDING.value, TaskState.RETRY.value]),
                    TaskRecord.run_at <= now,
                )
                .order_by(TaskRecord.priority.desc(), TaskRecord.run_at.asc(), TaskRecord.id.asc())
                .limit(1)
            )
            if is_pg:
                stmt = stmt.with_for_update(skip_locked=True)
            rec = await db.scalar(stmt)
            if rec is None:
                return None
            if not is_pg:
                res = await db.execute(
                    update(TaskRecord)
                    .where(
                        TaskRecord.id == rec.id,
                        TaskRecord.state.in_([TaskState.PENDING.value, TaskState.RETRY.value]),
                    )
                    .values(state=TaskState.RECEIVED.value, worker_id=self.worker_id, locked_at=now)
                )
                if not getattr(res, "rowcount", 0):
                    await db.rollback()
                    return None
            rec.state = TaskState.RECEIVED.value
            rec.worker_id = self.worker_id
            rec.locked_at = now
            await UnitOfWork.commit_session(db)
            return rec

    async def _update_record(self, rec: TaskRecord, **fields: Any) -> TaskRecord:
        async with UnitOfWork.session(self.reg.database, "default") as db:
            row = await db.get(TaskRecord, rec.id)
            if row is None:
                return rec
            for k, v in fields.items():
                setattr(row, k, v)
            return row

    async def execute_record(self, rec: TaskRecord) -> TaskRecord:
        task_obj = get_task(rec.name)
        now = datetime.now(UTC)
        if task_obj is None:
            return await self._update_record(
                rec,
                state=TaskState.FAILURE.value,
                error=f"Unknown task {rec.name!r}",
                finished_at=now,
            )

        async with UnitOfWork.session(self.reg.database, "default") as db:
            row = await db.get(TaskRecord, rec.id)
            if row is None or row.state == TaskState.REVOKED.value:
                return row or rec
            row.state = TaskState.STARTED.value
            row.attempts += 1
            row.started_at = row.locked_at = now
            rec = row

        args = cast("list[Any]", json.loads(rec.args_json))
        kwargs = cast("dict[str, Any]", json.loads(rec.kwargs_json))
        ttok = current_task.set(TaskContext(rec, self.reg))
        sem = self._task_sem(task_obj)
        try:
            async with context(reg=self.reg, elevated=True):

                async def _invoke() -> Any:
                    if sem is not None:
                        async with sem:
                            return await task_obj(*args, **kwargs)
                    return await task_obj(*args, **kwargs)

                result = (
                    await asyncio.wait_for(_invoke(), timeout=rec.timeout)
                    if rec.timeout
                    else await _invoke()
                )
            return await self._update_record(
                rec,
                state=TaskState.SUCCESS.value,
                progress=100,
                result_json=json.dumps(result, default=str),
                error=None,
                finished_at=datetime.now(UTC),
            )
        except Exception as exc:
            err_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            logger.exception("Task %s (%s) failed", rec.name, rec.task_id)
            if rec.attempts <= rec.max_retries:
                backoff = task_obj.retry_backoff**rec.attempts
                return await self._update_record(
                    rec,
                    state=TaskState.RETRY.value,
                    run_at=datetime.now(UTC) + timedelta(seconds=backoff),
                    worker_id=None,
                    locked_at=None,
                    error=err_text,
                )
            return await self._update_record(
                rec,
                state=TaskState.FAILURE.value,
                error=err_text,
                finished_at=datetime.now(UTC),
            )
        finally:
            current_task.reset(ttok)

    async def run_once(self) -> TaskRecord | None:
        rec = await self.claim_next()
        return await self.execute_record(rec) if rec is not None else None

    async def run(self) -> None:
        await self.register_heartbeat("online")
        sem = asyncio.Semaphore(self.concurrency)
        running: set[asyncio.Task[Any]] = set()
        last_sweep = datetime.now(UTC)
        try:
            while not self._stop.is_set():
                now = datetime.now(UTC)
                if (now - last_sweep).total_seconds() >= 15:
                    await self.register_heartbeat("online")
                    async with UnitOfWork.session(self.reg.database, "default") as db:
                        await reclaim_stale_tasks(db, stale_timeout=self.stale_timeout)
                    last_sweep = now

                await sem.acquire()
                rec = await self.claim_next()
                if rec is None:
                    sem.release()
                    await asyncio.sleep(self.poll_interval)
                    continue

                async def _run_job(job: TaskRecord) -> None:
                    try:
                        await self.execute_record(job)
                    finally:
                        sem.release()

                t = asyncio.create_task(_run_job(rec))
                running.add(t)
                t.add_done_callback(running.discard)
        finally:
            if running:
                await asyncio.gather(*running, return_exceptions=True)
            await self.register_heartbeat("stopped")


class TaskScheduler:
    """Periodic cron task scheduler (§1.14, §28)."""

    def __init__(self, reg: Registry, *, poll_interval: float = 10.0) -> None:
        self.reg = reg
        self.poll_interval = poll_interval
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

    async def sync_periodic_tasks(self) -> None:
        now = datetime.now(UTC)
        async with UnitOfWork.session(self.reg.database, "default") as db:
            for name, task_obj in _TASK_REGISTRY.items():
                if not task_obj.cron:
                    continue
                rec = await db.scalar(
                    select(PeriodicTaskRecord).where(PeriodicTaskRecord.name == name)
                )
                cron_expr = CronExpression(task_obj.cron)
                if rec is None:
                    db.add(
                        PeriodicTaskRecord(
                            name=name,
                            task_name=task_obj.name,
                            cron=task_obj.cron,
                            queue=task_obj.queue,
                            enabled=True,
                            next_run_at=cron_expr.next_run(now),
                        )
                    )
                else:
                    rec.cron = task_obj.cron
                    rec.queue = task_obj.queue
                    if rec.next_run_at is None:
                        rec.next_run_at = cron_expr.next_run(now)

    async def tick(self, *, now: datetime | None = None) -> list[TaskRecord]:
        current_time = (now or datetime.now(UTC)).astimezone(UTC)
        enqueued: list[TaskRecord] = []
        async with UnitOfWork.session(self.reg.database, "default") as db:
            due = list(
                await db.scalars(
                    select(PeriodicTaskRecord).where(
                        PeriodicTaskRecord.enabled.is_(True),
                        PeriodicTaskRecord.next_run_at <= current_time,
                    )
                )
            )
            for sched in due:
                task_obj = get_task(sched.task_name)
                if task_obj is None:
                    continue
                kwargs = cast("dict[str, Any]", json.loads(sched.kwargs_json))
                rec = await task_obj.enqueue(queue=sched.queue, db=db, **kwargs)
                enqueued.append(rec)
                sched.last_run_at = current_time
                sched.next_run_at = CronExpression(sched.cron).next_run(current_time)
        return enqueued

    async def run(self) -> None:
        await self.sync_periodic_tasks()
        while not self._stop.is_set():
            await self.tick()
            await asyncio.sleep(self.poll_interval)


async def _tasks_ui_endpoint(ctx: Context, action: str = "list") -> Response:
    if not (ctx.user.is_superuser or ctx.has_perm("obox.task.view")):
        raise HTTPException(403)
    if action in ("retry", "revoke"):
        rec = await (retry_task if action == "retry" else revoke_task)(
            ctx.db, ctx.request.path_params["task_id"]
        )
        if rec is None:
            raise HTTPException(404)
        return (
            JSONResponse({"task_id": rec.task_id, "state": rec.state})
            if wants_json(ctx.request)
            else ctx.redirect("/tasks")
        )
    ctx.build_navigation()
    tasks_list = list(
        await ctx.db.scalars(select(TaskRecord).order_by(TaskRecord.created_at.desc()).limit(100))
    )
    workers_list = list(
        await ctx.db.scalars(select(WorkerRecord).order_by(WorkerRecord.last_heartbeat.desc()))
    )
    if wants_json(ctx.request):
        t_cols = ("task_id", "name", "queue", "state", "progress", "attempts", "error")
        w_cols = ("worker_id", "hostname", "queues", "status")
        return JSONResponse(
            {
                "tasks": [{k: getattr(t, k) for k in t_cols} for t in tasks_list],
                "workers": [{k: getattr(w, k) for k in w_cols} for w in workers_list],
            }
        )
    return HTMLResponse(ctx.render("tasks.html", tasks=tasks_list, workers=workers_list))


async def enqueue(task_name: str, *args: Any, **kwargs: Any) -> TaskRecord:
    task_obj = get_task(task_name)
    if task_obj is None:
        raise KeyError(f"Unknown task {task_name!r}")
    return await task_obj.enqueue(*args, **kwargs)


task(name="obox.bulk_action")(run_bulk_action_task)
task(name="obox.import_rows")(run_import_rows_task)

ROUTABLES = [
    StaticRoutable(
        (
            Endpoint(
                "/tasks", "obox.tasks", ("GET",), lambda ctx: _tasks_ui_endpoint(ctx, "list"), LOGIN
            ),
            Endpoint(
                "/tasks/{task_id}/retry",
                "obox.tasks.retry",
                ("POST",),
                lambda ctx: _tasks_ui_endpoint(ctx, "retry"),
                LOGIN,
            ),
            Endpoint(
                "/tasks/{task_id}/revoke",
                "obox.tasks.revoke",
                ("POST",),
                lambda ctx: _tasks_ui_endpoint(ctx, "revoke"),
                LOGIN,
            ),
        )
    )
]
