import asyncio
import json
import os
import signal
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import timedelta
from importlib import import_module
from typing import Annotated, Any, cast

import typer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from obox.apps.registry import optional_module
from obox.cli._common import registry_for, run_operation
from obox.contrib.jobs.apps import JOBS_APP
from obox.contrib.jobs.models import Task, utcnow
from obox.contrib.jobs.services import enqueue, purge, retry, revoke
from obox.contrib.jobs.worker import Worker
from obox.db.engine import make_engine

jobs = typer.Typer(no_args_is_help=True, help="Run and manage database background jobs.")


@jobs.callback()
def configure(
    ctx: typer.Context,
    modules: Annotated[list[str] | None, typer.Option("--module")] = None,
) -> None:
    ctx.obj = modules or []


def jobs_operation(
    ctx: typer.Context,
    operation: Callable[[async_sessionmaker[AsyncSession]], Awaitable[None]],
    *,
    load_tasks: bool = False,
) -> None:
    async def run() -> None:
        registry = registry_for(ctx)
        if not any(app.name == JOBS_APP for app in registry.apps):
            raise ValueError("Install obox.contrib.jobs in Settings.apps before using jobs")
        if load_tasks:
            for app in registry.apps:
                optional_module(f"{app.package}.tasks")
            for module in ctx.obj:
                import_module(module)
        engine = make_engine(registry.settings.database_url)
        try:
            await operation(async_sessionmaker(engine, expire_on_commit=False))
        finally:
            await engine.dispose()

    run_operation(lambda: asyncio.run(run()))


async def run_until_signal(worker: Worker) -> None:
    loop = asyncio.get_running_loop()
    stopping = asyncio.Event()

    def request_stop(_number: int, _frame: object) -> None:
        loop.call_soon_threadsafe(stopping.set)

    handlers: dict[signal.Signals, Any] = {}
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            handlers[sig] = signal.signal(sig, request_stop)
        running = asyncio.create_task(worker.run())
        requested = asyncio.create_task(stopping.wait())
        try:
            await asyncio.wait((running, requested), return_when=asyncio.FIRST_COMPLETED)
        finally:
            requested.cancel()
            await asyncio.gather(requested, return_exceptions=True)
            worker.stop()
            _, pending = await asyncio.wait((running,), timeout=30)
            if pending:
                running.cancel()
            with suppress(asyncio.CancelledError):
                await running
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


@jobs.command("worker")
def worker_command(
    ctx: typer.Context,
    queues: Annotated[list[str] | None, typer.Option("--queue")] = None,
    concurrency: Annotated[int, typer.Option(min=1)] = 1,
    *,
    once: bool = False,
) -> None:
    async def operation(sessions: async_sessionmaker[AsyncSession]) -> None:
        module = ctx.find_root().obj or os.getenv("OBOX_SETTINGS_MODULE", "settings")
        worker = Worker(
            sessions, queues=queues or ["default"], concurrency=concurrency, settings_module=module
        )
        if once:
            await worker.run_once()
        else:
            await run_until_signal(worker)

    jobs_operation(ctx, operation, load_tasks=True)


@jobs.command("enqueue")
def enqueue_command(ctx: typer.Context, name: str, args: str = "[]", kwargs: str = "{}") -> None:
    async def operation(sessions: async_sessionmaker[AsyncSession]) -> None:
        async with sessions.begin() as db:
            arguments = json.loads(args)
            keywords = json.loads(kwargs)
            if not isinstance(arguments, list) or not isinstance(keywords, dict):
                raise ValueError("--args must be a JSON array and --kwargs must be a JSON object")
            row = await enqueue(
                db, name, args=cast(list[Any], arguments), kwargs=cast(dict[str, Any], keywords)
            )
        typer.echo(row.id)

    jobs_operation(ctx, operation, load_tasks=True)


@jobs.command("status")
def status_command(ctx: typer.Context, task_id: str) -> None:
    async def operation(sessions: async_sessionmaker[AsyncSession]) -> None:
        async with sessions() as db:
            row = await db.get(Task, task_id)
            if row is None:
                raise ValueError("Task not found")
            typer.echo(
                json.dumps(
                    {column.name: getattr(row, column.name) for column in Task.__table__.columns},
                    default=str,
                )
            )

    jobs_operation(ctx, operation)


def change_status(
    ctx: typer.Context,
    task_id: str,
    change: Callable[[AsyncSession, str], Awaitable[bool]],
    *,
    load_tasks: bool = False,
) -> None:
    async def operation(sessions: async_sessionmaker[AsyncSession]) -> None:
        async with sessions.begin() as db:
            changed = await change(db, task_id)
        typer.echo(str(changed))

    jobs_operation(ctx, operation, load_tasks=load_tasks)


@jobs.command("retry")
def retry_command(ctx: typer.Context, task_id: str) -> None:
    change_status(ctx, task_id, retry, load_tasks=True)


@jobs.command("revoke")
def revoke_command(ctx: typer.Context, task_id: str) -> None:
    change_status(ctx, task_id, revoke)


@jobs.command("purge")
def purge_command(ctx: typer.Context, days: Annotated[int, typer.Option(min=0)] = 30) -> None:
    async def operation(sessions: async_sessionmaker[AsyncSession]) -> None:
        async with sessions.begin() as db:
            removed = await purge(db, utcnow() - timedelta(days=days))
        typer.echo(removed)

    jobs_operation(ctx, operation)
