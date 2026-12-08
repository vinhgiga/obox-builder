"""Competing consumers with renewable, fenced leases."""

import asyncio
import json
import logging
import math
import os
import random
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from obox.contrib.jobs.models import Task, TaskAttempt, utcnow
from obox.contrib.jobs.models import Worker as WorkerRecord
from obox.contrib.jobs.registry import JSON_LIMIT, NAME, TaskDefinition, get_task, task_names
from obox.contrib.jobs.services import QUEUED, close_attempts

logger = logging.getLogger(__name__)
PRESENCE_INTERVAL = 10


class LeaseLost(RuntimeError):
    pass


def fence(task: Task) -> sa.ColumnElement[bool]:
    return sa.and_(
        Task.id == task.id,
        Task.status == "STARTED",
        Task.lock_token == task.lock_token,
        Task.locked_until > utcnow(),
    )


async def claim(
    sessions: async_sessionmaker[AsyncSession],
    queues: Sequence[str],
    hostname: str,
    lease_seconds: float,
) -> Task | None:
    async with sessions(expire_on_commit=False) as db, db.begin():
        now = utcnow()
        queued = Task.status.in_(QUEUED)
        abandoned = sa.and_(Task.status == "STARTED", Task.locked_until <= now)
        expired = Task.expires <= now
        unexpired = sa.or_(Task.expires.is_(None), Task.expires > now)

        # Reap bounded batches even if some task names are unknown to this worker.
        for condition, status, reason in (
            (sa.and_(sa.or_(queued, abandoned), expired), "REVOKED", "Expired"),
            (
                sa.and_(abandoned, unexpired, Task.retries >= Task.max_retries),
                "FAILURE",
                "LeaseExpired",
            ),
        ):
            candidates = (
                sa.select(Task.id)
                .where(Task.queue.in_(queues), condition)
                .order_by(Task.id)
                .limit(100)
                .with_for_update(skip_locked=True)
            )
            ids = await db.scalars(
                sa.update(Task)
                .where(Task.id.in_(candidates))
                .values(
                    status=status,
                    date_done=now,
                    traceback=reason,
                    lock_token=None,
                    locked_until=None,
                )
                .returning(Task.id)
                .execution_options(synchronize_session=False)
            )
            await close_attempts(db, ids.all(), "ABANDONED", now, reason)

        candidate = (
            sa.select(Task.id)
            .where(
                Task.queue.in_(queues),
                Task.name.in_(task_names()),
                unexpired,
                sa.or_(
                    sa.and_(queued, Task.eta <= now),
                    sa.and_(abandoned, Task.retries < Task.max_retries),
                ),
            )
            .order_by(Task.priority.desc(), Task.eta, Task.date_created, Task.id)
            .limit(1)
            .with_for_update(skip_locked=True)
            .scalar_subquery()
        )
        # SQLite compiles out FOR UPDATE and acquires its write lock for the atomic update.
        row = await db.scalar(
            sa.update(Task)
            .where(Task.id == candidate)
            .values(
                status="STARTED",
                retries=sa.case((Task.status == "STARTED", Task.retries + 1), else_=Task.retries),
                worker=hostname,
                lock_token=uuid4(),
                locked_until=utcnow() + timedelta(seconds=lease_seconds),
            )
            .returning(Task)
            .execution_options(synchronize_session=False)
        )
        if row is not None:
            await close_attempts(db, [row.id], "ABANDONED", utcnow(), "LeaseExpired")
            db.add(TaskAttempt(task_id=row.id, retries=row.retries, worker=hostname))
        return row


async def renew(
    sessions: async_sessionmaker[AsyncSession], row: Task, lease_seconds: float
) -> None:
    while True:
        await asyncio.sleep(lease_seconds / 3)
        async with sessions.begin() as db:
            owned = await db.scalar(
                sa.update(Task)
                .where(fence(row))
                .values(locked_until=utcnow() + timedelta(seconds=lease_seconds))
                .returning(Task.id)
                .execution_options(synchronize_session=False)
            )
            if owned is None:
                raise LeaseLost(row.id)


def read_result(path: Path) -> dict[str, Any]:
    with path.open("rb") as stream:
        limit = JSON_LIMIT + 262_144  # Room for the outcome envelope or a traceback.
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Child result exceeds the task data limit")
    response = json.loads(data)
    if response["status"] not in ("SUCCESS", "FAILURE"):
        raise ValueError("Invalid child result")
    return response


async def file_io[T](function: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    # Finish accessing the file before a cancellation can remove the directory.
    io = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(io)
    finally:
        await io


async def run_child(
    row: Task, definition: TaskDefinition, settings_module: str | None
) -> dict[str, Any]:
    mkdir = asyncio.create_task(asyncio.to_thread(tempfile.mkdtemp, prefix="obox-job-"))
    try:
        directory = Path(await asyncio.shield(mkdir))
        input_path, output_path = directory / "input.json", directory / "result.json"
        data = json.dumps(
            {
                "module": definition.func.__module__,
                "id": row.id,
                "name": row.name,
                "args": row.args,
                "kwargs": row.kwargs,
                "retries": row.retries,
                "worker": row.worker,
                "expires": row.expires.isoformat() if row.expires is not None else None,
                "priority": row.priority,
            },
            ensure_ascii=False,
            allow_nan=False,
        )
        await file_io(input_path.write_text, data, encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
        if settings_module is not None:
            env["OBOX_SETTINGS_MODULE"] = settings_module
        spawn = asyncio.create_task(
            asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "obox.contrib.jobs.runner",
                str(input_path),
                str(output_path),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                env=env,
                start_new_session=sys.platform != "win32",
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        )
        try:
            process = await asyncio.shield(spawn)
            if await process.wait():
                return {"status": "FAILURE", "traceback": "WorkerLost", "retryable": True}
            return await file_io(read_result, output_path)
        finally:
            process = await spawn
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
            if process.stdin is not None:
                process.stdin.close()
    finally:
        await file_io(shutil.rmtree, await mkdir)


async def finish(
    sessions: async_sessionmaker[AsyncSession], row: Task, outcome: dict[str, Any]
) -> None:
    now = utcnow()
    status = outcome["status"]
    retrying = status == "FAILURE" and outcome["retryable"] and row.retries < row.max_retries
    delay = random.uniform(0, min(300, 2 ** min(row.retries, 30))) if retrying else 0  # noqa: S311
    async with sessions.begin() as db:
        owned = await db.scalar(
            sa.update(Task)
            .where(fence(row))
            .values(
                status="RETRY" if retrying else status,
                result=outcome.get("result"),
                traceback=outcome.get("traceback"),
                retries=row.retries + int(retrying),
                eta=now + timedelta(seconds=delay) if retrying else row.eta,
                date_done=None if retrying else now,
                lock_token=None,
                locked_until=None,
            )
            .returning(Task.id)
            .execution_options(synchronize_session=False)
        )
        if owned is None:
            raise LeaseLost(row.id)
        await close_attempts(db, [row.id], status, now, outcome.get("traceback"))


class Worker:
    """Execute up to concurrency tasks at a time in a standalone worker."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        queues: Sequence[str] = ("default",),
        concurrency: int = 1,
        lease_seconds: float = 60,
        poll_interval: float = 1,
        settings_module: str | None = None,
    ) -> None:
        if not queues or any(not NAME.fullmatch(queue) for queue in queues):
            raise ValueError("Select at least one valid queue")
        if type(concurrency) is not int or concurrency < 1:
            raise ValueError("Worker concurrency must be a positive integer")
        if any(not math.isfinite(value) or value <= 0 for value in (lease_seconds, poll_interval)):
            raise ValueError("Worker intervals must be finite and positive")
        self.sessions = sessions
        self.queues = tuple(queues)
        self.concurrency = concurrency
        self.lease_seconds = lease_seconds
        self.poll_interval = poll_interval
        self.settings_module = settings_module
        self.hostname = f"{socket.gethostname()[:100]}:{os.getpid()}:{uuid4().hex[:8]}"
        self._stopping = asyncio.Event()

    def stop(self) -> None:
        self._stopping.set()

    async def run_once(self) -> bool:
        async with self._presence():
            return await self._run_once()

    async def run(self) -> None:
        async with self._presence(), asyncio.TaskGroup() as group:
            for _ in range(self.concurrency):
                group.create_task(self._consume())

    async def _consume(self) -> None:
        while not self._stopping.is_set():
            try:
                if await self._run_once():
                    continue
            except SQLAlchemyError as exc:
                logger.warning("Worker database operation failed (%s)", type(exc).__name__)
            with suppress(TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), self.poll_interval)

    async def _run_once(self) -> bool:
        row = await claim(self.sessions, self.queues, self.hostname, self.lease_seconds)
        if row is None:
            return False
        async with self.sessions() as db:
            if await db.scalar(sa.select(Task.id).where(fence(row))) is None:
                return True
        definition = get_task(row.name)
        heartbeat = asyncio.create_task(renew(self.sessions, row, self.lease_seconds))
        child = asyncio.create_task(run_child(row, definition, self.settings_module))
        try:
            try:
                async with asyncio.timeout(definition.time_limit):
                    done, _ = await asyncio.wait(
                        (heartbeat, child), return_when=asyncio.FIRST_COMPLETED
                    )
                    if heartbeat in done:
                        await heartbeat
                    outcome = await child
            except (OSError, ValueError, TimeoutError) as exc:
                outcome = {"status": "FAILURE", "traceback": type(exc).__name__, "retryable": True}
            finally:
                heartbeat.cancel()
                child.cancel()
                await asyncio.gather(heartbeat, child, return_exceptions=True)
            await finish(self.sessions, row, outcome)
        except LeaseLost:
            logger.info("Task %s lost its lease", row.id)
        return True

    @asynccontextmanager
    async def _presence(self) -> AsyncGenerator[None]:
        now = utcnow()
        async with self.sessions.begin() as db:
            record = await db.get(WorkerRecord, self.hostname)
            if record is None:
                record = WorkerRecord(
                    hostname=self.hostname,
                    pid=os.getpid(),
                    queues=list(self.queues),
                    concurrency=self.concurrency,
                )
                db.add(record)
            record.started_at = record.heartbeat_at = now
            record.stopped_at = None
        heartbeat = asyncio.create_task(self._heartbeat())
        try:
            yield
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            await self._update_presence(stopped=True)

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(PRESENCE_INTERVAL)
            await self._update_presence()

    async def _update_presence(self, *, stopped: bool = False) -> None:
        field = WorkerRecord.stopped_at if stopped else WorkerRecord.heartbeat_at
        try:
            async with self.sessions.begin() as db:
                await db.execute(
                    sa.update(WorkerRecord)
                    .where(WorkerRecord.hostname == self.hostname)
                    .values({field: utcnow()})
                )
        except SQLAlchemyError as exc:
            logger.warning("Worker presence update failed (%s)", type(exc).__name__)
