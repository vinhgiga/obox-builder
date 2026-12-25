from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import Registry
import asyncio
from pathlib import Path
from shutil import copyfile

import alembic
from alembic import command
from alembic.config import Config
from sqlalchemy import MetaData

from .auth import sync
from .db import UTCDateTime


def config(reg: Registry, alias: str, app: str | None = None):
    if alias not in reg.database.engines or alias in reg.database.replicas.values():
        raise ValueError(alias)
    directory = Path("migrations") / alias
    (directory / "versions").mkdir(parents=True, exist_ok=True)
    if not (directory / "env.py").exists():
        copyfile(
            Path(alembic.__file__).parent / "templates/generic/script.py.mako",
            directory / "script.py.mako",
        )
        (directory / "env.py").write_text(
            "from obox.migrate import run_environment\nrun_environment()\n"
        )
    cfg = Config()
    cfg.set_main_option("script_location", str(directory))
    cfg.set_main_option(
        "file_template",
        "%%(year)d_%%(month).2d_%%(day).2d_%%(hour).2d%%(minute).2d-%%(rev)s_%%(slug)s",
    )
    metadata = MetaData()
    for name, model in reg.database.models.items():
        label = model.__module__.split(".")[-2]
        if reg.database.aliases[name] == alias and all(
            not hasattr(r, "allow_migrate")
            or r.allow_migrate(alias, label, model.__name__) is not False
            for r in reg.database.routers
        ):
            model.metadata.tables[name].to_metadata(metadata)
    cfg.attributes.update(engine=reg.database.engines[alias], metadata=metadata, app=app)
    return cfg


def run_environment():
    from alembic import context

    attrs = context.config.attributes
    engine = attrs["engine"]

    def include(obj: Any, name: str | None, kind: str, reflected: bool, compare: Any):
        return kind != "table" or (
            name is not None
            and name in attrs["metadata"].tables
            and (not attrs["app"] or name.startswith(attrs["app"] + "_"))
        )

    def skip_empty(_context: Any, _revision: Any, directives: list[Any]):
        if directives and directives[0].upgrade_ops.is_empty():
            directives.clear()

    def render(kind: str, obj: Any, _ctx: Any):
        if kind == "type" and isinstance(obj, UTCDateTime):
            return "sa.DateTime(timezone=True)"
        return False

    def run(conn: Any = None):
        context.configure(
            connection=conn,
            url=engine.url,
            target_metadata=attrs["metadata"],
            include_object=include,
            render_item=render,
            process_revision_directives=skip_empty,
            render_as_batch=engine.dialect.name == "sqlite",
            literal_binds=conn is None,
        )
        with context.begin_transaction():
            context.run_migrations()

    async def online():
        async with engine.begin() as conn:
            await conn.run_sync(run)
        await engine.dispose()

    if context.is_offline_mode():
        run()
    else:
        asyncio.run(online())


def migrate(reg: Registry, alias: str, target: str):
    command.upgrade(config(reg, alias), target)
    if alias == "default" and target == "head":
        asyncio.run(sync(reg))
