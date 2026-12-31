from __future__ import annotations

from types import ModuleType
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from fastapi import Request
    from sqlalchemy.ext.asyncio import AsyncSession

    from .views import RouteSpec
import enum
import importlib
import inspect
import logging
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

from fastapi import HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import delete, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import with_loader_criteria
from starlette.datastructures import FormData, QueryParams

from . import auth, theme, ui
from .assets import route_url, static_url
from .db import Database, Model, label
from .i18n import Localization
from .query import encode, path, where
from .uploads import is_attachment, remove_orphans
from .views import (
    AppConfig,
    GridAction,
    GridView,
    Page,
    Tab,
    View,
    ViewNode,
    field_names,
    resolve,
    uses_layout,
)


class ValidationError(ValueError):
    """A user-facing validation failure (overall, single field, or field mapping)."""

    def __init__(
        self,
        message: str | Mapping[str, str],
        *,
        field: str | None = None,
        **params: object,
    ):
        ctx = current.get(None)

        def translate(text: str) -> str:
            if ctx:
                return ctx.locale.gettext(text, **params)
            return text.format(**params) if params else text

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

    def __init__(self, message: str, **params: object):
        ctx = current.get(None)
        self.message = (
            ctx.locale.gettext(message, **params)
            if ctx
            else message.format(**params)
            if params
            else message
        )
        super().__init__(self.message)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    SECRET_KEY: str
    DEBUG: bool = False
    STATIC_BASE_URL: str | None = None
    LOGO: str | None = None
    FAVICON: str | None = None
    INSTALLED_APPS: list[str] = ["obox.auth"]
    DATABASES: dict[str, str | dict[str, Any]] = {"default": "sqlite+aiosqlite:///db.sqlite3"}
    DATABASE_ROUTERS: list[str] = []
    TIMEZONE: str = "Asia/Ho_Chi_Minh"
    LANGUAGE: str = "vi"
    SUPPORTED_LOCALES: list[str] = ["en"]
    ROLES: dict[str, list[str]] = {}
    PERMISSIONS: list[str] = []
    AUTH_BACKEND: str | dict[str, Any] = "obox.auth.PasswordBackend"
    PASSWORD_VALIDATORS: list[str | dict[str, Any]] = [
        {"NAME": "obox.auth.MinLength", "OPTIONS": {"min_length": 8}}
    ]
    MEDIA_ROOT: Path = Path("media")
    MAX_REQUEST_SIZE: int = 64 * 1024 * 1024
    FK_AUTOCOMPLETE_THRESHOLD: int = 100
    MAX_FILE_SIZE: int = 10485760
    MAX_FILES_PER_FIELD: int = 10
    ALLOWED_TYPES: list[str] = ["png", "jpg", "jpeg", "webp", "pdf", "txt"]
    SESSION_IDLE: int = 1209600
    SESSION_MAX: int = 1209600
    HORIZON: int = 90


def settings_from(module: Settings | ModuleType):
    if isinstance(module, Settings):
        return module
    return Settings(**{k: getattr(module, k) for k in Settings.model_fields if hasattr(module, k)})


def optional(name: str):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as e:
        if e.name != name:
            raise
        return None


def on(name: str):
    def register(fn: Any):
        fn._event = name
        return fn

    return register


async def call(fn: Any, *args: Any, **kw: Any):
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


class Registry:
    def __init__(self, settings: Settings | ModuleType):
        self.settings = settings_from(settings)
        self.routes: dict[str, RouteSpec] = {}
        self.apps: dict[str, type[AppConfig]] = {}
        self.handlers: dict[str, list[Callable[..., Any]]] = {}
        self.permissions: set[str] = set()
        for code in self.settings.PERMISSIONS:
            self.permissions.update(codes(code))
        self.nodes: dict[type[ViewNode], dict[str, ui.Component]] = {}
        self.actions: dict[type[View], dict[str, GridAction]] = {}
        modules: dict[str, list[ModuleType | None]] = {}
        dirs = [Path("templates")]
        locale_dirs = [Path("locale")]
        for pkg in dict.fromkeys(["obox.auth", "obox.files", *self.settings.INSTALLED_APPS]):
            root = importlib.import_module(pkg)
            if pkg not in ("obox.auth", "obox.files"):
                root_dir = Path(root.__file__ or ".").parent
                dirs.append(root_dir / "templates")
                locale_dirs.append(root_dir / "locale")
            modules[pkg] = (
                [root] if pkg in ("obox.auth", "obox.files") else [optional(pkg + ".models")]
            )
        locale_dirs.append(Path(__file__).parent / "locale")
        self.localization = Localization(
            self.settings.LANGUAGE,
            self.settings.SUPPORTED_LOCALES,
            list(dict.fromkeys(locale_dirs)),
            self.settings.TIMEZONE,
        )
        models = [
            m.class_
            for m in Model.registry.mappers
            if any(
                m.class_.__module__ == pkg or m.class_.__module__.startswith(pkg + ".")
                for pkg in modules
            )
        ]
        self.auth_backend = auth.build(self.settings.AUTH_BACKEND)
        if not isinstance(self.auth_backend, auth.AuthBackend):
            raise ValueError("AUTH_BACKEND must extend obox.auth.AuthBackend")
        self.password_validators = [auth.build(spec) for spec in self.settings.PASSWORD_VALIDATORS]
        if any(
            not callable(getattr(validator, "validate", None))
            for validator in self.password_validators
        ):
            raise ValueError("PASSWORD_VALIDATORS entries must implement validate")
        self.database = Database(self.settings, models)
        self.guarded = {
            r.mapper.class_
            for model in models
            for r in model.__mapper__.relationships
            if r.info.get("guarded")
        }
        self.env = Environment(
            loader=FileSystemLoader([*dirs, Path(__file__).parent / "templates"]),
            autoescape=True,
            auto_reload=self.settings.DEBUG,
            undefined=StrictUndefined,
        )
        seen: set[str] = {"/", "/auth/login", "/auth/logout", "/auth/password", "/auth/profile"}
        for pkg, mods in modules.items():
            app = pkg.split(".")[-1]
            if pkg not in ("obox.auth", "obox.files"):
                mods.extend(
                    optional(pkg + "." + k)
                    for k in ("services", "policies", "views", "events", "apps")
                )
            for mod in filter(None, mods):
                for obj in list(vars(mod).values()):
                    if getattr(obj, "__module__", None) != mod.__name__:
                        continue
                    if inspect.isfunction(obj):
                        if hasattr(obj, "_event"):
                            self.handlers.setdefault(vars(obj)["_event"], []).append(obj)
                        if "route_options" in vars(obj):
                            for spec in resolve(obj, app):
                                self._register_route(spec, obj, seen)
                        continue
                    if not inspect.isclass(obj):
                        continue
                    if issubclass(obj, AppConfig):
                        self.apps[app] = obj
                    if not issubclass(obj, View) or "route_options" not in vars(obj):
                        continue
                    toolbars = [tb for tb in (obj.toolbar, obj.bottom_toolbar) if tb]
                    for tb in toolbars:
                        uses_layout(tb)
                        if tb.template_name:
                            self.env.get_template(tb.template_name)
                    uses_layout(obj)
                    self.nodes[obj] = nodes = ui.graph(obj, *toolbars)
                    self._validate_nodes(nodes, obj)
                    if issubclass(obj, GridView) and obj.actions:
                        self.actions[obj] = self._validate_actions(obj)
                    if obj.template_name:
                        self.env.get_template(obj.template_name)
                    declared = field_names(obj) if hasattr(obj, "model") else None
                    if hasattr(obj, "model"):
                        for key in [
                            *(declared or ()),
                            *obj.filters,
                            *obj.search,
                            *obj.ordering,
                            *obj.grouping,
                            *obj.readonly_fields,
                        ]:
                            if not is_attachment(obj.model, key):
                                path(obj.model, key.lstrip("-"))
                        for inline in obj.inlines:
                            rel = getattr(obj.model, inline.relation).property
                            if not rel.info.get("owned"):
                                raise ValueError(inline.relation)
                            child = rel.mapper.class_
                            for key in [*inline.fields, *inline.readonly_fields]:
                                if not is_attachment(child, key):
                                    path(child, key)
                        where(obj.model, obj.where)
                        self._validate_form_overrides(obj, declared)
                    for spec in resolve(obj, app):
                        if issubclass(obj, Page) and nodes and "perm" not in obj.route_options:
                            spec.perm = (
                                auth.AnyOf(
                                    *(
                                        c.permission()
                                        for c in nodes.values()
                                        if c.parent is None
                                        and (c.data is not None or hasattr(c, "perm"))
                                    )
                                )
                                or spec.perm
                            )
                        if spec.perm is None and hasattr(obj, "model") and declared is None:
                            raise ValueError(f"{obj}: public views require explicit fields")
                        self._register_route(spec, obj, seen)
        for pkg in modules:
            label = pkg.split(".")[-1]
            if label not in self.apps:
                tabs = [
                    Tab(s.title or s.name)[s.name]
                    for s in self.routes.values()
                    if s.name.startswith(label + ".") and s.action == "list"
                ]
                if tabs:
                    self.apps[label] = type("DefaultConfig", (AppConfig,), {"tabs": tabs})
        for config in self.apps.values():
            used: set[str] = set()
            for tab in config.tabs:
                for name in tab.routes:
                    if name not in self.routes or name in used:
                        raise ValueError(f"Invalid tab route {name}")
                    used.add(name)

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

    def _validate_actions(self, view: type[GridView]) -> dict[str, GridAction]:
        raw_actions: Any = view.actions
        if isinstance(raw_actions, str) or not isinstance(raw_actions, Sequence):
            raise TypeError(f"{view.__name__}.actions must be a sequence of @grid.action functions")
        actions: dict[str, GridAction] = {}
        for entry in cast("Sequence[Any]", raw_actions):
            act = getattr(entry, "grid_action", None)
            if not isinstance(act, GridAction):
                raise TypeError(
                    f"{view.__name__}.actions entries must be decorated with @grid.action()"
                )
            if act.name in actions:
                raise ValueError(f"{view.__name__}: duplicate action {act.name!r}")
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
        for c in nodes.values():
            self.permissions.update(codes(c.permission()))
            if (
                isinstance(c, ui.TextInput)
                and c.filter is not None
                and owner is not None
                and owner.action == "list"
                and c.filter not in owner.filters
            ):
                raise ValueError(
                    f"{owner.__name__}.{c.name}: filter '{c.filter}' is not in filters"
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
                if isinstance(c, ui.Bar):
                    path(c.data, getattr(c.x, "field", c.x))

    def find(self, m: type[Model], action: str):
        return next(
            (
                s
                for s in self.routes.values()
                if getattr(s.view, "model", None) == m and s.action == action
            ),
            None,
        )


current: ContextVar[Context] = ContextVar("obox")


def url_for(name: str, **kwargs: Any):
    return current.get().url(name, **kwargs)


class RecordActions:
    """Context-bound standard actions for record views."""

    def __init__(self, ctx: Context):
        self._ctx = ctx

    @property
    def save(self) -> ui.Save:
        c = ui.Save()
        c.name = "save"
        return c

    @property
    def save_add(self) -> ui.Save:
        c = ui.Save("Save and add another", destination="create", variant="default")
        c.name = "save_add"
        return c

    @property
    def save_continue(self) -> ui.Save:
        c = ui.Save("Save and continue editing", destination="update", variant="default")
        c.name = "save_continue"
        return c

    @property
    def save_next(self) -> ui.Save:
        c = ui.Save("Save and open next", destination="next", variant="default")
        c.name = "save_next"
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

    @property
    def actions(self) -> RecordActions:
        return RecordActions(self)

    def view_instance[T: ViewNode](self, cls: type[T]) -> T:
        key = ("view", cls)
        if key not in self.memo:
            self.memo[key] = cls()
        return cast("T", self.memo[key])

    @property
    def request(self) -> Request:
        if self._request is None:
            raise RuntimeError("No HTTP request")
        return self._request

    @property
    def app_config(self):
        spec = getattr(self, "spec", None)
        app = (
            spec.name.split(".", 1)[0]
            if spec
            else next((name for name in self.reg.apps if name != "auth"), "auth")
        )
        return self.reg.apps.get(app)

    def __init__(self, reg: Registry, db: AsyncSession, request: Request | None = None):
        self.reg, self.db, self._request = reg, db, request
        self.settings, self.database = reg.settings, reg.database
        self.locale = (
            getattr(request.state, "obox_locale", reg.localization.default)
            if request
            else reg.localization.default
        )
        self.user: auth.User | SimpleNamespace = SimpleNamespace(id=None, is_superuser=False)
        self.grants: set[str] = set()
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.guard_alerts: list[str] = []
        self.created: list[Path] = []
        self.removed: list[Path] = []
        self.paths: dict[str, str] = {}
        self.memo: dict[Any, Any] = {}
        self.values = SimpleNamespace()
        self.elevated = False
        self.params = request.query_params if request else QueryParams()
        self.hx = bool(request and request.headers.get("HX-Request"))
        self.fragment = (
            self.hx
            and not self.request.headers.get("HX-Boosted")
            and not self.request.headers.get("HX-History-Restore-Request")
        )
        self.form = FormData()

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

    def now(self):
        return datetime.now(self.locale.timezone)

    def local(self, value: datetime):
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(
            self.locale.timezone
        )

    def today(self):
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
        return (
            p == auth.LOGIN
            or self.user.is_superuser
            or any(
                g == p or g == "*" or (g.endswith(".*") and p.startswith(g[:-1]))
                for g in self.grants
            )
        )

    def require(self, p: Any):
        if not self.has_perm(p):
            raise HTTPException(403)

    def require_user(self) -> auth.User:
        if not isinstance(self.user, auth.User) or not self.user.id:
            raise HTTPException(403)
        return self.user

    def scope(self, m: type[Model]):
        return where(m, m.scope(self) if not self.elevated else None, self)

    def q(self, m: type[Model]):
        stmt = select(m).where(self.scope(m))
        for target in self.reg.guarded:
            if target is not m:
                stmt = stmt.options(
                    with_loader_criteria(target, self.scope(target), loader_only=True)
                )
        return stmt

    def add(self, obj: Any):
        self.db.add(obj)
        return obj

    async def delete(self, m: type[Model], where: Any):
        from .query import where as compile_where

        stmt = delete(m).where(self.scope(m), compile_where(m, where, self))

        result = await self.db.execute(stmt)
        keys = await self.db.run_sync(lambda session: list(remove_orphans(self.database, session)))
        self.removed.extend(self.settings.MEDIA_ROOT / key for key in keys)
        return result

    @contextmanager
    def system(self):
        logging.getLogger(__name__).info("system context user=%s", self.user.id)
        old = self.elevated
        self.elevated = True
        try:
            yield self
        finally:
            self.elevated = old

    def collect(self, session: Any, *args: Any):
        for verb, changes in (
            ("created", session.new),
            ("updated", session.dirty),
            ("deleted", session.deleted),
        ):
            for obj in changes:
                if verb == "updated" and not session.is_modified(obj, include_collections=False):
                    continue
                self.emit(f"{label(obj.__class__)}.{obj.__source__}.{verb}", obj=obj)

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
                        await self.db.commit()
                    except Exception:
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

    def emit(self, name: str, **payload: Any):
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
    ):
        url = self.request.url
        path = url.path.split("/_c/")[0] + "/_c/" + name
        if options:
            path += "/options"
        updates: dict[str, Any] = {}
        if page is not None:
            updates[name + "_page"] = page
        if sort is not None:
            updates[name + "_sort"] = sort
        if updates:
            url = url.include_query_params(**updates)
        return path + ("?" + url.query if url.query else "")

    def url(self, name: str, **kw: Any):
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

    def render(self, template: str, **kw: Any):
        return self.reg.env.get_template(template).render(
            ctx=self,
            url_for=self.url,
            static_url=partial(static_url, self.request),
            csrf=self.request.session["csrf"],
            _=self.locale.gettext,
            pgettext=self.locale.pgettext,
            ngettext=self.locale.ngettext,
            localize=self.locale.format,
            button_classes=theme.button_classes,
            badge_classes=theme.badge_classes,
            input_classes=theme.input_classes,
            **kw,
        )
