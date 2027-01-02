from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, cast

from obox.infra.runtime import import_string

if TYPE_CHECKING:
    import typer

RESERVED_APP_NAMES = frozenset({"auth", "static", "api"})
LOGIN = "login"
PUBLIC = None


class AnyOf(tuple[Any, ...]):
    def __new__(cls, *perms: Any) -> AnyOf:
        return super().__new__(cls, perms)


class AllOf(tuple[Any, ...]):
    def __new__(cls, *perms: Any) -> AllOf:
        return super().__new__(cls, perms)


def codes(perm: Any) -> Iterator[str]:
    if isinstance(perm, tuple):
        for p in cast("tuple[Any, ...]", perm):
            yield from codes(p)
    elif perm is not None and perm != LOGIN:
        if not isinstance(perm, str) or not re.fullmatch(r"[a-z0-9_]+(\.[a-z0-9_]+){2}", perm):
            raise ValueError(f"Invalid permission {perm}")
        yield perm


def menu_groups(config: Any) -> list[Any]:
    return list(config.menu) if config.menu else []


@dataclass
class RouteSpec:
    path: str
    perm: object
    name: str
    methods: tuple[str, ...]
    action: str
    view: Any = None
    handler: Callable[..., Any] | None = None
    csrf: bool = True
    api: bool = False
    label: str | None = None

    @property
    def title(self) -> str | None:
        if self.label is not None:
            return self.label
        if self.view is not None and getattr(self.view, "label", None) is not None:
            return str(self.view.label)
        model = getattr(self.view, "model", None) if self.view is not None else None
        return getattr(model, "__label__", None) if model is not None else None


class AppConfig:
    name: ClassVar[str | None] = None
    label: ClassVar[str | None] = None
    icon: ClassVar[str | None] = None
    menu: ClassVar[Sequence[Any]] = []
    routes: ClassVar[Sequence[Any]] = []
    permissions: ClassVar[Sequence[str]] = []

    async def startup(self, app: Any) -> None:
        return None


class Plugin:
    name: str = ""
    apps: list[str] = []
    middleware: list[Any] = []
    auth_backends: list[str | dict[str, Any]] = []
    email_backends: dict[str, str] = {}
    menu_items: list[Any] = []
    templates_dir: Path | None = None
    static_dir: Path | None = None
    locale_dir: Path | None = None

    def register_cli(self, cli: typer.Typer) -> None:
        pass

    def ready(self, reg: Any) -> None:
        pass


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
            add(_instantiate(import_string(item)), item)
    for ep in entry_points(group="obox.plugins"):
        if ep.name not in seen:
            add(_instantiate(ep.load()), ep.name)
    return plugins
