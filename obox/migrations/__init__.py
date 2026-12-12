from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from alembic import command
from alembic.autogenerate import produce_migrations
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, MetaData, inspect, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from obox.apps.registry import Registry
from obox.contrib.auth.models import role_permissions
from obox.db import Base

ROOT = Path(__file__).parent


@dataclass(frozen=True, slots=True)
class MigrationApp:
    label: str
    name: str
    versions: Path
    metadata: MetaData
    url: str
    dependencies: tuple[str, ...] = ()
    bundled: bool = False

    @property
    def sqlite(self) -> bool:
        return self.url.startswith("sqlite")

    @property
    def version_table(self) -> str:
        return f"obox_{self.label}_version"

    def owns(self, name: str) -> bool:
        if self.bundled:
            return name in self.metadata.tables
        return name.startswith(f"{self.label}_") and not name.endswith("_version")

    def include_name(self, name: str | None, kind: str, _parents: Any) -> bool:
        return (name is None or self.owns(name)) if kind == "table" else True

    def include_object(
        self, obj: Any, name: str, kind: str, _reflected: bool, _counterpart: Any
    ) -> bool:
        if obj is None:
            return True
        return self.owns(name) if kind == "table" else True

    def config(self, connection: Connection | None = None) -> Config:
        cfg = Config()
        cfg.set_main_option("script_location", str(ROOT))
        cfg.set_main_option("path_separator", "newline")
        cfg.set_main_option("version_locations", str(self.versions))
        cfg.attributes["connection"] = connection
        cfg.attributes["obox_options"] = self
        return cfg

    def scripts(self) -> ScriptDirectory:
        return ScriptDirectory.from_config(self.config())

    def current(self, connection: Connection) -> tuple[str, ...]:
        return MigrationContext.configure(
            connection,
            opts={"version_table": self.version_table},
        ).get_current_heads()


class Migrations:
    def __init__(self, registry: Registry, engine: AsyncEngine):
        self.registry = registry
        self.engine = engine
        url = engine.url.render_as_string(hide_password=False)
        labels = {a.name: a.package.rsplit(".", 1)[-1] for a in registry.apps}
        if len(set(labels.values())) != len(labels) or any(
            label != service and label in labels for service, label in labels.items()
        ):
            raise ValueError("Ambiguous migration package or service name")
        self.apps = [
            MigrationApp(
                labels[app.name],
                app.name,
                app.path / "migrations" / "versions",
                app.config.migration_metadata or Base.metadata,
                url,
                tuple(labels[n] for n in app.config.depends_on),
                bundled=app.config.bundled,
            )
            for app in registry.apps
        ]

    def selected(self, name: str | None) -> list[MigrationApp]:
        if name is None:
            return self.apps
        result = [app for app in self.apps if name in (app.label, app.name)]
        if not result:
            raise ValueError(f"Unknown app {name!r}")
        return result

    @staticmethod
    async def online(
        connection: AsyncConnection,
        unit: MigrationApp,
        run: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        return await connection.run_sync(lambda conn: run(unit.config(conn), *args, **kwargs))

    async def make(self, name: str | None, message: str, *, empty: bool = False) -> list[Path]:
        result: list[Path] = []
        async with self.engine.connect() as connection:
            for unit in self.selected(name):
                if unit.bundled:
                    if name is not None:
                        raise ValueError("Framework revisions are bundled with Obox")
                    continue

                def inspect_change(conn: Connection, unit: MigrationApp = unit) -> bool:
                    if set(unit.current(conn)) != set(unit.scripts().get_heads()):
                        raise ValueError(f"{unit.label}: apply existing migrations first")
                    context = MigrationContext.configure(
                        conn,
                        opts={
                            "include_name": unit.include_name,
                            "include_object": unit.include_object,
                            "version_table": unit.version_table,
                            "compare_type": True,
                            "compare_server_default": True,
                        },
                    )
                    ops = produce_migrations(context, unit.metadata).upgrade_ops
                    return ops is not None and not ops.is_empty()

                changed = empty or await connection.run_sync(inspect_change)
                if changed:
                    unit.versions.mkdir(parents=True, exist_ok=True)
                    revision = await self.online(
                        connection, unit, command.revision, message=message, autogenerate=not empty
                    )
                    if revision is not None:
                        result.append(Path(revision.path))
        return result

    async def upgrade(self, name: str | None, revision: str, *, sql: bool = False) -> None:
        selected = self.selected(name)
        if name is None and revision != "head":
            raise ValueError("Provide an app when targeting a specific revision")
        if sql:
            for unit in selected:
                if unit.scripts().get_heads():
                    command.upgrade(unit.config(), revision, sql=True)
            return
        async with self.engine.begin() as connection:
            for unit in selected:
                if not unit.scripts().get_heads():
                    continue
                for label in unit.dependencies:
                    dependency = self.selected(label)[0]
                    if set(await connection.run_sync(dependency.current)) != set(
                        dependency.scripts().get_heads()
                    ):
                        raise ValueError(f"{unit.label}: migrate dependency {label!r} first")
                await self.online(connection, unit, command.upgrade, revision)

    async def downgrade(self, name: str, revision: str) -> None:
        unit = self.selected(name)[0]
        async with self.engine.begin() as connection:
            for dependent in self.apps:
                if unit.label in dependent.dependencies and await connection.run_sync(
                    dependent.current
                ):
                    raise ValueError(f"Downgrade dependent app {dependent.label!r} first")
            await self.online(connection, unit, command.downgrade, revision)

    async def states(self, name: str | None) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        async with self.engine.connect() as connection:
            for unit in self.selected(name):
                current = await connection.run_sync(unit.current)
                scripts = unit.scripts()
                heads = scripts.get_heads()
                applied = {
                    script.revision
                    for rev in current
                    for script in scripts.walk_revisions("base", rev)
                }
                pending = [
                    script.revision
                    for script in scripts.walk_revisions()
                    if script.revision not in applied
                ]
                result[unit.label] = {"heads": heads, "current": current, "pending": pending}
        return result

    async def check(self) -> None:
        async with self.engine.connect() as connection:
            for unit in self.apps:
                states = await connection.run_sync(unit.current)
                if set(states) != set(unit.scripts().get_heads()):
                    raise ValueError(f"{unit.label}: unapplied migrations")
                await self.online(connection, unit, command.check)
            if self.registry.auth_enabled and await connection.run_sync(
                lambda conn: inspect(conn).has_table(role_permissions.name)
            ):
                result = await connection.scalars(select(role_permissions.c.permission).distinct())
                stale = set(result) - self.registry.permissions
                if stale:
                    raise ValueError(f"Stale role grants: {', '.join(sorted(stale))}")
