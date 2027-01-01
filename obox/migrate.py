from __future__ import annotations

import asyncio
from pathlib import Path
from shutil import copyfile
from typing import TYPE_CHECKING, Any

import alembic
from alembic import command
from alembic.config import Config
from alembic.operations import ops
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import MetaData, text

from .db import UTCDateTime

if TYPE_CHECKING:
    from .core import Registry

__all__ = [
    "MigrationStatus",
    "check_migrations",
    "config",
    "has_destructive_ops",
    "makemigrations",
    "merge_migrations",
    "migrate",
    "run_environment",
]

MIGRATIONS_DIR = Path("migrations")


class MigrationStatus:
    def __init__(self, current_heads: list[str], script_heads: list[str]) -> None:
        self.current_heads = current_heads
        self.script_heads = script_heads

    @property
    def multiple_heads(self) -> bool:
        return len(self.script_heads) > 1

    @property
    def pending(self) -> bool:
        return set(self.current_heads) != set(self.script_heads)


def _migrations_dir(directory: Path | None = None) -> Path:
    if directory is not None:
        return directory
    # Support existing legacy migrations/default layout if migrations/versions doesn't exist yet
    if (
        not (MIGRATIONS_DIR / "env.py").exists()
        and (MIGRATIONS_DIR / "default" / "env.py").exists()
    ):
        return MIGRATIONS_DIR / "default"
    return MIGRATIONS_DIR


def config(
    reg: Registry,
    alias: str = "default",
    app: str | None = None,
    *,
    directory: Path | None = None,
    allow_destructive: bool = True,
    on_destructive: Any = None,
) -> Config:
    """Build Alembic config for the `default` database with a single linear history (§5)."""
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
            "from obox.migrate import run_environment\nrun_environment()\n",
            encoding="utf-8",
        )
    cfg = Config()
    cfg.set_main_option("script_location", str(target_dir))
    cfg.set_main_option(
        "file_template",
        "%%(year)d_%%(month).2d_%%(day).2d_%%(hour).2d%%(minute).2d-%%(rev)s_%%(slug)s",
    )
    from typing import Literal

    conv: Any = (
        dict(reg.database.models[next(iter(reg.database.models))].metadata.naming_convention)
        if reg.database.models
        else None
    )
    metadata = MetaData(naming_convention=conv)
    _ = Literal
    for name, model in reg.database.models.items():
        if not getattr(model, "__managed__", True):
            continue
        if reg.database.aliases[name] != "default":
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
    """Detect destructive schema changes requiring confirmation (§5)."""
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


def run_environment() -> None:
    from alembic import context

    attrs = context.config.attributes
    engine = attrs["engine"]
    is_sqlite = engine.dialect.name == "sqlite"

    def include(obj: Any, name: str | None, kind: str, reflected: bool, compare: Any) -> bool:
        if kind == "table":
            if name is None:
                return False
            # Never auto-drop tables that have no model (§5)
            if reflected and name not in attrs["metadata"].tables:
                return False
            if name not in attrs["metadata"].tables:
                return False
            if attrs["app"] and not name.startswith(attrs["app"] + "_"):
                return False
        return True

    def process_directives(_context: Any, _revision: Any, directives: list[Any]) -> None:
        if not directives:
            return
        upgrade_ops = directives[0].upgrade_ops
        if upgrade_ops.is_empty():
            directives.clear()
            return
        destructive = has_destructive_ops(upgrade_ops)
        if destructive:
            attrs["destructive_ops"] = destructive
            if not attrs.get("allow_destructive", True):
                confirm_cb = attrs.get("on_destructive")
                if confirm_cb is None or not confirm_cb(destructive):
                    directives.clear()

    def render(kind: str, obj: Any, _ctx: Any) -> Any:
        if kind == "type" and isinstance(obj, UTCDateTime):
            return "sa.DateTime(timezone=True)"
        return False

    def run(conn: Any = None) -> None:
        context.configure(
            connection=conn,
            url=engine.url,
            target_metadata=attrs["metadata"],
            include_object=include,
            render_item=render,
            process_revision_directives=process_directives,
            render_as_batch=is_sqlite,
            literal_binds=conn is None,
        )
        with context.begin_transaction():
            context.run_migrations()
            if is_sqlite and conn is not None and not context.is_offline_mode():
                violations = conn.execute(text("PRAGMA foreign_key_check")).fetchall()
                if violations:
                    raise RuntimeError(
                        f"SQLite foreign key violations after migration: {violations}"
                    )

    async def online() -> None:
        if is_sqlite:
            # SQLite requires PRAGMA foreign_keys=OFF *outside* any transaction (§5)
            async with engine.connect() as conn:
                raw = await conn.get_raw_connection()
                driver = getattr(raw, "driver_connection", None)
                if driver is not None:
                    await driver.execute("PRAGMA foreign_keys = OFF")
                try:
                    async with conn.begin():
                        await conn.run_sync(run)
                finally:
                    if conn.in_transaction():
                        await conn.rollback()
                    if driver is not None:
                        await driver.execute("PRAGMA foreign_keys = ON")
        else:
            async with engine.begin() as conn:
                await conn.run_sync(run)
        await engine.dispose()

    if context.is_offline_mode():
        run()
    else:
        asyncio.run(online())


def makemigrations(
    reg: Registry,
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
    reg: Registry,
    *,
    message: str = "merge heads",
    directory: Path | None = None,
) -> None:
    cfg = config(reg, "default", directory=directory)
    command.merge(cfg, "heads", message=message)


def migrate(
    reg: Registry,
    alias: str = "default",
    target: str = "head",
    *,
    sql: bool = False,
    rollback: bool = False,
    directory: Path | None = None,
) -> None:
    from .auth import sync

    cfg = config(reg, alias, directory=directory)
    if rollback:
        command.downgrade(cfg, target, sql=sql)
        return
    command.upgrade(cfg, target, sql=sql)
    if not sql and alias == "default" and target == "head":
        asyncio.run(sync(reg))


async def check_migrations(reg: Registry, *, directory: Path | None = None) -> MigrationStatus:
    """Check current DB revision vs script heads without modifying anything (§5, UC1.4)."""
    target_dir = _migrations_dir(directory)
    if not (target_dir / "env.py").exists():
        return MigrationStatus([], [])
    cfg = config(reg, "default", directory=target_dir)
    script = ScriptDirectory.from_config(cfg)
    script_heads = list(script.get_heads())
    engine = reg.database.engines["default"]

    def _get_current(conn: Any) -> list[str]:
        mc = MigrationContext.configure(conn)
        return list(mc.get_current_heads())

    async with engine.connect() as conn:
        current_heads = await conn.run_sync(_get_current)
    return MigrationStatus(current_heads, script_heads)
