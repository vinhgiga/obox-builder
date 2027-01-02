from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from shutil import copyfile
from typing import Any

import alembic
from alembic import command
from alembic.config import Config
from alembic.operations import ops
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import MetaData, text

from .runtime import INFRA_TABLES, NAMING_CONVENTION, UTCDateTime

MIGRATIONS_DIR = Path("migrations")


@dataclass(frozen=True)
class MigrationStatus:
    current_heads: list[str]
    script_heads: list[str]

    @property
    def multiple_heads(self) -> bool:
        return len(self.script_heads) > 1

    @property
    def pending(self) -> bool:
        return set(self.current_heads) != set(self.script_heads)


def _migrations_dir(directory: Path | None = None) -> Path:
    if directory is not None:
        return directory
    if (
        not (MIGRATIONS_DIR / "env.py").exists()
        and (MIGRATIONS_DIR / "default" / "env.py").exists()
    ):
        return MIGRATIONS_DIR / "default"
    return MIGRATIONS_DIR


def config(
    reg: Any,
    alias: str = "default",
    app: str | None = None,
    *,
    directory: Path | None = None,
    allow_destructive: bool = True,
    on_destructive: Any = None,
) -> Config:
    if alias != "default":
        raise ValueError("obox migrates only the 'default' database (§5)")
    if "default" not in reg.database.engines:
        raise ValueError("default")
    target_dir = _migrations_dir(directory)
    (target_dir / "versions").mkdir(parents=True, exist_ok=True)
    if not (target_dir / "env.py").exists():
        copyfile(
            Path(alembic.__file__).parent / "templates/generic/script.py.mako",
            target_dir / "script.py.mako",
        )
        (target_dir / "env.py").write_text(
            "from obox.infra.migrate import run_environment\nrun_environment()\n",
            encoding="utf-8",
        )
    cfg = Config()
    cfg.set_main_option("script_location", str(target_dir))
    cfg.set_main_option(
        "file_template",
        "%%(year)d_%%(month).2d_%%(day).2d_%%(hour).2d%%(minute).2d-%%(rev)s_%%(slug)s",
    )
    metadata = MetaData(naming_convention=dict(NAMING_CONVENTION))
    for tbl in INFRA_TABLES:
        tbl.to_metadata(metadata)
    for name, model in reg.database.models.items():
        if not getattr(model, "__managed__", True) or reg.database.aliases[name] != "default":
            continue
        app_label = model.__module__.split(".")[-2] if "." in model.__module__ else model.__module__
        if all(
            not hasattr(r, "allow_migrate")
            or r.allow_migrate("default", app_label, model.__name__) is not False
            for r in reg.database.routers
        ):
            model.metadata.tables[name].to_metadata(metadata)
    cfg.attributes.update(
        engine=reg.database.engines["default"],
        metadata=metadata,
        app=app,
        allow_destructive=allow_destructive,
        on_destructive=on_destructive,
        destructive_ops=[],
    )
    return cfg


def has_destructive_ops(upgrade_ops: ops.UpgradeOps) -> list[str]:
    found: list[str] = []

    def walk(container: Any) -> None:
        for op_item in getattr(container, "ops", ()):
            if isinstance(op_item, ops.DropTableOp):
                found.append(f"DROP TABLE {op_item.table_name}")
            elif isinstance(op_item, ops.DropColumnOp):
                found.append(f"DROP COLUMN {op_item.table_name}.{op_item.column_name}")
            elif isinstance(op_item, ops.DropConstraintOp):
                found.append(f"DROP CONSTRAINT {op_item.table_name}.{op_item.constraint_name}")
            elif hasattr(op_item, "ops"):
                walk(op_item)

    walk(upgrade_ops)
    return found


def _process_directives(attrs: dict[str, Any], directives: list[Any]) -> None:
    if not directives:
        return
    upgrade_ops = directives[0].upgrade_ops
    if upgrade_ops.is_empty():
        directives.clear()
        return
    if destructive := has_destructive_ops(upgrade_ops):
        attrs["destructive_ops"] = destructive
        if not attrs.get("allow_destructive", True):
            confirm_cb = attrs.get("on_destructive")
            if confirm_cb is None or not confirm_cb(destructive):
                directives.clear()


def _run_migrations_sync(
    alembic_ctx: Any, attrs: dict[str, Any], is_sqlite: bool, conn: Any = None
) -> None:
    def include(_obj: Any, name: str | None, kind: str, _reflected: bool, _compare: Any) -> bool:
        if kind != "table":
            return True
        if name is None or name not in attrs["metadata"].tables:
            return False
        return not (attrs["app"] and not name.startswith(attrs["app"] + "_"))

    def render(kind: str, obj: Any, _ctx: Any) -> Any:
        return (
            "sa.DateTime(timezone=True)"
            if kind == "type" and isinstance(obj, UTCDateTime)
            else False
        )

    def directives(_c: Any, _r: Any, d: list[Any]) -> None:
        _process_directives(attrs, d)

    alembic_ctx.configure(
        connection=conn,
        url=attrs["engine"].url,
        target_metadata=attrs["metadata"],
        include_object=include,
        render_item=render,
        process_revision_directives=directives,
        render_as_batch=is_sqlite,
        literal_binds=conn is None,
    )
    with alembic_ctx.begin_transaction():
        alembic_ctx.run_migrations()
        if (
            is_sqlite
            and conn is not None
            and not alembic_ctx.is_offline_mode()
            and (violations := conn.execute(text("PRAGMA foreign_key_check")).fetchall())
        ):
            raise RuntimeError(f"SQLite foreign key violations after migration: {violations}")


async def _run_online(alembic_ctx: Any, attrs: dict[str, Any], is_sqlite: bool) -> None:
    engine = attrs["engine"]

    def _sync(conn: Any) -> None:
        _run_migrations_sync(alembic_ctx, attrs, is_sqlite, conn)

    if is_sqlite:
        async with engine.connect() as conn:
            driver = getattr(await conn.get_raw_connection(), "driver_connection", None)
            if driver is not None:
                await driver.execute("PRAGMA foreign_keys = OFF")
            try:
                async with conn.begin():
                    await conn.run_sync(_sync)
            finally:
                if conn.in_transaction():
                    await conn.rollback()
                if driver is not None:
                    await driver.execute("PRAGMA foreign_keys = ON")
    else:
        async with engine.begin() as conn:
            await conn.run_sync(_sync)
    await engine.dispose()


def run_environment() -> None:
    from alembic import context

    attrs = context.config.attributes
    is_sqlite = attrs["engine"].dialect.name == "sqlite"
    if context.is_offline_mode():
        _run_migrations_sync(context, attrs, is_sqlite)
    else:
        asyncio.run(_run_online(context, attrs, is_sqlite))


def makemigrations(
    reg: Any,
    *,
    message: str = "schema",
    app: str | None = None,
    directory: Path | None = None,
    yes: bool = False,
    on_destructive: Any = None,
) -> list[str]:
    cfg = config(
        reg,
        "default",
        app,
        directory=directory,
        allow_destructive=yes,
        on_destructive=on_destructive,
    )
    command.revision(cfg, message=message, autogenerate=True)
    return list(cfg.attributes.get("destructive_ops", []))


def merge_migrations(
    reg: Any, *, message: str = "merge heads", directory: Path | None = None
) -> None:
    command.merge(config(reg, "default", directory=directory), "heads", message=message)


def migrate(
    reg: Any,
    alias: str = "default",
    target: str = "head",
    *,
    sql: bool = False,
    rollback: bool = False,
    directory: Path | None = None,
) -> None:
    cfg = config(reg, alias, directory=directory)
    if rollback:
        command.downgrade(cfg, target, sql=sql)
        return
    command.upgrade(cfg, target, sql=sql)
    if not sql and alias == "default" and target == "head":
        for hook in getattr(reg, "post_migrate_hooks", ()):
            asyncio.run(hook(reg))


async def check_migrations(reg: Any, *, directory: Path | None = None) -> MigrationStatus:
    target_dir = _migrations_dir(directory)
    if not (target_dir / "env.py").exists():
        return MigrationStatus([], [])
    cfg = config(reg, "default", directory=target_dir)
    script_heads = list(ScriptDirectory.from_config(cfg).get_heads())
    engine = reg.database.engines["default"]

    def _get_current(conn: Any) -> list[str]:
        return list(MigrationContext.configure(conn).get_current_heads())

    async with engine.connect() as conn:
        current_heads = await conn.run_sync(_get_current)
    return MigrationStatus(current_heads, script_heads)
