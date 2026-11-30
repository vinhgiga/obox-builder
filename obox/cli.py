"""Command-line tools for bootstrapping Obox projects and applications."""

from __future__ import annotations

import argparse
import asyncio
import json
import keyword
import re
import secrets
import sys
import unicodedata
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from importlib import import_module
from importlib.resources import files
from pathlib import Path

_TEMPLATE_FILES = {
    ".editorconfig": "editorconfig.tmpl",
    "justfile": "justfile.tmpl",
    "main.py": "main.py.tmpl",
    "settings.py": "settings.py.tmpl",
}
_APP_FILES = {"__init__.py": None, "apps.py": "apps.py.tmpl", "models.py": "models.py.tmpl"}

_COMMANDS = {
    "obox.contrib.auth.cli": {"createsuperuser": "Create a superuser account."},
    "obox.contrib.jobs.cli": {"jobs": "Run and manage database background jobs."},
    "obox.contrib.webhooks.cli": {"webhooks": "Deliver durable change notifications."},
    "obox.db.migrations.cli": {
        "makemigrations": "Generate migrations for installed apps.",
        "migrate": "Apply or revert migrations.",
        "showmigrations": "Show the status of migrations by app.",
    },
}


def _scaffold(
    destination: Path,
    template: str,
    template_files: Mapping[str, str | None],
    values: Mapping[str, str],
    *,
    allow_existing: bool = False,
    allow_nonempty: bool = False,
) -> Path:
    if destination.exists():
        if not destination.is_dir():
            raise FileExistsError(f"Destination is not a directory: {destination}")
        if not allow_existing:
            raise FileExistsError(f"Destination already exists: {destination}")
        if not allow_nonempty and any(destination.iterdir()):
            raise FileExistsError(f"Destination already exists and is not empty: {destination}")
        existing = [
            str(destination / name) for name in template_files if (destination / name).exists()
        ]
        if existing:
            raise FileExistsError(f"Project files already exist: {', '.join(existing)}")

    pending = []
    parent = destination
    while not parent.exists():
        pending.append(parent)
        parent = parent.parent
    created_directories: list[Path] = []
    created_files: list[Path] = []
    try:
        for directory in reversed(pending):
            try:
                directory.mkdir()
            except FileExistsError:
                if directory == destination or not directory.is_dir():
                    raise
            else:
                created_directories.append(directory)
        template_root = files("obox.conf").joinpath(template)
        for name, template_file in template_files.items():
            content = (
                template_root.joinpath(template_file).read_text("utf-8") if template_file else ""
            )
            for marker, value in values.items():
                content = content.replace(marker, value)
            output = destination / name
            with output.open("x", encoding="utf-8") as stream:
                created_files.append(output)
                stream.write(content)
    except Exception:
        for output in created_files:
            output.unlink(missing_ok=True)
        for directory in reversed(created_directories):
            with suppress(OSError):
                directory.rmdir()
        raise
    return destination


def startproject(name: str, directory: Path | None = None) -> Path:
    """Create a runnable project skeleton."""
    if (
        not name.strip()
        or name in {".", ".."}
        or any(character in '\\/:*?"<>|' or ord(character) < 32 for character in name)
    ):
        raise ValueError("Project name must be a valid directory name.")

    destination = (directory.expanduser() if directory is not None else Path.cwd() / name).resolve()
    return _scaffold(
        destination,
        "project_template",
        _TEMPLATE_FILES,
        {
            "__SECRET_KEY__": secrets.token_urlsafe(48),
            "__PROJECT_NAME__": json.dumps(name, ensure_ascii=False),
        },
        allow_existing=True,
        allow_nonempty=directory is not None,
    )


def _identifier(name: str) -> bool:
    return name.isidentifier() and not keyword.iskeyword(name)


def startapp(name: str, directory: Path | None = None) -> str:
    """Create an importable application skeleton and return its AppConfig path."""
    if not _identifier(name):
        raise ValueError("App name must be a Python identifier and cannot be a keyword.")
    cwd = Path.cwd()
    destination = (directory or Path(name)).expanduser().resolve()
    if not destination.is_relative_to(cwd):
        raise ValueError("App destination must be inside the current directory.")
    parts = destination.relative_to(cwd).parts
    if not parts or not all(_identifier(part) for part in parts):
        raise ValueError(
            "Every app directory component must be a Python identifier and cannot be a keyword."
        )

    module = ".".join(parts)
    config = unicodedata.normalize("NFKC", name.title().replace("_", "")) + "Config"
    if not config.isidentifier():
        config = "_" + config
    label = parts[-1]
    if not re.fullmatch(r"[a-z][a-z0-9_]*", label):
        label = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode().lower()
        label = re.sub(r"[^a-z0-9_]+", "_", label).strip("_") or "app"
    if not label[0].isalpha() or label in {"en", "vi"}:
        label = f"app_{label}"
    _scaffold(
        destination,
        "app_template",
        _APP_FILES,
        {
            "__APP_CONFIG__": config,
            "    __APP_LABEL__\n": f'    label = "{label}"\n' if label != parts[-1] else "",
            "__APP_MODULE__": json.dumps(module, ensure_ascii=False),
        },
    )
    return f"{module}.apps.{config}"


def _startproject(arguments: argparse.Namespace) -> int:
    destination = startproject(arguments.name, arguments.directory)
    print(f"Created project {arguments.name!r} in {destination}")
    return 0


def _startapp(arguments: argparse.Namespace) -> int:
    configuration = startapp(arguments.name, arguments.directory)
    print(f'Add "{configuration}" to INSTALLED_APPS.')
    return 0


def _collectstatic(arguments: argparse.Namespace) -> int:
    from obox.web.assets import collect_assets

    manifest = collect_assets(Path(__file__).parent, arguments.directory.expanduser())
    print(json.dumps(manifest, sort_keys=True))
    return 0


async def _run_command(
    run: Callable[[argparse.Namespace], Awaitable[int | None]], arguments: argparse.Namespace
) -> int:
    return (await run(arguments)) or 0


def _parser(command: str | None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="obox")
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collectstatic", help="Publish immutable static assets.")
    collect.add_argument("directory", type=Path, help="Persistent static output directory")
    collect.set_defaults(func=_collectstatic)

    for name, run, help_text in (
        ("startproject", _startproject, "Create a runnable Obox project."),
        ("startapp", _startapp, "Create an Obox application."),
    ):
        subparser = commands.add_parser(name, help=help_text)
        subparser.add_argument("name")
        subparser.add_argument("directory", nargs="?", type=Path, help="Destination directory")
        subparser.set_defaults(func=run)

    for module, descriptions in _COMMANDS.items():
        if command in descriptions:
            cli = import_module(module)
            cli.add_parser(commands)
            for name in descriptions:
                commands.choices[name].set_defaults(
                    func=lambda arguments, run=cli.run: asyncio.run(_run_command(run, arguments))
                )
        else:
            for name, help_text in descriptions.items():
                commands.add_parser(name, help=help_text)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    command = (
        arguments[1]
        if arguments[:1] == ["--"] and len(arguments) > 1
        else next(iter(arguments), None)
    )
    parser = _parser(command)
    try:
        parsed = parser.parse_args(arguments)
        return int(parsed.func(parsed))
    except (ValueError, OSError) as error:
        parser.exit(1, f"obox: error: {error}\n")
