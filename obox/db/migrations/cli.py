"""Command-line entry points for application migrations."""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from alembic import command
from alembic.script.revision import RevisionError
from alembic.util import CommandError
from sqlalchemy import event
from sqlalchemy.engine import URL, Connection
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from obox import setup
from obox.apps import AppConfig, apps
from obox.conf import settings
from obox.core.exceptions import ImproperlyConfigured
from obox.db.engine import database_url
from obox.db.migrations.autogenerate import (
    compare_apps,
    describe_changes,
    write_empty,
    write_revisions,
)
from obox.db.migrations.graph import MigrationHistory

_POSTGRES_LOCK = 0x4F424F584D494752


def add_parser(commands: Any) -> None:
    make = commands.add_parser("makemigrations", help="Generate migrations for installed apps.")
    make.add_argument("apps", nargs="*", metavar="app")
    make.add_argument("-m", "--message", help="Describe the revision.")
    mode = make.add_mutually_exclusive_group()
    mode.add_argument("--empty", action="store_true", help="Create a blank revision for one app.")
    mode.add_argument("--check", action="store_true", help="Exit with 1 if changes are detected.")
    mode.add_argument("--dry-run", action="store_true", help="Show changes without writing files.")

    migrate = commands.add_parser("migrate", help="Apply or revert migrations.")
    migrate.add_argument("app", nargs="?")
    migrate.add_argument("target", nargs="?", default="head", help="head, zero, or a revision ID")
    migrate.add_argument("--plan", action="store_true", help="Show the plan without applying it.")
    migrate.add_argument("--yes", action="store_true", help="Confirm downgrades without prompting.")

    show = commands.add_parser("showmigrations", help="Show the status of migrations by app.")
    show.add_argument("apps", nargs="*", metavar="app")
    for parser in (make, migrate, show):
        parser.add_argument("--settings", help="Settings module; defaults to OBOX_SETTINGS_MODULE.")
        parser.set_defaults(migration_command=True)


def _make(
    connection: Connection,
    arguments: argparse.Namespace,
    configurations: Sequence[AppConfig],
    history: MigrationHistory,
    labels: Sequence[str],
) -> int:
    changes = compare_apps(connection, configurations, history, labels, arguments.message)
    if not changes:
        sys.stdout.write("No changes detected.\n")
        return 0
    if arguments.check or arguments.dry_run:
        for label, revision in changes:
            sys.stdout.write(f"{label}\n{describe_changes(revision)}\n")
        return int(arguments.check)
    write_revisions(
        history, [revision for _, revision in changes], dialect_name=connection.dialect.name
    )
    return 0


def _show(connection: Connection, history: MigrationHistory, labels: Sequence[str]) -> int:
    applied = history.applied(history.current_heads(connection))
    for label in labels:
        sys.stdout.write(f"{label}\n")
        if not history.revisions[label]:
            sys.stdout.write("  (no migrations)\n")
        for script in history.revisions[label]:
            check = "X" if script.revision in applied else " "
            sys.stdout.write(f"  [{check}] {script.revision} {script.doc}\n")
    return 0


def _migrate(
    connection: Connection, arguments: argparse.Namespace, history: MigrationHistory
) -> int:
    heads = history.current_heads(connection)
    destination, downgrade, steps = history.plan(heads, arguments.app, arguments.target)
    if not steps:
        sys.stdout.write("No migrations to apply.\n")
        return 0
    action = "Revert" if downgrade else "Apply"
    for script in steps:
        label = history.owners[script.revision]
        sys.stdout.write(f"{action} {label} {script.revision} {script.doc}\n")
    if arguments.plan:
        return 0
    if downgrade and not arguments.yes:
        if not sys.stdin.isatty():
            raise ValueError("Downgrades require confirmation. Run with --yes to proceed.")
        if input("Continue with this downgrade? [y/N] ").strip().lower() not in {"y", "yes"}:
            sys.stdout.write("Downgrade cancelled.\n")
            return 0

    if connection.dialect.name == "postgresql":
        connection.rollback()
    history.config.attributes["connection"] = connection
    migrate = command.downgrade if downgrade else command.upgrade
    migrate(history.config, destination)
    if connection.dialect.name == "sqlite":
        violation = connection.exec_driver_sql("PRAGMA foreign_key_check").first()
        if violation is not None:
            raise ValueError(f"Migration would violate a foreign key: {tuple(violation)!r}.")
    return 0


def _read_only_sqlite(url: URL) -> URL:
    if not url.database or url.database == ":memory:":
        return url
    database = Path(url.database)
    if not database.exists():
        return url.set(database=":memory:")
    return url.set(database=database.resolve().as_uri(), query={"mode": "ro", "uri": "true"})


async def _run_online(
    arguments: argparse.Namespace,
    configurations: Sequence[AppConfig],
    history: MigrationHistory,
    labels: Sequence[str],
) -> int:
    url = database_url()
    sqlite = url.get_backend_name() == "sqlite"
    applying = arguments.command == "migrate" and not arguments.plan
    if sqlite and not applying:
        url = _read_only_sqlite(url)
    options = dict(settings.DATABASES["default"].get("OPTIONS", {}))
    if sqlite and applying:
        legacy_mode = getattr(sqlite3, "LEGACY_TRANSACTION_CONTROL", None)
        if legacy_mode is not None:
            options["autocommit"] = legacy_mode
    engine = create_async_engine(url, connect_args=options, poolclass=sa.pool.NullPool)
    if sqlite and applying:

        @event.listens_for(engine.sync_engine, "connect")
        def configure_sqlite(dbapi: Any, _: object) -> None:
            dbapi.isolation_level = None
            cursor = dbapi.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=OFF")
            finally:
                cursor.close()

        @event.listens_for(engine.sync_engine, "begin")
        def begin_sqlite(connection: Connection) -> None:
            connection.exec_driver_sql("BEGIN IMMEDIATE")

    try:
        async with engine.connect() as connection:
            if arguments.command == "makemigrations":
                return await connection.run_sync(_make, arguments, configurations, history, labels)
            if arguments.command == "showmigrations":
                return await connection.run_sync(_show, history, labels)
            if not applying:
                return await connection.run_sync(_migrate, arguments, history)
            if sqlite:
                async with connection.begin():
                    return await connection.run_sync(_migrate, arguments, history)
            async with connection.begin():
                locked = await connection.scalar(
                    sa.select(sa.func.pg_try_advisory_lock(_POSTGRES_LOCK))
                )
                if not locked:
                    raise ValueError("Another Obox migration process is running on this database.")
            return await connection.run_sync(_migrate, arguments, history)
    finally:
        await engine.dispose()


async def run(arguments: argparse.Namespace) -> int:
    project_root = str(Path.cwd().resolve())
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    os.environ["OBOX_SETTINGS_MODULE"] = arguments.settings or os.environ.get(
        "OBOX_SETTINGS_MODULE", "settings"
    )
    try:
        setup()
        configurations = apps.get_app_configs()
        history = MigrationHistory(configurations)
        if arguments.command == "migrate":
            labels = history.select([arguments.app] if arguments.app is not None else [])
        else:
            labels = history.select(arguments.apps)
        if arguments.command == "makemigrations" and arguments.empty:
            if len(arguments.apps) != 1:
                raise ValueError("--empty requires exactly one app.")
            write_empty(history, labels[0], arguments.message)
            return 0
        return await _run_online(arguments, configurations, history, labels)
    except (CommandError, RevisionError, ImproperlyConfigured, SQLAlchemyError) as error:
        raise ValueError(str(error)) from error
