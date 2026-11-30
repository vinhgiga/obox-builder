"""Command-line tools for bootstrapping Obox projects."""

from __future__ import annotations

import argparse
import asyncio
import json
import keyword
import re
import secrets
from collections.abc import Mapping, Sequence
from importlib.resources import files
from importlib.util import find_spec
from pathlib import Path

_TEMPLATE_FILES = {
    ".editorconfig": "editorconfig.tmpl",
    "justfile": "justfile.tmpl",
    "main.py": "main.py.tmpl",
    "settings.py": "settings.py.tmpl",
}


_APP_TEMPLATE_FILES = {
    "__init__.py": "__init__.py.tmpl",
    "apps.py": "apps.py.tmpl",
    "models.py": "models.py.tmpl",
}


def _app_config_name(label: str) -> str:
    return "".join(part.capitalize() for part in label.split("_") if part) + "Config"


def _scaffold(
    template_dir: str,
    template_files: Mapping[str, str],
    replacements: Mapping[str, str],
    destination: Path,
    *,
    allow_existing: bool,
) -> Path:
    if destination.exists():
        if not destination.is_dir():
            raise FileExistsError(f"Destination is not a directory: {destination}")
        if not allow_existing and any(destination.iterdir()):
            raise FileExistsError(f"Destination already exists and is not empty: {destination}")
        existing_files = [
            str(destination / filename)
            for filename in template_files
            if (destination / filename).exists()
        ]
        if existing_files:
            raise FileExistsError(f"Scaffold files already exist: {', '.join(existing_files)}")

    created_files: list[Path] = []
    created_directories: list[Path] = []
    try:
        missing_directories = []
        parent = destination
        while not parent.exists():
            missing_directories.append(parent)
            parent = parent.parent
        for missing_directory in reversed(missing_directories):
            missing_directory.mkdir()
            created_directories.append(missing_directory)

        template_root = files("obox.conf").joinpath(template_dir)
        replacement_pattern = (
            re.compile(
                "|".join(
                    re.escape(placeholder)
                    for placeholder in sorted(replacements, key=len, reverse=True)
                )
            )
            if replacements
            else None
        )
        for output_name, template_name in template_files.items():
            content = template_root.joinpath(template_name).read_text(encoding="utf-8")
            if replacement_pattern is not None:
                content = replacement_pattern.sub(lambda match: replacements[match[0]], content)
            output = destination / output_name
            missing_directories = []
            parent = output.parent
            while parent != destination and not parent.exists():
                missing_directories.append(parent)
                parent = parent.parent
            for missing_directory in reversed(missing_directories):
                missing_directory.mkdir()
                created_directories.append(missing_directory)
            with output.open("x", encoding="utf-8") as stream:
                created_files.append(output)
                stream.write(content)
    except Exception:
        for output in created_files:
            output.unlink(missing_ok=True)
        for directory in reversed(created_directories):
            directory.rmdir()
        raise

    return destination


def startproject(name: str, directory: Path | None = None) -> Path:
    """Create a runnable project skeleton using a Python project name."""
    if not name.isidentifier() or keyword.iskeyword(name):
        raise ValueError("Project name must be a valid Python identifier.")

    destination = (directory or Path(name)).expanduser().resolve()
    replacements = {
        "__PROJECT_NAME__": json.dumps(name, ensure_ascii=False),
        "__SECRET_KEY__": secrets.token_urlsafe(48),
    }
    return _scaffold(
        "project_template",
        _TEMPLATE_FILES,
        replacements,
        destination,
        allow_existing=directory is not None,
    )


def startapp(name: str, directory: Path | None = None) -> Path:
    """Create an app package from a Python name or dotted import path."""
    parts = name.split(".")
    if any(not part.isidentifier() or keyword.iskeyword(part) for part in parts):
        raise ValueError("App name must be a valid Python identifier or dotted path.")
    if len(parts) == 1 and find_spec(name) is not None:
        raise ValueError(f"App name {name!r} conflicts with an existing Python module.")

    destination = (directory or Path(*parts)).expanduser().resolve()
    label = parts[-1]
    module_file = destination.parent / f"{label}.py"
    if module_file.exists():
        raise ValueError(f"App name {name!r} conflicts with an existing module file: {module_file}")

    config_name = _app_config_name(label)
    replacements = {
        "__APP_NAME__": json.dumps(name, ensure_ascii=False),
        "__APP_LABEL__": label,
        "__APP_CONFIG__": config_name,
    }
    return _scaffold(
        "app_template",
        _APP_TEMPLATE_FILES,
        replacements,
        destination,
        allow_existing=directory is not None,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="obox")
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collectstatic", help="Publish immutable static assets.")
    collect.add_argument("directory", type=Path, help="Persistent static output directory")
    start = commands.add_parser("startproject", help="Create a runnable Obox project.")
    start.add_argument("name", help="Project name")
    start.add_argument("directory", nargs="?", type=Path, help="Existing project directory")
    app = commands.add_parser("startapp", help="Create an Obox app.")
    app.add_argument("name", help="App name or dotted path, e.g. app.products")
    app.add_argument("directory", nargs="?", type=Path, help="Existing app directory")
    from obox.contrib.auth.cli import add_parser as add_auth_parser
    from obox.contrib.jobs.cli import add_parser
    from obox.contrib.webhooks.cli import add_parser as add_webhooks_parser
    from obox.db.migrations.cli import add_parser as add_migrations_parser

    add_parser(commands)
    add_auth_parser(commands)
    add_webhooks_parser(commands)
    add_migrations_parser(commands)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    try:
        if getattr(arguments, "migration_command", False):
            from obox.db.migrations.cli import run as run_migrations

            return asyncio.run(run_migrations(arguments))
        if arguments.command == "collectstatic":
            from obox.web.assets import collect_assets

            manifest = collect_assets(Path(__file__).parent, arguments.directory.expanduser())
            print(json.dumps(manifest, sort_keys=True))
            return 0
        if arguments.command == "webhooks":
            from obox.contrib.webhooks.cli import run as run_webhooks

            asyncio.run(run_webhooks(arguments))
            return 0
        if arguments.command == "jobs":
            from obox.contrib.jobs.cli import run

            asyncio.run(run(arguments))
            return 0
        if arguments.command == "createsuperuser":
            from obox.contrib.auth.cli import run as run_superuser

            asyncio.run(run_superuser(arguments))
            return 0
        if arguments.command == "startapp":
            app_name = arguments.name
            destination = startapp(app_name, arguments.directory)
            app_label = app_name.rsplit(".", 1)[-1]
            config_name = _app_config_name(app_label)
            print(f"Created app {app_name!r} in {destination}")
            print("\nNext steps:")
            print(f'  1. Add "{app_name}.apps.{config_name}" to INSTALLED_APPS in settings.py')
            print(f"  2. Define models in {destination / 'models.py'}")
            print("  3. uv run obox migrate")
            print(
                f'  4. uv run obox makemigrations {app_label} -m "initial" && uv run obox migrate'
            )
            return 0
        if arguments.command == "startproject":
            project_name = arguments.name
            destination = startproject(project_name, arguments.directory)
        else:
            parser.error(f"Unknown command: {arguments.command}")
    except (ValueError, OSError) as error:
        parser.exit(1, f"obox: error: {error}\n")

    print(f"Created project {project_name!r} in {destination}")
    return 0
