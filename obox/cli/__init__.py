import asyncio
import json
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy.ext.asyncio import async_sessionmaker

from obox.contrib.auth import create_user
from obox.contrib.auth.apps import get_auth_config
from obox.contrib.comments.service import collect_notifications
from obox.contrib.files.service import collect_files
from obox.db.engine import make_engine
from obox.migrations import Migrations

from ._common import registry_for, run_operation
from .jobs import jobs
from .scaffold import create_app, create_project

cli = typer.Typer(no_args_is_help=True, pretty_exceptions_show_locals=False)
cli.add_typer(jobs, name="jobs")


@cli.callback()
def configure(
    ctx: typer.Context, module: Annotated[str | None, typer.Option("--settings")] = None
) -> None:
    ctx.obj = module


def migrate_operation(
    ctx: typer.Context, operation: Callable[[Migrations], Awaitable[None]]
) -> None:
    async def run() -> None:
        registry = registry_for(ctx)
        engine = make_engine(registry.settings.database_url)
        try:
            await operation(Migrations(registry, engine))
        finally:
            await engine.dispose()

    run_operation(lambda: asyncio.run(run()))


@cli.command()
def createproject(path: Path) -> None:
    """Scaffold a project in a new or empty directory."""
    run_operation(lambda: create_project(path))


@cli.command()
def createapp(name: str) -> None:
    """Scaffold an app in the current directory."""
    run_operation(lambda: create_app(name))
    typer.echo(f"Add {name!r} to Settings.apps.")


@cli.command()
def dev(
    ctx: typer.Context,
    entrypoint: Annotated[str, typer.Option(help="ASGI app as module:attribute.")] = "main:app",
    host: Annotated[str, typer.Option()] = "127.0.0.1",
    port: Annotated[int, typer.Option(min=0, max=65535)] = 8000,
) -> None:
    """Run the development server with reload from the project directory."""
    module, _, attribute = entrypoint.partition(":")
    if not module or not attribute:
        raise typer.BadParameter("Expected module:attribute", param_hint="--entrypoint")

    env = os.environ.copy()
    if ctx.obj:
        env["OBOX_SETTINGS_MODULE"] = ctx.obj

    def serve() -> None:
        # The Uvicorn reloader keeps running if the first server process cannot import the app.
        check_import = (
            "from pkgutil import resolve_name\nfrom sys import argv\nresolve_name(argv[1])"
        )
        result = subprocess.run(  # noqa: S603
            [sys.executable, "-c", check_import, entrypoint], env=env, check=False
        )
        if result.returncode:
            raise typer.Exit(result.returncode)

        command = [sys.executable, "-m", "uvicorn", entrypoint, "--reload"]
        command.extend(["--host", host, "--port", str(port)])
        with subprocess.Popen(command, env=env) as server:  # noqa: S603
            try:
                code = server.wait()
            except KeyboardInterrupt:
                # The server also receives Ctrl+C and needs time to stop its worker.
                code = server.wait()
        raise typer.Exit(code)

    run_operation(serve)


@cli.command()
def makemigrations(
    ctx: typer.Context,
    app: Annotated[str | None, typer.Argument()] = None,
    message: Annotated[str, typer.Option("-m", "--message", prompt=True)] = "",
    *,
    empty: bool = False,
) -> None:
    async def operation(migrations: Migrations) -> None:
        result = await migrations.make(app, message, empty=empty)
        for path in result:
            typer.echo(str(path))
        if not result:
            typer.echo("No changes detected.")

    migrate_operation(ctx, operation)


@cli.command()
def migrate(
    ctx: typer.Context,
    app: Annotated[str | None, typer.Argument()] = None,
    revision: Annotated[str, typer.Argument()] = "head",
    *,
    sql: bool = False,
) -> None:
    migrate_operation(ctx, lambda migrations: migrations.upgrade(app, revision, sql=sql))


@cli.command()
def downgrade(ctx: typer.Context, app: str, revision: str) -> None:
    migrate_operation(ctx, lambda migrations: migrations.downgrade(app, revision))


@cli.command()
def showmigrations(ctx: typer.Context, app: Annotated[str | None, typer.Argument()] = None) -> None:
    async def operation(migrations: Migrations) -> None:
        for name, states in (await migrations.states(app)).items():
            typer.echo(f"{name}:")
            for label, revs in states.items():
                typer.echo(f"  {label}: {', '.join(revs) or 'none'}")

    migrate_operation(ctx, operation)


@cli.command()
def check(ctx: typer.Context) -> None:
    async def operation(migrations: Migrations) -> None:
        for warning in migrations.registry.warnings:
            typer.echo(f"Warning: {warning}", err=True)
        await migrations.check()
        typer.echo("Obox checks passed.")

    migrate_operation(ctx, operation)


@cli.command()
def routes(ctx: typer.Context, output: Annotated[str, typer.Option("--format")] = "text") -> None:
    def operation() -> None:
        registry = registry_for(ctx)
        rows = [
            {
                "method": route.method,
                "path": route.path,
                "surface": route.surface,
                "action": route.action,
                "permission": route.permission,
                "public": route.public,
            }
            for route in sorted(registry.routes, key=lambda r: (r.path, r.method))
        ]
        if output == "json":
            typer.echo(json.dumps(rows, indent=2))
        elif output == "text":
            for row in rows:
                flag = "public" if row["public"] else row["permission"] or "authenticated"
                typer.echo(
                    f"{row['method']:6} {row['path']} {row['surface']} {row['action']} {flag}"
                )
        else:
            raise ValueError("--format must be text or json")

    run_operation(operation)


@cli.command("collect-files")
def collect_files_command(
    ctx: typer.Context,
    older_than_hours: Annotated[int, typer.Option(min=1, max=87600)] = 24,
) -> None:
    async def operation() -> None:
        registry = registry_for(ctx)
        if not registry.files_enabled:
            raise ValueError("Install obox.contrib.files in Settings.apps before collecting files")
        engine = make_engine(registry.settings.database_url)
        try:
            sessions = async_sessionmaker(engine)
            cutoff = datetime.now(UTC) - timedelta(hours=older_than_hours)
            removed = await collect_files(sessions, registry.settings.media_root, cutoff)
            typer.echo(f"Removed {removed} file(s).")
        finally:
            await engine.dispose()

    run_operation(lambda: asyncio.run(operation()))


@cli.command("collect-notifications")
def collect_notifications_command(
    ctx: typer.Context, older_than_days: Annotated[int, typer.Option(min=1)] = 180
) -> None:
    async def operation() -> None:
        registry = registry_for(ctx)
        if not registry.comments_enabled:
            raise ValueError(
                "Install obox.contrib.comments in Settings.apps before collecting notifications"
            )
        engine = make_engine(registry.settings.database_url)
        try:
            sessions = async_sessionmaker(engine)
            async with sessions.begin() as session:
                cutoff = datetime.now(UTC) - timedelta(days=older_than_days)
                removed = await collect_notifications(session, cutoff)
            typer.echo(f"Removed {removed} notification(s).")
        finally:
            await engine.dispose()

    run_operation(lambda: asyncio.run(operation()))


@cli.command()
def createsuperuser(
    ctx: typer.Context,
    username: Annotated[str, typer.Option(envvar="OBOX_SUPERUSER_USERNAME", prompt=True)],
    password: Annotated[
        str,
        typer.Option(
            envvar="OBOX_SUPERUSER_PASSWORD", prompt=True, hide_input=True, confirmation_prompt=True
        ),
    ],
) -> None:
    async def operation() -> None:
        registry = registry_for(ctx)
        auth = get_auth_config(registry)
        if auth is None:
            raise ValueError("Install obox.contrib.auth in Settings.apps before creating a user")
        engine = make_engine(registry.settings.database_url)
        try:
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            async with sessions.begin() as session:
                await create_user(
                    session,
                    username,
                    password,
                    superuser=True,
                    validate_password=auth.validate_password,
                )
        finally:
            await engine.dispose()

    run_operation(lambda: asyncio.run(operation()))


__all__ = ["cli"]
