"""Revision discovery, application boundaries, and migration plans."""

from __future__ import annotations

import os
from collections.abc import Sequence
from io import StringIO
from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import Script, ScriptDirectory
from sqlalchemy.engine import Connection

from obox.apps import AppConfig


class MigrationHistory:
    def __init__(self, apps: Sequence[AppConfig]) -> None:
        self.paths = {app._label: app._directory.resolve() / "migrations" for app in apps}
        owners = {path: label for label, path in self.paths.items()}
        self.config = Config(output_buffer=StringIO())
        self.config.set_main_option("script_location", "obox.db:migrations")
        self.config.set_main_option(
            "file_template",
            "%%(year)d_%%(month).2d_%%(day).2d_%%(hour).2d%%(minute).2d-%%(rev)s_%%(slug)s",
        )
        self.config.set_main_option("path_separator", "os")
        locations = os.pathsep.join(str(path) for path in owners)
        self.config.set_main_option("version_locations", locations.replace("%", "%%"))
        self.directory = ScriptDirectory.from_config(self.config)
        self.revisions: dict[str, list[Script]] = {label: [] for label in self.paths}
        self.owners: dict[str, str] = {}
        self.heads: dict[str, str] = {}
        try:
            revisions = list(self.directory.walk_revisions())
            heads = self.directory.get_heads()
        except KeyError as error:
            raise ValueError(
                f"Migration history references unknown revision {error.args[0]!r}. "
                "Install the app that provides it."
            ) from error
        for script in reversed(revisions):
            label = owners[Path(script.path).resolve().parent]
            if label not in script.branch_labels:
                raise ValueError(f"Revision {script.revision!r} must belong to branch {label!r}.")
            self.owners[script.revision] = label
            self.revisions[label].append(script)
        for head in heads:
            label = self.owners[head]
            if label in self.heads:
                raise ValueError(f"App {label!r} has multiple migration heads.")
            self.heads[label] = head

    def select(self, labels: Sequence[str]) -> list[str]:
        for label in labels:
            if label not in self.paths:
                raise ValueError(f"Unknown app {label!r}. Use an INSTALLED_APPS label.")
        return list(dict.fromkeys(labels)) if labels else list(self.paths)

    def current_heads(self, connection: Connection) -> tuple[str, ...]:
        heads = MigrationContext.configure(connection).get_current_heads()
        unknown = set(heads) - self.owners.keys()
        if unknown:
            raise ValueError(
                "Database contains unknown migration revisions: "
                + ", ".join(sorted(unknown))
                + ". Check the installed apps and migration files."
            )
        return heads

    def applied(self, heads: tuple[str, ...]) -> set[str]:
        return {script.revision for script in self.directory.iterate_revisions(heads, "base")}

    def plan(
        self, heads: tuple[str, ...], app: str | None, target: str
    ) -> tuple[str, bool, list[Script]]:
        if app is None:
            destination, downgrade = "heads", False
        elif target == "zero":
            if app not in self.heads:
                return "", True, []
            destination, downgrade = f"{app}@base", True
        elif target == "head":
            if app not in self.heads:
                return "", False, []
            destination, downgrade = f"{app}@head", False
        else:
            revisions = [script.revision for script in self.revisions[app]]
            matches = [rev for rev in revisions if rev.startswith(target)]
            if target in revisions:
                matches = [target]
            if len(matches) != 1:
                raise ValueError(f"Target {target!r} must identify one migration in app {app!r}.")
            revision = matches[0]
            destination = f"{app}@{revision}"
            downgrade = revision in self.applied(heads)
        if downgrade:
            steps = list(
                self.directory.iterate_revisions(heads, destination, select_for_downgrade=True)
            )
        else:
            steps = list(self.directory.iterate_revisions(destination, heads, implicit_base=True))
            steps.reverse()
        return destination, downgrade, steps
