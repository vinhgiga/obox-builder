from __future__ import annotations

import enum
import importlib
import inspect
import logging
import re
from collections.abc import AsyncGenerator, Callable, Generator, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlencode

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from sqlalchemy import delete, event, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import with_loader_criteria
from starlette.datastructures import FormData, QueryParams
from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, RedirectResponse

from . import auth, theme, ui
from .assets import StaticResolver, route_url, static_url
from .cache import CacheBackend, build_cache_backend
from .db import Database, Model, SoftDeleteMixin, label
from .i18n import LazyString, Localization, Localizer
from .mail import EmailBackend, build_email_backend
from .plugins import Plugin, discover_plugins
from .query import encode, path, where
from .sessions import SessionBackend, SessionData, build_session_backend
from .settings import Settings, build_backend, settings_from
from .storage import StorageBackend, build_storage_backend
from .uploads import is_attachment, remove_orphans
from .views import (
    RESERVED_APP_NAMES,
    AppConfig,
    CrudView,
    GridAction,
    GridAnnotation,
    GridDisplay,
    GridRowAction,
    GridView,
    RouteSpec,
    View,
    ViewNode,
    expand_crud,
    field_names,
    resolve,
    uses_layout,
)

if TYPE_CHECKING:
    from starlette.requests import Request

__all__ = [
    "ConflictError",
    "Context",
    "RecordActions",
    "Registry",
    "Settings",
    "ValidationError",
    "add_message",
    "call",
    "codes",
    "context",
    "current",
    "get_db",
    "get_locale",
    "get_request",
    "get_timezone",
    "get_user",
    "on",
    "on_commit",
    "optional",
    "settings_from",
    "url_for",
]


class ValidationError(ValueError):
    """A user-facing validation failure (overall, single field, or field mapping)."""

    def __init__(
        self,
        message: str | LazyString | Mapping[str, str],
        *,
        field: str | None = None,
        **params: object,
    ) -> None:
        ctx = current.get(None)

        def translate(text: str | LazyString) -> str:
            if ctx:
                return ctx.locale.gettext(text, **params)
            s = str(text)
            return s.format(**params) if params else s

        if isinstance(message, Mapping):
            if field is not None:
                raise TypeError("Cannot pass both a field mapping and field=")
            if not message:
                raise ValueError("ValidationError mapping cannot be empty")
            self.errors: dict[str, str] = {
                str(key): translate(str(text)) for key, text in message.items()
            }
            self.field: str | None = next(iter(self.errors))
            self.message: str = self.errors[self.field]
        else:
            self.message = translate(message)
            self.field = field
            self.errors = {field: self.message} if field is not None else {}
        super().__init__(self.message)


class ConflictError(ValueError):
    """A user-facing conflict failure (HTTP 409)."""

    def __init__(self, message: str | LazyString, **params: object) -> None:
        ctx = current.get(None)
        if ctx:
            self.message = ctx.locale.gettext(message, **params)
        else:
            s = str(message)
            self.message = s.format(**params) if params else s
        super().__init__(self.message)


def optional(name: str) -> ModuleType | None:
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as e:
        if e.name != name:
            raise
        return None


def on(name: str) -> Callable[[Any], Any]:
    def register(fn: Any) -> Any:
        fn._event = name
        return fn

    return register


async def call(fn: Any, *args: Any, **kw: Any) -> Any:
    if fn:
        value = fn(*args, **kw)
        return await value if inspect.isawaitable(value) else value
    return None


def codes(perm: Any) -> Iterator[str]:
    if isinstance(perm, tuple):
        for p in cast("tuple[Any, ...]", perm):
            yield from codes(p)
    elif perm is not None and perm != auth.LOGIN:
        if not isinstance(perm, str) or not re.fullmatch(r"[a-z0-9_]+(\.[a-z0-9_]+){2}", perm):
            raise ValueError(f"Invalid permission {perm}")
        yield perm


def menu_groups(config: type[AppConfig]) -> list[Any]:
    return list(config.menu) if config.menu else []


class Registry:
    def __init__(self, settings: Settings | ModuleType) -> None:
        self.settings = settings_from(settings)
        self.plugins: list[Plugin] = discover_plugins(self.settings.PLUGINS)
        self.routes: dict[str, RouteSpec] = {}
        self.apps: dict[str, type[AppConfig]] = {}
        self.app_packages: dict[str, str] = {}
        self.handlers: dict[str, list[Callable[..., Any]]] = {}
        self.permissions: set[str] = set()
        self.custom_routes: list[Any] = []
        self.plugin_components: dict[str, type[Any]] = {}
        for code in self.settings.PERMISSIONS:
            self.permissions.update(codes(code))
        self.nodes: dict[type[ViewNode], dict[str, ui.Component]] = {}
        self.actions: dict[type[View], dict[str, GridAction]] = {}
        self.row_actions_map: dict[type[View], dict[str, GridRowAction]] = {}
        self.annotations_map: dict[type[View], dict[str, GridAnnotation]] = {}
        self.displays_map: dict[type[View], dict[str, GridDisplay]] = {}

        # Import built-in framework models so their tables live in Model.metadata
        builtin_pkgs = [
            "obox.auth",
            "obox.files",
            "obox.sessions",
            "obox.cache",
            "obox.history",
            "obox.comments",
            "obox.tasks",
            "obox.views",
        ]
        plugin_apps = [app_pkg for p in self.plugins for app_pkg in p.apps]
        all_pkgs = list(dict.fromkeys([*builtin_pkgs, *self.settings.INSTALLED_APPS, *plugin_apps]))

        modules: dict[str, list[ModuleType | None]] = {}
        template_dirs: list[Path] = [Path("templates")]
        app_static_dirs: list[Path] = []
        plugin_static_dirs: list[Path] = []
        locale_dirs: list[Path] = [Path("locale")]

        for pkg in all_pkgs:
            root = importlib.import_module(pkg)
            is_builtin = pkg in builtin_pkgs
            if not is_builtin:
                root_dir = Path(root.__file__ or ".").parent
                if (root_dir / "templates").is_dir():
                    template_dirs.append(root_dir / "templates")
                if (root_dir / "static").is_dir():
                    app_static_dirs.append(root_dir / "static")
                if (root_dir / "locale").is_dir():
                    locale_dirs.append(root_dir / "locale")
            modules[pkg] = [root] if is_builtin else [optional(pkg + ".models")]

        for plugin in self.plugins:
            self.plugin_components.update(plugin.components)
            if plugin.templates_dir and plugin.templates_dir.is_dir():
                template_dirs.append(plugin.templates_dir)
            if plugin.static_dir and plugin.static_dir.is_dir():
                plugin_static_dirs.append(plugin.static_dir)
            if plugin.locale_dir and plugin.locale_dir.is_dir():
                locale_dirs.append(plugin.locale_dir)

        framework_dir = Path(__file__).parent
        template_dirs.append(framework_dir / "templates")
        locale_dirs.append(framework_dir / "locale")

        # Static override order (§11): project -> app -> plugin -> framework
        self.static_dirs: list[Path] = [
            p
            for p in [
                Path("static"),
                *app_static_dirs,
                *plugin_static_dirs,
                framework_dir / "static",
            ]
            if p.is_dir()
        ]
        self.locale_dirs: list[Path] = list(dict.fromkeys(locale_dirs))
        self.localization = Localization(
            self.settings.LANGUAGE,
            self.settings.effective_locales(),
            self.locale_dirs,
            self.settings.TIMEZONE,
        )

        # User model (UC24.8)
        self.user_model = auth.get_user_model(self.settings.USER_MODEL)

        models: list[type[Model]] = [
            cast("type[Model]", m.class_)
            for m in Model.registry.mappers
            if any(
                m.class_.__module__ == pkg or m.class_.__module__.startswith(pkg + ".")
                for pkg in modules
            )
            or m.class_ is self.user_model
        ]

        # Auth backends (§2.3, UC24.7)
        backend_specs: list[Any] = [
            *self.settings.effective_auth_backends(),
            *(spec for p in self.plugins for spec in p.auth_backends),
        ]
        self.auth_backends: list[auth.AuthBackend] = []
        for spec in backend_specs:
            try:
                b = build_backend(spec)
            except ValueError as exc:
                raise ValueError(f"Invalid auth component: {spec!r}") from exc
            if not isinstance(b, auth.AuthBackend):
                raise ValueError("AUTH_BACKEND must extend obox.auth.AuthBackend")
            self.auth_backends.append(b)
        if not self.auth_backends:
            self.auth_backends.append(auth.PasswordBackend())
        self.auth_backend: auth.AuthBackend = self.auth_backends[0]

        self.password_validators: list[Any] = []
        for spec in self.settings.PASSWORD_VALIDATORS:
            try:
                validator = build_backend(spec)
            except ValueError as exc:
                raise ValueError(f"Invalid auth component: {spec!r}") from exc
            self.password_validators.append(validator)
        if any(
            not callable(getattr(validator, "validate", None))
            for validator in self.password_validators
        ):
            raise ValueError("PASSWORD_VALIDATORS entries must implement validate")

        self.database = Database(self.settings, models)
        self.email_backend: EmailBackend = build_email_backend(self.settings)
        self.cache: CacheBackend = build_cache_backend(self.settings, self.database)
        self.session_backend: SessionBackend = build_session_backend(self.settings, self.database)
        self.storage: StorageBackend = build_storage_backend(self.settings)
        self.static_resolver = StaticResolver(
            roots=self.static_dirs,
            static_url_prefix=self.settings.STATIC_URL,
            static_base_url=self.settings.STATIC_BASE_URL,
            static_root=self.settings.STATIC_ROOT,
            debug=self.settings.DEBUG,
        )

        self.guarded = {
            r.mapper.class_
            for model in models
            for r in model.__mapper__.relationships
            if r.info.get("guarded")
        }
        self.env = Environment(
            loader=FileSystemLoader(list(dict.fromkeys(template_dirs))),
            autoescape=True,
            auto_reload=self.settings.DEBUG,
            undefined=StrictUndefined,
        )

        seen: set[str] = {
            "/",
            "/health",
            "/auth/login",
            "/auth/logout",
            "/auth/password",
            "/auth/profile",
            "/auth/forgot-password",
            "/auth/reset-password",
            "/auth/tokens",
        }

        for pkg, mods in modules.items():
            default_app = pkg.split(".")[-1]
            is_builtin = pkg in builtin_pkgs
            if not is_builtin:
                mods.extend(
                    optional(pkg + "." + k)
                    for k in ("services", "policies", "forms", "views", "events", "tasks", "apps")
                )
            # First pass: discover AppConfig so its `name` governs route generation (§3)
            app_name = default_app
            for mod in filter(None, mods):
                for obj in list(vars(mod).values()):
                    if getattr(obj, "__module__", None) != mod.__name__:
                        continue
                    if inspect.isclass(obj) and issubclass(obj, AppConfig) and obj is not AppConfig:
                        configured_name = obj.name or default_app
                        if not is_builtin and configured_name in RESERVED_APP_NAMES:
                            raise ValueError(
                                f"App name {configured_name!r} clashes with reserved path "
                                f"({sorted(RESERVED_APP_NAMES)})"
                            )
                        app_name = configured_name
                        self.apps[app_name] = obj
                        self.app_packages[app_name] = pkg
                        for pcode in obj.permissions:
                            self.permissions.update(codes(pcode))
                        self.custom_routes.extend(obj.routes)
            if not is_builtin and app_name in RESERVED_APP_NAMES:
                reserved = sorted(RESERVED_APP_NAMES)
                raise ValueError(
                    f"App name {app_name!r} clashes with reserved path ({reserved})"
                )
            self.app_packages.setdefault(app_name, pkg)

            for mod in filter(None, mods):
                for obj in list(vars(mod).values()):
                    if getattr(obj, "__module__", None) != mod.__name__:
                        continue
                    if inspect.isfunction(obj):
                        if hasattr(obj, "_event"):
                            self.handlers.setdefault(vars(obj)["_event"], []).append(obj)
                        if "route_options" in vars(obj):
                            for spec in resolve(obj, app_name):
                                self._register_route(spec, obj, seen)
                        continue
                    if not inspect.isclass(obj):
                        continue
                    if not issubclass(obj, View) or "route_options" not in vars(obj):
                        continue
                    if issubclass(obj, CrudView) and obj.route_options.get("_crud"):
                        for sub_cls, spec in expand_crud(obj, getattr(obj, "app", app_name)):
                            self._register_view_class(sub_cls, [spec], app_name, seen)
                        continue
                    specs = list(resolve(obj, app_name))
                    self._register_view_class(obj, specs, app_name, seen)

        for pkg in modules:
            if pkg in builtin_pkgs and pkg != "obox.auth":
                continue
            app_label = next(
                (k for k, v in self.app_packages.items() if v == pkg), pkg.split(".")[-1]
            )
            if app_label not in self.apps:
                menus = [
                    ui.Menu(s.title or s.name)[s.name]
                    for s in self.routes.values()
                    if s.name.startswith(app_label + ".") and s.action == "grid"
                ]
                if menus:
                    self.apps[app_label] = type(
                        "DefaultConfig", (AppConfig,), {"name": app_label, "menu": menus}
                    )

        for config in self.apps.values():
            used: set[str] = set()
            for group in menu_groups(config):
                for name in group.routes:
                    if not isinstance(name, str) or name not in self.routes or name in used:
                        raise ValueError(f"Invalid tab route {name}")
                    used.add(name)

        for plugin in self.plugins:
            plugin.ready(self)

    def _register_view_class(
        self,
        obj: type[View],
        specs: list[RouteSpec],
        app_name: str,
        seen: set[str],
    ) -> None:
        toolbars = [tb for tb in (obj.toolbar, obj.bottom_toolbar) if tb]
        for tb in toolbars:
            uses_layout(tb)
            if tb.template_name:
                self.env.get_template(tb.template_name)
        uses_layout(obj)
        self.nodes[obj] = nodes = ui.graph(obj, *toolbars)
        self._validate_nodes(nodes, obj)

        if issubclass(obj, GridView):
            annotations: dict[str, GridAnnotation] = {}
            displays: dict[str, GridDisplay] = {}
            method_actions: list[Callable[..., Any]] = []
            row_acts: dict[str, GridRowAction] = {}
            for cls in reversed(obj.__mro__):
                for attr_val in vars(cls).values():
                    if not inspect.isfunction(attr_val):
                        continue
                    if ann := getattr(attr_val, "grid_annotation", None):
                        annotations[ann.name] = ann
                    if disp := getattr(attr_val, "grid_display", None):
                        displays[disp.name] = disp
                    if getattr(attr_val, "grid_action", None) is not None:
                        method_actions.append(attr_val)
                    if ract := getattr(attr_val, "grid_row_action", None):
                        row_acts[ract.name] = ract
            if annotations:
                self.annotations_map[obj] = annotations
            if displays:
                self.displays_map[obj] = displays
            all_actions = [*obj.actions, *(fn for fn in method_actions if fn not in obj.actions)]
            if all_actions:
                self.actions[obj] = self._validate_actions(obj, all_actions, app_name)
            if row_acts:
                self.row_actions_map[obj] = self._finalize_row_actions(obj, row_acts, app_name)

        if obj.template_name:
            self.env.get_template(obj.template_name)

        declared = field_names(obj) if hasattr(obj, "model") else None
        virtual_cols = set(self.annotations_map.get(obj, ())) | set(self.displays_map.get(obj, ()))
        if hasattr(obj, "model"):
            for key in [
                *(declared or ()),
                *obj.filterable,
                *obj.search,
                *obj.ordering,
                *obj.grouping,
                *obj.readonly_fields,
            ]:
                bare = key.lstrip("-")
                if bare in virtual_cols or is_attachment(obj.model, bare):
                    continue
                path(obj.model, bare)
            for inline in obj.inlines:
                rel = getattr(obj.model, inline.relation).property
                if not rel.info.get("owned"):
                    raise ValueError(inline.relation)
                child = rel.mapper.class_
                for key in [*inline.fields, *inline.readonly_fields]:
                    if not is_attachment(child, key):
                        path(child, key)
            extra_anns = {k: ann.fn(obj()) for k, ann in self.annotations_map.get(obj, {}).items()}
            if obj.filtering is not None:
                where(obj.model, obj.filtering, extra_columns=extra_anns)
            self._validate_form_overrides(obj, declared)

        for spec in specs:
            if (
                obj.action == "view"
                and nodes
                and "perm" not in obj.route_options
            ):
                spec.perm = (
                    auth.AnyOf(
                        *(
                            c.permission()
                            for c in nodes.values()
                            if c.parent is None and (c.data is not None or hasattr(c, "perm"))
                        )
                    )
                    or spec.perm
                )
            if (
                spec.perm is None
                and hasattr(obj, "model")
                and declared is None
                and obj.form_class is None
            ):
                raise ValueError(f"{obj}: public views require explicit fields")
            self._register_route(spec, obj, seen)

    def _register_route(self, spec: RouteSpec, owner: Any, seen: set[str]) -> None:
        if spec.name in self.routes or spec.path in seen or "/_" in spec.path:
            raise ValueError(f"Route collision {owner}: {spec.name} {spec.path}, set path/name")
        seen.add(spec.path)
        self.routes[spec.name] = spec
        self.permissions.update(codes(spec.perm))

    def _validate_form_overrides(self, view: type[View], recorded: list[str] | None) -> None:
        if not view.form_overrides:
            return
        columns = sa_inspect(view.model).columns
        can_create = view.action == "create"
        has_attachments = any(is_attachment(view.model, k) for k in (recorded or ()))
        for key, widget in view.form_overrides.items():
            if not isinstance(widget, ui.Select):
                continue
            col = columns.get(key)
            if col is None:
                continue
            if col.foreign_keys:
                target = self.database.models[next(iter(col.foreign_keys)).column.table.name]
                if widget.where and not callable(widget.where):
                    where(target, widget.where)
                if widget.text:
                    path(target, widget.text)
                if isinstance(widget, ui.TreeSelect):
                    for group_col in widget.group_columns():
                        path(target, group_col)
            if isinstance(widget, ui.MultiSelect) and can_create:
                if view.inlines or has_attachments:
                    raise ValueError(
                        f"{view.__name__}: MultiSelect in form_overrides cannot be combined "
                        "with inlines or attachments"
                    )
                typ = col.type.python_type
                has_choices = bool(
                    col.foreign_keys
                    or col.info.get("choices")
                    or issubclass(typ, enum.Enum)
                    or (isinstance(widget, ui.TreeSelect) and widget.nodes)
                )
                if not has_choices:
                    raise ValueError(
                        f"{view.__name__}: MultiSelect override on '{key}' requires a foreign key "
                        "or choice column"
                    )

    def _finalize_row_actions(
        self,
        view: type[GridView],
        raw: dict[str, GridRowAction],
        app_name: str,
    ) -> dict[str, GridRowAction]:
        resource = view.model.__resource__ if hasattr(view, "model") else "item"
        out: dict[str, GridRowAction] = {}
        for name, act in raw.items():
            perm = act.perm if act.perm is not None else f"{app_name}.{resource}.{act.name}"
            final = GridRowAction(
                name=act.name,
                label=act.label,
                handler=act.handler,
                perm=perm,
                form=act.form,
                confirm=act.confirm,
                href=act.href,
                color=act.color,
                variant=act.variant,
                icon=act.icon,
            )
            self.permissions.update(codes(final.perm))
            if final.form is not None and final.form not in self.nodes:
                self.nodes[final.form] = form_nodes = ui.graph(final.form)
                self._validate_nodes(form_nodes)
            out[name] = final
        return out

    def _validate_actions(
        self,
        view: type[GridView],
        raw_actions: Sequence[Any],
        app_name: str,
    ) -> dict[str, GridAction]:
        if isinstance(raw_actions, str):
            raise TypeError(f"{view.__name__}.actions must be a sequence of @grid.action functions")
        resource = view.model.__resource__ if hasattr(view, "model") else "item"
        actions: dict[str, GridAction] = {}
        for entry in raw_actions:
            act = getattr(entry, "grid_action", None)
            if not isinstance(act, GridAction):
                raise TypeError(
                    f"{view.__name__}.actions entries must be decorated with @grid.action()"
                )
            if act.name in actions:
                raise ValueError(f"{view.__name__}: duplicate action {act.name!r}")
            # Default action perm: {app}.{resource}.{method_name} on methods (§17, UC24.5)
            is_method = any(vars(cls).get(entry.__name__) is entry for cls in view.__mro__)
            effective_perm = (
                act.perm
                if act.perm is not None
                else (f"{app_name}.{resource}.{act.name}" if is_method else None)
            )
            if effective_perm != act.perm:
                act = GridAction(
                    name=act.name,
                    label=act.label,
                    handler=act.handler,
                    perm=effective_perm,
                    form=act.form,
                    selection_field=act.selection_field,
                    submit_label=act.submit_label,
                    confirm=act.confirm,
                    color=act.color,
                    variant=act.variant,
                    icon=act.icon,
                    template_name=act.template_name,
                    background_over=act.background_over,
                )
            self.permissions.update(codes(act.perm))
            if act.template_name:
                self.env.get_template(act.template_name)
            if act.form is not None:
                uses_layout(act.form)
                if act.form.template_name:
                    self.env.get_template(act.form.template_name)
                if act.form not in self.nodes:
                    self.nodes[act.form] = form_nodes = ui.graph(act.form)
                    self._validate_nodes(form_nodes)
                else:
                    form_nodes = self.nodes[act.form]
                if act.selection_field is not None:
                    sel_node = form_nodes.get(act.selection_field)
                    if (
                        sel_node is None
                        or sel_node.parent is not None
                        or not isinstance(sel_node, ui.MultiSelect)
                    ):
                        raise ValueError(
                            f"{view.__name__}.{act.name}: selection_field "
                            f"{act.selection_field!r} must be a top-level MultiSelect or "
                            f"TreeSelect on {act.form.__name__}"
                        )
            actions[act.name] = act
        return actions

    def _validate_nodes(
        self, nodes: dict[str, ui.Component], owner: type[View] | None = None
    ) -> None:
        model = getattr(owner, "model", None) if owner is not None else None
        allowed_filters: set[str] = set(owner.filterable) if owner is not None else set()
        for c in nodes.values():
            self.permissions.update(codes(c.permission()))
            if (
                isinstance(c, ui.TextInput)
                and c.filter is not None
                and owner is not None
                and owner.action == "grid"
                and c.filter not in allowed_filters
            ):
                raise ValueError(
                    f"{owner.__name__}.{c.name}: filter '{c.filter}' is not in filters/filterable"
                )
            if isinstance(c, ui.Button) and isinstance(c.fill, Mapping) and model is not None:
                mapper = sa_inspect(model)
                for key in c.fill:
                    if ".*." in key:
                        rel_name, col_name = key.split(".*.", 1)
                        rel = mapper.relationships.get(rel_name)
                        if rel is None or not rel.uselist:
                            raise ValueError(
                                f"{owner.__name__ if owner else ''}.{c.name}: "
                                f"unknown inline relation '{rel_name}'"
                            )
                        path(rel.mapper.class_, col_name)
                    elif "-" not in key:
                        path(model, key)
            if c.template_name:
                self.env.get_template(c.template_name)
            if c.query:
                c.query.compile()
            if c.data:
                if not callable(c.where):
                    where(c.data, c.where)
                if isinstance(c, ui.Select):
                    for column in c.option_columns():
                        path(c.data, column)
                if isinstance(c, ui.Table):
                    for key in ui.paths(c):
                        path(c.data, key)
                    for key in c.sortable:
                        path(c.data, key)
                if isinstance(c, (ui.BarChart, ui.DonutChart)) and c.x is not None:
                    path(c.data, getattr(c.x, "field", c.x))

    def find(self, m: type[Model], action: str) -> RouteSpec | None:
        return next(
            (
                s
                for s in self.routes.values()
                if getattr(s.view, "model", None) == m and s.action == action
            ),
            None,
        )


current: ContextVar[Context] = ContextVar("obox")


def url_for(name: str, **kwargs: Any) -> str:
    return current.get().url(name, **kwargs)


def get_request() -> Request:
    return current.get().request


def get_user() -> Any:
    return current.get().user


def get_db() -> AsyncSession:
    return current.get().db


def get_locale() -> Localizer:
    return current.get().locale


def get_timezone() -> Any:
    return current.get().locale.timezone


def on_commit(callback: Callable[[], Any]) -> None:
    """Register a callback that runs only after the current transaction commits (§6.4)."""
    current.get().on_commit(callback)


def add_message(level: str, text: str) -> None:
    """Add a flash message toast shown to the user (§9)."""
    current.get().add_message(level, text)


@asynccontextmanager
async def context(
    *,
    reg: Registry | None = None,
    user: Any = None,
    locale: str | Localizer | None = None,
    timezone: str | None = None,
    db: AsyncSession | None = None,
    elevated: bool = False,
) -> AsyncGenerator[Context, None]:
    """Explicit async execution context for background tasks, CLI commands, and tests (§8)."""
    active_reg = reg
    if active_reg is None:
        parent = current.get(None)
        if parent is not None:
            active_reg = parent.reg
        else:
            active_reg = Registry(importlib.import_module("settings"))
    owns_db = db is None
    session = db if db is not None else active_reg.database.session()
    ctx = Context(active_reg, session, None)
    ctx.elevated = elevated
    if user is not None:
        ctx.user = user
        if getattr(user, "id", None):
            from .auth import load_user_grants

            ctx.grants = await load_user_grants(session, user.id)
    if isinstance(locale, Localizer):
        ctx.locale = locale
    elif isinstance(locale, str):
        ctx.locale = active_reg.localization.resolve(url_lang=locale, timezone_name=timezone)
    elif timezone:
        ctx.locale = ctx.locale.with_timezone(timezone)
    token = current.set(ctx)
    try:
        yield ctx
        if owns_db:
            if ctx.memo.get("_rollback"):
                await session.rollback()
                ctx.clear_on_commit()
            else:
                await session.commit()
                await ctx.run_on_commit()
    except BaseException:
        if owns_db:
            await session.rollback()
            ctx.clear_on_commit()
        raise
    finally:
        if owns_db:
            await session.close()
        current.reset(token)


class RecordActions:
    """Context-bound standard actions for record views."""

    def __init__(self, ctx: Context) -> None:
        self._ctx = ctx

    @property
    def save(self) -> ui.Save:
        c = ui.Save()
        c.name = "save"
        c.ephemeral = True
        return c

    @property
    def save_add(self) -> ui.Save:
        c = ui.Save("Save and add another", destination="create", variant="default")
        c.name = "save_add"
        c.ephemeral = True
        return c

    @property
    def save_continue(self) -> ui.Save:
        c = ui.Save("Save and continue editing", destination="update", variant="default")
        c.name = "save_continue"
        c.ephemeral = True
        return c

    @property
    def save_next(self) -> ui.Save:
        c = ui.Save("Save and open next", destination="next", variant="default")
        c.name = "save_next"
        c.ephemeral = True
        return c

    @property
    def delete(self) -> ui.Link:
        c = ui.Link(
            action="delete",
            label="Delete",
            color="danger",
            variant="outline",
        )
        c.name = "delete"
        c.ephemeral = True
        return c


class Context:
    spec: RouteSpec
    base_queryset: Any = None
    queryset: Any = None
    obj: Any = None
    total: int | None = None
    readonly = False
    can_delete = True
    tabs: dict[str, list[tuple[str, list[RouteSpec]]]]
    queries: int = 0

    def __init__(
        self,
        reg: Registry,
        db: AsyncSession | None = None,
        request: Request | None = None,
    ) -> None:
        self.reg = reg
        self._db: AsyncSession | None = db
        self._owns_db: bool = db is None
        self._request = request
        self.settings, self.database = reg.settings, reg.database
        self.locale: Localizer = (
            getattr(request.state, "obox_locale", reg.localization.default)
            if request
            else reg.localization.default
        )
        self.session: SessionData | None = (
            cast("SessionData | None", request.scope.get("session"))
            if request and isinstance(request.scope.get("session"), SessionData)
            else None
        )
        self.user: auth.User | SimpleNamespace = SimpleNamespace(id=None, is_superuser=False)
        self.api_token: auth.APIToken | None = None
        self.token_restricted: bool = False
        self.grants: set[str] = set()
        self.events: list[tuple[str, dict[str, Any]]] = []
        self._on_commit_callbacks: list[Callable[[], Any]] = []
        self.created: list[Path] = []
        self.removed: list[Path] = []
        self.created_storage_keys: list[str] = []
        self.removed_storage_keys: list[str] = []
        self.paths: dict[str, str] = {}
        self.memo: dict[Any, Any] = {}
        self.values = SimpleNamespace()
        self.elevated = False
        self.tabs = {}
        self.params = request.query_params if request else QueryParams()
        self.hx = bool(request and request.headers.get("HX-Request"))
        self.fragment = (
            self.hx
            and not self.request.headers.get("HX-Boosted")
            and not self.request.headers.get("HX-History-Restore-Request")
        )
        self.form = FormData()
        if self._db is not None:
            event.listen(self._db.sync_session, "after_flush", self.collect)

    def bind_request(self, request: Request) -> None:
        """Bind the active route's Request so Starlette/FastAPI share cached body/form."""
        self._request = request
        self.params = request.query_params
        self.hx = bool(request.headers.get("HX-Request"))
        self.fragment = (
            self.hx
            and not request.headers.get("HX-Boosted")
            and not request.headers.get("HX-History-Restore-Request")
        )

    @property
    def has_db(self) -> bool:
        return self._db is not None

    @property
    def db(self) -> AsyncSession:
        """Lazily open one AsyncSession per request upon first DB access (§6.1)."""
        if self._db is None:
            self._db = self.database.session()
            self._owns_db = True
            event.listen(self._db.sync_session, "after_flush", self.collect)
        return self._db

    async def close_db(self) -> None:
        if self._db is not None and self._owns_db:
            await self._db.close()
            self._db = None

    def on_commit(self, callback: Callable[[], Any]) -> None:
        """Schedule a callback to run ONLY after the transaction commits (§6.4)."""
        self._on_commit_callbacks.append(callback)

    def clear_on_commit(self) -> None:
        self._on_commit_callbacks.clear()

    async def run_on_commit(self) -> None:
        callbacks = list(self._on_commit_callbacks)
        self._on_commit_callbacks.clear()
        for cb in callbacks:
            await call(cb)

    def add_message(self, level: str, text: str) -> None:
        translated = self.locale.gettext(text)
        if self.session is not None:
            self.session.add_message(level, translated)
        self.emit("obox:toast", message=translated, color=level)

    def pop_messages(self) -> list[dict[str, str]]:
        if self.session is None:
            return []
        return self.session.pop_messages()

    @property
    def actions(self) -> RecordActions:
        return RecordActions(self)

    def view_instance[T: ViewNode](self, cls: type[T]) -> T:
        key = ("view", cls)
        if key not in self.memo:
            self.memo[key] = cls()
        return cast("T", self.memo[key])

    @property
    def has_request(self) -> bool:
        return self._request is not None

    @property
    def request(self) -> Request:
        if self._request is None:
            raise RuntimeError("No HTTP request")
        return self._request

    @property
    def app_config(self) -> type[AppConfig] | None:
        spec = getattr(self, "spec", None)
        app = (
            spec.name.split(".", 1)[0]
            if spec
            else next((name for name in self.reg.apps if name != "auth"), "auth")
        )
        return self.reg.apps.get(app)

    def text(self, name: str) -> str:
        value = self.form.get(name, "")
        if not isinstance(value, str):
            raise HTTPException(422, name)
        return value

    async def check_password(self, password: str, user: auth.User | None = None) -> list[str]:
        errors: list[str] = []
        for validator in self.reg.password_validators:
            try:
                await call(validator.validate, password, user)
            except auth.PasswordError as error:
                errors.append(self.locale.gettext(error.message, **error.values))
        return errors

    def now(self) -> datetime:
        return datetime.now(self.locale.timezone)

    def local(self, value: datetime) -> datetime:
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(
            self.locale.timezone
        )

    def today(self) -> date:
        return self.now().date()

    def has_perm(self, p: Any) -> bool:
        if isinstance(p, auth.AnyOf):
            return any(map(self.has_perm, p))
        if isinstance(p, auth.AllOf):
            return all(map(self.has_perm, p))
        if p is None or self.elevated:
            return True
        if not self.user.id:
            return False
        if p == auth.LOGIN:
            return True
        if self.user.is_superuser and not self.token_restricted:
            return True
        return any(
            g == p or g == "*" or (g.endswith(".*") and p.startswith(g[:-1])) for g in self.grants
        )

    def require(self, p: Any) -> None:
        if not self.has_perm(p):
            raise HTTPException(403)

    def require_user(self) -> auth.User:
        if not isinstance(self.user, auth.User) or not self.user.id:
            raise HTTPException(403)
        return self.user

    def _scope_condition(self, m: type[Model], rule: Any) -> Any:
        from sqlalchemy import Select, true, tuple_
        from sqlalchemy import inspect as sa_inspect

        if rule is None:
            return true()
        if isinstance(rule, Mapping):
            return where(m, rule, self)
        if isinstance(rule, Select):
            pk = sa_inspect(m).primary_key
            key = pk[0] if len(pk) == 1 else tuple_(*pk)
            return key.in_(rule.with_only_columns(*pk).correlate(None))
        return rule

    def scope(self, m: type[Model], *, include_deleted: bool = False) -> Any:
        from sqlalchemy import and_, true

        from .services import get_service

        if self.elevated:
            return true()
        clauses: list[Any] = []
        service_rule = get_service(m, ctx=self).scope(self.user)
        if service_rule is not None:
            clauses.append(self._scope_condition(m, service_rule))
        if issubclass(m, SoftDeleteMixin) and not include_deleted:
            clauses.append(m.deleted_at.is_(None))
        return and_(*clauses) if clauses else true()

    def apply_scope(self, stmt: Any, m: type[Model], *, include_deleted: bool = False) -> Any:
        from .services import scoped_models

        if not self.elevated:
            stmt = stmt.where(self.scope(m, include_deleted=include_deleted))
            for target in self.reg.guarded | scoped_models():
                if target is not m:
                    stmt = stmt.options(
                        with_loader_criteria(target, self.scope(target), loader_only=True)
                    )
        return stmt

    def q(self, m: type[Model], *, include_deleted: bool = False) -> Any:
        return self.apply_scope(select(m), m, include_deleted=include_deleted)

    def source(self, m: type[Model], *, allowed: Sequence[str] = ()) -> Any:
        from .query import DataSource

        return DataSource(self, m, self.q(m), frozenset(allowed))

    def add(self, obj: Any) -> Any:
        self.db.add(obj)
        return obj

    async def delete(self, m: type[Model], where: Any) -> Any:
        from .query import where as compile_where

        stmt = delete(m).where(self.scope(m), compile_where(m, where, self))
        result = await self.db.execute(stmt)
        keys = await self.db.run_sync(lambda session: list(remove_orphans(self.database, session)))
        self.removed_storage_keys.extend(keys)
        return result

    @contextmanager
    def system(self) -> Generator[Context, None, None]:
        logging.getLogger(__name__).info("system context user=%s", self.user.id)
        old = self.elevated
        self.elevated = True
        try:
            yield self
        finally:
            self.elevated = old

    def collect(self, session: Any, *args: Any) -> None:
        for verb, changes in (
            ("created", session.new),
            ("updated", session.dirty),
            ("deleted", session.deleted),
        ):
            for obj in changes:
                if verb == "updated" and not session.is_modified(obj, include_collections=False):
                    continue
                if obj.__tablename__.startswith("obox_"):
                    continue
                self.emit(f"{label(obj.__class__)}.{obj.__resource__}.{verb}", obj=obj)

    async def notify(self) -> dict[str, Any]:
        topics: dict[str, Any] = {}
        batch = self.events
        for _ in range(8):
            if not batch:
                break
            self.events = []
            for name, payload in batch:
                topics[name] = {}
                if name == "obox:saved":
                    topics[name] = {
                        k: payload[k]
                        for k in ("next_url", "next_list", "redirect")
                        if payload.get(k)
                    }
                elif name == "obox:toast":
                    topics[name] = {
                        "message": payload.get("message", ""),
                        "color": payload.get("color", "success"),
                    }
                for handler in self.reg.handlers.get(name, []):
                    start = len(self.events)
                    try:
                        await call(handler, SimpleNamespace(name=name, **payload), self)
                        if self.has_db:
                            await self.db.commit()
                    except Exception:
                        if self.has_db:
                            await self.db.rollback()
                        del self.events[start:]
                        topics["obox:warning"] = {}
                        logging.getLogger(__name__).exception("Observer failed %s", name)
            batch = self.events
        if batch:
            logging.getLogger(__name__).warning("Event depth limit exceeded")
        if topics:
            topics["obox:event"] = {"names": list(topics)}
        return topics

    def emit(self, name: str, **payload: Any) -> None:
        self.events.append((name, payload))

    def toast(self, message: str, *, color: theme.Color = "success") -> None:
        self.emit("obox:toast", message=self.locale.gettext(message), color=color)

    def action_url(self, name: str) -> str:
        url = self.request.url
        base = url.path.split("/_a/")[0].split("/_c/")[0] + "/_a/" + name
        return base + ("?" + url.query if url.query else "")

    def component_url(
        self,
        name: str,
        *,
        options: bool = False,
        page: int | None = None,
        sort: str | None = None,
    ) -> str:
        url = self.request.url
        base_path = url.path.split("/_c/")[0] + "/_c/" + name
        if options:
            base_path += "/options"
        updates: dict[str, Any] = {}
        if page is not None:
            updates[name + "_page"] = page
        if sort is not None:
            updates[name + "_sort"] = sort
        if updates:
            url = url.include_query_params(**updates)
        return base_path + ("?" + url.query if url.query else "")

    def url(self, name: str, **kw: Any) -> str:
        if name in ("static", "project_static") and "path" in kw:
            path_arg = str(kw.pop("path"))
            resolved = self.static(path_arg)
            if kw:
                resolved += ("&" if "?" in resolved else "?") + urlencode(kw, doseq=True)
            return resolved
        route_params: dict[str, tuple[str, ...]] = getattr(
            self.request.app.state, "route_params", {}
        )
        if name not in route_params:
            for r in self.request.app.routes:
                if getattr(r, "name", None) == name:
                    convertors = cast("dict[str, Any]", getattr(r, "param_convertors", {}))
                    keys = tuple(convertors)
                    if hasattr(r, "app") and "path" not in keys:
                        keys = (*keys, "path")
                    route_params[name] = keys
                    break
        names = route_params.get(name, ("id", "path"))
        params = {k: kw.pop(k) for k in names if k in kw}
        if params:
            route = str(self.request.app.url_path_for(name, **params))
        else:
            if name not in self.paths:
                self.paths[name] = str(self.request.app.url_path_for(name))
            route = self.paths[name]
        if "where" in kw:
            kw["where"] = encode(kw["where"])
        url = route + ("?" + urlencode(kw, doseq=True) if kw else "")
        return route_url(self.request, name, url)

    def static(self, path_str: str) -> str:
        root_path = self._request.scope.get("root_path", "") if self._request else ""
        return self.reg.static_resolver.url(path_str, root_path=root_path)

    def redirect(self, url: str) -> HTMLResponse | RedirectResponse:
        if self.hx and not self.request.headers.get("HX-Boosted"):
            return HTMLResponse("", headers={"HX-Redirect": url})
        return RedirectResponse(url, 303)

    def page_navigation(self) -> tuple[list[tuple[str, list[RouteSpec]]], list[RouteSpec]]:
        spec = self.spec
        v = spec.view
        empty: list[RouteSpec] = []
        empty_tabs: list[tuple[str, list[RouteSpec]]] = []
        tabs = next(
            (tabs for tabs in self.tabs.values() if any(spec in links for _, links in tabs)),
            self.tabs.get(spec.name.split(".")[0], empty_tabs),
        )
        sidebar = next((links for _, links in tabs if spec in links), empty)
        if not sidebar and hasattr(v, "model"):
            sidebar = next(
                (
                    links
                    for _, links in tabs
                    if any(getattr(s.view, "model", None) == v.model for s in links)
                ),
                empty,
            )
        return tabs, sidebar

    def render_page(self, template: str, *, status_code: int = 200, **kw: Any) -> HTMLResponse:
        tabs, sidebar = self.page_navigation()
        return HTMLResponse(
            self.render(
                template,
                spec=self.spec,
                view=self.spec.view,
                tabs=tabs,
                sidebar=sidebar,
                fragment=self.fragment,
                parts=[],
                **kw,
            ),
            status_code=status_code,
        )

    def render(self, template: str, **kw: Any) -> str:
        csrf_token = ""
        if self.session is not None:
            csrf_token = str(self.session.get("csrf", ""))
        elif self._request is not None:
            raw_sess = cast("Mapping[str, Any] | None", self._request.scope.get("session"))
            if isinstance(raw_sess, Mapping):
                csrf_token = str(raw_sess.get("csrf", ""))
        flash_messages = self.pop_messages() if not self.fragment else []
        return self.reg.env.get_template(template).render(
            ctx=self,
            request=self._request,
            user=self.user,
            menu=self.tabs,
            csrf=csrf_token,
            csrf_token=csrf_token,
            messages=flash_messages,
            static=self.static,
            url_for=self.url,
            static_url=partial(static_url, self._request) if self._request else self.static,
            _=self.locale.gettext,
            pgettext=self.locale.pgettext,
            ngettext=self.locale.ngettext,
            localize=self.locale.format,
            button_classes=theme.button_classes,
            badge_classes=theme.badge_classes,
            input_classes=theme.input_classes,
            **kw,
        )
