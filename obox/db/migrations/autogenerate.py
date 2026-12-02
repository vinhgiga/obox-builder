"""Discover model tables and generate app revisions with Alembic."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Literal

import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import produce_migrations, render_python_code
from alembic.autogenerate.api import AutogenContext
from alembic.operations.ops import (
    CreateForeignKeyOp,
    CreateTableOp,
    DowngradeOps,
    MigrationScript,
    OpContainer,
    UpgradeOps,
)
from alembic.runtime.migration import MigrationContext
from alembic.util import rev_id
from sqlalchemy.engine import Connection
from sqlalchemy.exc import NoReferenceError
from sqlalchemy.orm import Mapper
from sqlalchemy.schema import SchemaItem

from obox.apps import AppConfig
from obox.db import Base
from obox.db.migrations.graph import MigrationHistory


def _model_tables(app: AppConfig) -> Iterator[sa.Table]:
    yield from getattr(app, "migration_tables", ())
    for model in app.models.values():
        mapper = sa.inspect(model, raiseerr=False)
        if isinstance(mapper, Mapper) and isinstance(mapper.local_table, sa.Table):
            yield mapper.local_table


def _target_metadata(apps: Sequence[AppConfig]) -> tuple[sa.MetaData, dict[str, str]]:
    owners: dict[str, str] = {}
    tables: dict[str, sa.Table] = {}
    for app in apps:
        for table in _model_tables(app):
            if table.key in owners and (
                owners[table.key] != app.label or tables[table.key] is not table
            ):
                raise ValueError(
                    f"Table {table.key!r} is declared more than once "
                    f"({owners[table.key]!r} and {app.label!r})."
                )
            tables[table.key] = table
            owners[table.key] = app.label
    for table in tables.values():
        for fk in table.foreign_keys:
            try:
                referenced = fk.column.table
            except NoReferenceError as error:
                raise ValueError(f"Invalid foreign key on {table.key!r}: {error}") from error
            if referenced.key not in tables:
                raise ValueError(
                    f"Foreign key on {table.key!r} references {referenced.key!r}, "
                    "which belongs to no installed app."
                )
    target = sa.MetaData(naming_convention=Base.metadata.naming_convention)
    for table in tables.values():
        table.to_metadata(target)
    return target, owners


def _compare(connection: Connection, metadata: sa.MetaData, keys: set[str]) -> MigrationScript:
    default_schema = connection.dialect.default_schema_name
    tables = [metadata.tables[key] for key in keys]
    reflected_keys = keys | {table.name for table in tables if table.schema == default_schema}
    schemas = {None if table.schema == default_schema else table.schema for table in tables}

    def include_name(name: str | None, kind: str, parents: dict[str, str]) -> bool:
        if kind == "table":
            return parents["schema_qualified_table_name"] in reflected_keys
        if kind == "schema":
            return name in schemas
        return True

    def include_object(
        obj: SchemaItem, name: str, kind: str, reflected: bool, compare_to: SchemaItem | None
    ) -> bool:
        if kind == "table" and isinstance(obj, sa.Table):
            return obj.key in (reflected_keys if reflected else keys)
        return True

    context = MigrationContext.configure(
        connection,
        opts={
            "include_name": include_name,
            "include_object": include_object,
            "include_schemas": any(schema is not None for schema in schemas),
        },
    )
    return produce_migrations(context, metadata)


def _foreign_key_targets(container: OpContainer) -> Iterator[tuple[str, str]]:
    for operation in container.ops:
        if isinstance(operation, OpContainer):
            yield from _foreign_key_targets(operation)
        elif isinstance(operation, CreateTableOp):
            for key in operation.to_table().foreign_keys:
                table, column = key.target_fullname.rsplit(".", 1)
                yield table, column
        elif isinstance(operation, CreateForeignKeyOp):
            schema = operation.kw.get("referent_schema")
            table = f"{schema}.{operation.referent_table}" if schema else operation.referent_table
            for column in operation.remote_cols:
                yield table, column


def _new_revision(
    history: MigrationHistory,
    label: str,
    message: str | None,
    *,
    changes: MigrationScript | None = None,
    dependencies: tuple[str, ...] = (),
    revision: str | None = None,
) -> MigrationScript:
    head = history.heads.get(label)
    return MigrationScript(
        revision or rev_id(),
        changes.upgrade_ops_list[0] if changes else UpgradeOps([]),
        changes.downgrade_ops_list[0] if changes else DowngradeOps([]),
        message=message or ("schema changes" if head else "initial"),
        head=head or "base",
        branch_label=None if head else label,
        depends_on=dependencies or None,
        version_path=history.paths[label],
    )


def compare_apps(
    connection: Connection,
    apps: Sequence[AppConfig],
    history: MigrationHistory,
    labels: Sequence[str],
    message: str | None,
) -> list[tuple[str, MigrationScript]]:
    if history.applied(history.current_heads(connection)) != history.owners.keys():
        raise ValueError("Database is behind the migration history. Run `obox migrate` first.")
    metadata, owners = _target_metadata(apps)
    changes: dict[str, MigrationScript] = {}
    for label in labels:
        keys = {key for key, owner in owners.items() if owner == label}
        if keys:
            diff = _compare(connection, metadata, keys)
            if not diff.upgrade_ops_list[0].is_empty():
                changes[label] = diff
    if not changes:
        return []

    revisions = {label: rev_id() for label in changes}
    inspector = sa.inspect(connection)
    live_columns: dict[str, set[str]] = {}
    sorter: TopologicalSorter[str] = TopologicalSorter()
    dependencies: dict[str, set[str]] = {label: set() for label in changes}
    for label, diff in changes.items():
        sorter.add(label)
        for table_key, column in _foreign_key_targets(diff.upgrade_ops_list[0]):
            owner = owners.get(table_key)
            if owner is None:
                raise ValueError(f"Referenced table {table_key!r} belongs to no installed app.")
            if owner == label:
                continue
            if table_key not in live_columns:
                table = metadata.tables[table_key]
                live_columns[table_key] = (
                    {
                        item["name"]
                        for item in inspector.get_columns(table.name, schema=table.schema)
                    }
                    if inspector.has_table(table.name, schema=table.schema)
                    else set()
                )
            if column not in live_columns[table_key] or owner not in history.heads:
                if owner not in revisions:
                    raise ValueError(
                        f"{label!r} requires {table_key}.{column}. "
                        f"Include app {owner!r} when generating migrations."
                    )
                sorter.add(label, owner)
                dependency = revisions[owner]
            else:
                dependency = history.heads[owner]
            dependencies[label].add(dependency)
    try:
        order = tuple(sorter.static_order())
    except CycleError as error:
        cycle = " -> ".join(error.args[1])
        raise ValueError(
            f"Cross-app migration dependency cycle: {cycle}. "
            "Create the tables first and add a foreign key in a later revision."
        ) from error
    return [
        (
            label,
            _new_revision(
                history,
                label,
                message,
                changes=changes[label],
                dependencies=tuple(sorted(dependencies[label])),
                revision=revisions[label],
            ),
        )
        for label in order
    ]


def describe_changes(revision: MigrationScript) -> str:
    return render_python_code(
        revision.upgrade_ops_list[0], render_as_batch=True, render_item=render_item
    ).strip()


def render_item(kind: str, obj: object, context: AutogenContext) -> str | Literal[False]:
    if kind == "type" and isinstance(obj, sa.types.TypeEngine):
        module = type(obj).__module__
        if (
            module.startswith("sqlalchemy.dialects.postgresql")
            and context.dialect.name != "postgresql"
        ):
            postgresql = MigrationContext.configure(dialect_name="postgresql")
            rendered = postgresql.impl.render_type(obj, context)
            if rendered:
                context.imports.add("from sqlalchemy.dialects import postgresql")
                return rendered
        if not module.startswith("sqlalchemy."):
            context.imports.add(f"import {module}")
    return False


def write_revisions(
    history: MigrationHistory,
    revisions: Sequence[MigrationScript],
    *,
    dialect_name: str,
) -> None:
    config = history.config
    config.set_main_option("revision_environment", "true")
    config.attributes["dialect_name"] = dialect_name

    def use_changes(
        context: MigrationContext, revision: object, directives: list[MigrationScript]
    ) -> None:
        directives[:] = revisions

    try:
        command.revision(config, sql=True, process_revision_directives=use_changes)
    except Exception:
        for revision in revisions:
            if revision.version_path is not None:
                for file in Path(revision.version_path).glob(f"*-{revision.rev_id}_*.py"):
                    file.unlink()
        raise


def write_empty(history: MigrationHistory, label: str, message: str | None) -> None:
    write_revisions(history, [_new_revision(history, label, message)], dialect_name="sqlite")
