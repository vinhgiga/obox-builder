from __future__ import annotations

from collections.abc import Sequence
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .settings import import_string

if TYPE_CHECKING:
    import typer

    from .core import Registry

__all__ = ["Plugin", "discover_plugins"]


class Plugin:
    """Base class for installable Obox plugins (§2.8).

    Plugins can register apps, components, middleware, auth backends, email backends,
    CLI commands, menu items, templates, static files, and locale catalogs.
    """

    name: str = ""
    apps: list[str] = []
    components: dict[str, type[Any]] = {}
    middleware: list[Any] = []
    auth_backends: list[str | dict[str, Any]] = []
    email_backends: dict[str, str] = {}
    menu_items: list[Any] = []
    templates_dir: Path | None = None
    static_dir: Path | None = None
    locale_dir: Path | None = None

    def register_cli(self, cli: typer.Typer) -> None:
        """Register plugin Typer commands or sub-apps onto the main CLI."""

    def ready(self, reg: Registry) -> None:
        """Called once the registry has initialized apps, models, and routes."""


def _instantiate(target: object) -> Plugin:
    if isinstance(target, Plugin):
        return target
    if isinstance(target, type):
        if issubclass(target, Plugin):
            return target()
        raise TypeError(f"Plugin entry must be a Plugin subclass or instance, got {target!r}")
    if callable(target):
        result: Any = target()
        if isinstance(result, Plugin):
            return result
    raise TypeError(f"Plugin entry must be a Plugin subclass or instance, got {target!r}")


def discover_plugins(configured: Sequence[str | Plugin] = ()) -> list[Plugin]:
    """Load configured plugins and any installed 'obox.plugins' entry points."""
    plugins: list[Plugin] = []
    seen: set[str] = set()

    def add(plugin: Plugin, fallback_name: str) -> None:
        key = plugin.name or fallback_name
        if key not in seen:
            if not plugin.name:
                plugin.name = key
            seen.add(key)
            plugins.append(plugin)

    for item in configured:
        if isinstance(item, Plugin):
            add(item, type(item).__name__)
        else:
            loaded = import_string(item)
            add(_instantiate(loaded), item)

    for ep in entry_points(group="obox.plugins"):
        if ep.name in seen:
            continue
        loaded = ep.load()
        add(_instantiate(loaded), ep.name)

    return plugins
