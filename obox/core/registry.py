from __future__ import annotations

import importlib
import inspect
from collections.abc import AsyncGenerator, Callable, Generator, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, cast

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from obox.core.context import Context
from obox.core.pipeline import Endpoint, Routable
from obox.core.plugins import (
    RESERVED_APP_NAMES,
    AppConfig,
    Plugin,
    RouteSpec,
    codes,
    discover_plugins,
    menu_groups,
)
from obox.data.model import Database, Model
from obox.infra.assets import StaticResolver
from obox.infra.cache import CacheBackend, build_cache_backend
from obox.infra.i18n import Localization, Localizer
from obox.infra.mail import EmailBackend, build_email_backend
from obox.infra.runtime import build_backend, current, optional, resolve_module_name
from obox.infra.sessions import SessionBackend, build_session_backend
from obox.infra.settings import Settings, settings_from
from obox.infra.storage import StorageBackend, build_storage_backend

_BUILTIN_PKGS = (
    "obox.contrib.auth",
    "obox.contrib.attachments",
    "obox.contrib.comments",
    "obox.contrib.tasks",
    "obox.views.base",
    "obox.views.screens",
)


@dataclass(frozen=True)
class _DefaultMenu:
    title: str
    routes: tuple[str, ...]


def _load_components(specs: Sequence[Any], valid: Callable[[Any], bool], err: str) -> list[Any]:
    out: list[Any] = []
    for spec in specs:
        try:
            inst = build_backend(spec)
        except ValueError as exc:
            raise ValueError(f"Invalid auth component: {spec!r}") from exc
        if not valid(inst):
            raise ValueError(err)
        out.append(inst)
    return out


class Registry:
    def __init__(self, settings: Settings | ModuleType) -> None:
        self.settings = settings_from(settings)
        self.plugins: list[Plugin] = discover_plugins(self.settings.PLUGINS)
        self.routes: dict[str, RouteSpec] = {}
        self.endpoints: list[Endpoint] = []
        self.apps: dict[str, type[AppConfig]] = {}
        self.app_packages: dict[str, str] = {}
        self.handlers: dict[str, list[Callable[..., Any]]] = {}
        self.permissions: set[str] = set()
        self.custom_routes: list[Any] = []
        self.plugin_menu_items: list[Any] = [item for p in self.plugins for item in p.menu_items]
        for code in self.settings.PERMISSIONS:
            self.permissions.update(codes(code))
        self.nodes: dict[Any, dict[str, Any]] = {}
        self.actions: dict[Any, dict[str, Any]] = {}
        self.row_actions_map: dict[Any, dict[str, Any]] = {}
        self.annotations_map: dict[Any, dict[str, Any]] = {}
        self.displays_map: dict[Any, dict[str, Any]] = {}

        # Extension hooks populated by contrib / plugins (keeps core independent of upper layers)
        self.post_migrate_hooks: list[Callable[[Registry], Any]] = []
        self.authenticate_request: Callable[[Context], Any] | None = None
        self.load_user_grants: Callable[[Any, int], Any] | None = None
        self.check_password_hook: Callable[[Context, str, Any], Any] | None = None
        self.enqueue_task_hook: Callable[..., Any] | None = None
        self.attachment_files_hook: Callable[..., Any] | None = None
        self.list_comments_hook: Callable[..., Any] | None = None

        modules, template_dirs, app_static, plugin_static, locale_dirs = self._collect_packages()
        fw_dir = Path(__file__).resolve().parent.parent
        template_dirs.append(fw_dir / "templates")
        locale_dirs.append(fw_dir / "locale")
        self.static_dirs = [
            p
            for p in [Path("static"), *app_static, *plugin_static, fw_dir / "static"]
            if p.is_dir()
        ]
        self.locale_dirs = list(dict.fromkeys(locale_dirs))
        self.localization = Localization(
            self.settings.LANGUAGE,
            self.settings.effective_locales(),
            self.locale_dirs,
            self.settings.TIMEZONE,
        )
        self._init_backends(modules)
        self.env = Environment(
            loader=FileSystemLoader(list(dict.fromkeys(template_dirs))),
            autoescape=True,
            auto_reload=self.settings.DEBUG,
            undefined=StrictUndefined,
        )
        self._discover_apps_and_routes(modules)
        for plugin in self.plugins:
            plugin.ready(self)

    def _collect_packages(
        self,
    ) -> tuple[dict[str, list[ModuleType | None]], list[Path], list[Path], list[Path], list[Path]]:
        plugin_apps = [app_pkg for p in self.plugins for app_pkg in p.apps]
        installed = [resolve_module_name(p) for p in [*self.settings.INSTALLED_APPS, *plugin_apps]]
        all_pkgs = list(dict.fromkeys([*_BUILTIN_PKGS, *installed]))
        modules: dict[str, list[ModuleType | None]] = {}
        tpl_dirs: list[Path] = [Path("templates")]
        app_static: list[Path] = []
        plugin_static: list[Path] = []
        loc_dirs: list[Path] = [Path("locale")]
        for pkg in all_pkgs:
            root = importlib.import_module(pkg)
            is_builtin = pkg in _BUILTIN_PKGS
            if not is_builtin:
                root_dir = Path(getattr(root, "__file__", None) or ".").parent
                for sub, target in (
                    ("templates", tpl_dirs),
                    ("static", app_static),
                    ("locale", loc_dirs),
                ):
                    if (d := root_dir / sub).is_dir():
                        target.append(d)
            modules[pkg] = [root] if is_builtin else [optional(pkg + ".models")]
        for plugin in self.plugins:
            for pdir, target in (
                (plugin.templates_dir, tpl_dirs),
                (plugin.static_dir, plugin_static),
                (plugin.locale_dir, loc_dirs),
            ):
                if pdir and pdir.is_dir():
                    target.append(pdir)
        return modules, tpl_dirs, app_static, plugin_static, loc_dirs

    def _init_backends(self, modules: dict[str, list[ModuleType | None]]) -> None:
        auth_mod = importlib.import_module("obox.contrib.auth")
        self.user_model: type[Any] = auth_mod.get_user_model(self.settings.USER_MODEL)
        self.authenticate_request = auth_mod.authenticate_request
        self.load_user_grants = auth_mod.load_user_grants
        self.check_password_hook = auth_mod.check_password
        self.post_migrate_hooks.append(auth_mod.sync)

        att_mod = importlib.import_module("obox.contrib.attachments")
        self.attachment_files_hook = att_mod.files
        comments_mod = importlib.import_module("obox.contrib.comments")
        self.list_comments_hook = comments_mod.list_comments
        tasks_mod = importlib.import_module("obox.contrib.tasks")
        self.enqueue_task_hook = tasks_mod.enqueue

        models: list[type[Model]] = [
            cast("type[Model]", m.class_)
            for m in Model.registry.mappers
            if any(
                m.class_.__module__ == pkg or m.class_.__module__.startswith(pkg + ".")
                for pkg in modules
            )
            or m.class_ is self.user_model
            or m.class_.__module__.startswith("obox.data.")
        ]
        self.auth_backends: list[Any] = _load_components(
            [
                *self.settings.effective_auth_backends(),
                *(s for p in self.plugins for s in p.auth_backends),
            ],
            lambda b: isinstance(b, auth_mod.AuthBackend),
            "AUTH_BACKEND must extend obox.auth.AuthBackend",
        ) or [auth_mod.PasswordBackend()]
        self.auth_backend: Any = self.auth_backends[0]
        self.password_validators: list[Any] = _load_components(
            self.settings.PASSWORD_VALIDATORS,
            lambda v: callable(getattr(v, "validate", None)),
            "PASSWORD_VALIDATORS entries must implement validate",
        )
        self.database = Database(self.settings, models)
        plugin_emails = {k: v for p in self.plugins for k, v in p.email_backends.items()}
        self.email_backend: EmailBackend = build_email_backend(
            self.settings, extra_backends=plugin_emails
        )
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

    def _register_app_configs(
        self, pkg: str, mods: list[ModuleType | None], *, is_builtin: bool
    ) -> str:
        default_app = app_name = pkg.split(".")[-1]
        for mod in filter(None, mods):
            for obj in list(vars(mod).values()):
                if getattr(obj, "__module__", None) != mod.__name__:
                    continue
                if inspect.isclass(obj) and issubclass(obj, AppConfig) and obj is not AppConfig:
                    cfg_cls: type[AppConfig] = obj
                    configured = cfg_cls.name or default_app
                    if not is_builtin and configured in RESERVED_APP_NAMES:
                        raise ValueError(
                            f"App name {configured!r} clashes with reserved path "
                            f"({sorted(RESERVED_APP_NAMES)})"
                        )
                    app_name = configured
                    self.apps[app_name] = cfg_cls
                    self.app_packages[app_name] = pkg
                    for pcode in cfg_cls.permissions:
                        self.permissions.update(codes(pcode))
                    self.custom_routes.extend(cfg_cls.routes)
        if not is_builtin and app_name in RESERVED_APP_NAMES:
            raise ValueError(
                f"App name {app_name!r} clashes with reserved path ({sorted(RESERVED_APP_NAMES)})"
            )
        self.app_packages.setdefault(app_name, pkg)
        return app_name

    def _discover_module(
        self, mod: ModuleType, app_name: str, seen: set[str], compile_routable: Any
    ) -> None:
        for routable in getattr(mod, "ROUTABLES", ()):
            if isinstance(routable, Routable):
                for ep in routable.endpoints(self):
                    self.permissions.update(codes(ep.perm))
                    self.endpoints.append(ep)
        for obj in list(vars(mod).values()):
            if getattr(obj, "__module__", None) != mod.__name__:
                continue
            if inspect.isfunction(obj) and hasattr(obj, "_event"):
                self.handlers.setdefault(vars(obj)["_event"], []).append(obj)
            self.endpoints.extend(compile_routable(self, obj, app_name, seen))

    def _finalize_menus(self, modules: dict[str, list[ModuleType | None]]) -> None:
        for pkg in modules:
            if pkg in _BUILTIN_PKGS and pkg != "obox.contrib.auth":
                continue
            app_label = next(
                (k for k, v in self.app_packages.items() if v == pkg), pkg.split(".")[-1]
            )
            if app_label not in self.apps:
                menus = [
                    _DefaultMenu(s.title or s.name, (s.name,))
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

    def _discover_apps_and_routes(self, modules: dict[str, list[ModuleType | None]]) -> None:
        views_mod = importlib.import_module("obox.views.compile")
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
            is_builtin = pkg in _BUILTIN_PKGS
            if not is_builtin:
                mods.extend(
                    optional(pkg + "." + k)
                    for k in ("services", "policies", "forms", "views", "events", "tasks", "apps")
                )
            app_name = self._register_app_configs(pkg, mods, is_builtin=is_builtin)
            for mod in filter(None, mods):
                self._discover_module(mod, app_name, seen, views_mod.compile_routable)
        self._finalize_menus(modules)

    def register_route(self, spec: RouteSpec, owner: Any, seen: set[str]) -> None:
        if spec.name in self.routes or spec.path in seen or "/_" in spec.path:
            raise ValueError(f"Route collision {owner}: {spec.name} {spec.path}, set path/name")
        seen.add(spec.path)
        self.routes[spec.name] = spec
        self.permissions.update(codes(spec.perm))

    @contextmanager
    def bind_request_context(self, request: Request) -> Generator[Context, None, None]:
        ctx = Context(self, None, request)
        token = current.set(ctx)
        try:
            yield ctx
        finally:
            current.reset(token)

    def find(self, m: type[Model], action: str) -> RouteSpec | None:
        return next(
            (
                s
                for s in self.routes.values()
                if getattr(s.view, "model", None) == m and s.action == action
            ),
            None,
        )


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
    active_reg = reg
    if active_reg is None:
        if (parent := current.get(None)) is not None:
            active_reg = parent.reg
        else:
            active_reg = Registry(importlib.import_module("settings"))
    owns_db = db is None
    session = db if db is not None else active_reg.database.session()
    ctx = Context(active_reg, session, None)
    ctx.elevated = elevated
    if user is not None:
        ctx.user = user
        if getattr(user, "id", None) and (loader := getattr(active_reg, "load_user_grants", None)):
            ctx.grants = await loader(session, user.id)
    if isinstance(locale, Localizer):
        ctx.locale = locale
    elif isinstance(locale, str):
        ctx.locale = active_reg.localization.resolve(url_lang=locale, timezone_name=timezone)
    elif timezone:
        ctx.locale = ctx.locale.with_timezone(timezone)
    token = current.set(ctx)
    try:
        async with ctx.unit_of_work(owns_db=owns_db):
            yield ctx
    finally:
        current.reset(token)
