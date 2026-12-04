"""FastAPI integration, builder registration and transaction ownership."""

from __future__ import annotations

import logging
import re
import secrets
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from copy import copy
from functools import cached_property
from inspect import iscoroutinefunction
from itertools import pairwise
from types import MappingProxyType
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.routing import APIRoute, RouteContext, iter_route_contexts
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from starlette.routing import BaseRoute, Mount
from starlette.staticfiles import StaticFiles

from obox.api import CrudApi
from obox.apps import AppConfig
from obox.components.service import ComponentService
from obox.core.async_utils import invoke
from obox.core.exceptions import (
    DomainError,
    ImproperlyConfigured,
    ResourceConflict,
)
from obox.core.principal import ANONYMOUS, Identity, Permission
from obox.db.session import bind_session
from obox.db.transaction import commit_callbacks
from obox.middleware.csrf import CsrfCookieMiddleware
from obox.routes import Route
from obox.runtime.config import RuntimeConfig
from obox.runtime.context import Context
from obox.views.generic.list import GridView
from obox.views.generic.model import ModelView
from obox.web.dependencies import (
    _RoutePermission,
    api_context_dependency,
    iter_api_contexts,
    request_context,
)
from obox.web.i18n import LANGUAGES, LanguageMiddleware
from obox.web.routes import api_problem, check_route_conflicts
from obox.web.staticfiles import AssetMount

logger = logging.getLogger(__name__)


class _Runtime:
    def __init__(
        self,
        app: FastAPI,
        *,
        settings: RuntimeConfig | None = None,
        app_configs: Sequence[AppConfig] = (),
        features: Sequence[Any] = (),
        enforce_permissions: bool = True,
    ) -> None:
        from obox.web.identity import get_principal

        if getattr(app.state, "obox", None) is not None or app.middleware_stack is not None:
            raise ImproperlyConfigured("Install Obox once, before the application starts.")
        self.app = app
        self.settings = settings if settings is not None else RuntimeConfig.from_settings()
        self.session_factory = self.settings.session_factory
        self.router = APIRouter()
        self._features: dict[str, Any] = {}
        self._enforce_permissions = enforce_permissions
        self._models: set[type[Any]] = set()
        self._apps: dict[str, AppConfig] = {}
        self._routes: dict[tuple[str, str], Route] = {}
        self._components: dict[tuple[str, str], ComponentService] = {}
        self.ui_prefixes = ["/"]
        self._ui_routes: list[BaseRoute | RouteContext] = []
        self._checked = False
        if self.settings.principal_dependency is not None:
            app.dependency_overrides.setdefault(get_principal, self.settings.principal_dependency)
        for config in app_configs:
            self.add_app(config)
        self.mount_static("/_static", namespace="builder", name="obox_static")
        for feature in features:
            self.activate(feature)
        for config in tuple(self._apps.values()):
            if (factory := getattr(config, "_service_factory", None)) is not None:
                self.activate(factory())
        self._bind_apps()
        app.state.obox = self
        app.exception_handlers.setdefault(DomainError, api_problem)
        app.dependency_overrides.setdefault(api_context_dependency, request_context("api"))
        app.add_middleware(CsrfCookieMiddleware)
        app.add_middleware(LanguageMiddleware, prefixes=self.ui_prefixes, routes=self._ui_routes)

    async def startup(self, stack: AsyncExitStack) -> None:
        self.check()
        for feature in self._features.values():
            if hook := getattr(feature, "lifespan", None):
                await stack.enter_async_context(hook(self))
        for config in self._apps.values():
            stack.push_async_callback(config.shutdown)
            await config.startup()

    @property
    def apps(self) -> Mapping[str, AppConfig]:
        return MappingProxyType(self._apps)

    @property
    def components(self) -> Mapping[tuple[str, str], ComponentService]:
        return MappingProxyType(self._components)

    def component(self, name: str, *, app_label: str) -> ComponentService:
        from obox.core.exceptions import NotFound

        try:
            return self._components[app_label, name]
        except KeyError as exc:
            raise NotFound("Unknown component.") from exc

    @property
    def permissions(self) -> Mapping[str, Permission]:
        result = {}
        from obox.contrib._models import installed_models
        from obox.db.identity import model_label

        for model in installed_models():
            label, model_name = model_label(model)
            for action in ("add", "change", "delete", "view", "comment"):
                name = f"{label}.{action}_{model_name}"
                result[name] = Permission(name, action.title(), "model")
        for model in self._models:
            label, model_name = model_label(model)
            for action in ("add", "change", "delete", "view"):
                name = f"{label}.{action}_{model_name}"
                result[name] = Permission(name, action.title(), "model")
        for route in self._routes.values():
            if route.permission is not None:
                result.setdefault(
                    route.permission,
                    Permission(
                        route.permission,
                        route.name.replace("_", " ").title(),
                        "page",
                    ),
                )
        for service in self._components.values():
            declaration = service.definition
            for permission in (declaration.permission, declaration.records_permission):
                if permission is not None:
                    result.setdefault(
                        permission, Permission(permission, declaration.title, "component")
                    )
        for dependency in iter_api_contexts(self.router.routes):
            for name in dependency.permissions:
                result.setdefault(name, Permission(name, name.rsplit(".", 1)[-1].title(), "api"))
        return MappingProxyType(result)

    def add_app(self, config: AppConfig) -> None:
        if (name := config.name) in self._apps:
            raise ImproperlyConfigured(f"Application {config.name!r} is already installed.")
        self._apps[name] = copy(config)

    def _bind_apps(self) -> None:
        from obox.components.api import build_component_api
        from obox.components.binding import bind_templates
        from obox.web.navigation import build_catalog
        from obox.web.ui import create_templates

        paths = sorted(config._ui_prefix for config in self._apps.values())
        if any(path.split("/")[1] in LANGUAGES for path in paths):
            raise ImproperlyConfigured("Application UI paths must not use language prefixes.")
        if any(
            path == self.settings.api_prefix or path.startswith(self.settings.api_prefix + "/")
            for path in paths
        ) or any(a == b or b.startswith(a + "/") for a, b in pairwise(paths)):
            raise ImproperlyConfigured("Application UI prefixes must not overlap.")
        self.templates = create_templates(self.settings, tuple(self._apps.values()))
        for config in self._apps.values():
            if hasattr(config, "routes"):
                raise ImproperlyConfigured("Declare AppConfig.views, apis and components.")
            for declaration in config.components:
                service = ComponentService.bind(self, declaration, app_label=config.name)
                key = config.name, service.name
                if key in self._components:
                    raise ImproperlyConfigured(
                        "Component names must be unique within an application."
                    )
                self._components[key] = service
            if config.components:
                self.include_router(
                    build_component_api(self, config.name),
                    permission=f"{config.name}.components.access",
                )
            if (directory := config._directory / "static").is_dir():
                route = Mount(
                    config._ui_prefix + "/_static",
                    StaticFiles(directory=directory),
                    name=f"obox_{config.name}_static",
                )
                self.router.routes.append(route)
                self._ui_routes.append(route)
            self.add_ui_prefix(config._ui_prefix)
        bind_templates(self)
        for config in self._apps.values():
            self._bind_models(config)
        if self._routes or any(
            isinstance(view, type) and view.has_view(GridView)
            for config in self._apps.values()
            for view in config.views
        ):
            self.include_router(build_catalog(self), ui=True, permission="site.view_home")

    def _bind_models(self, config: AppConfig) -> None:
        user_model = getattr(getattr(self.auth, "backend", None), "user_model", None)
        for entries, base in ((config.views, ModelView), (config.apis, CrudApi)):
            used: set[str] = set()
            for target in entries:
                if base is ModelView and isinstance(target, Route):
                    continue
                if not isinstance(target, type) or not issubclass(target, base):
                    raise ImproperlyConfigured(f"Expected a {base.__name__} class.")
                name = getattr(target, "name", None)
                if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", name):
                    raise ImproperlyConfigured(
                        f"{base.__name__} names must be lowercase identifiers."
                    )
                if base is ModelView and name in used:
                    raise ImproperlyConfigured(
                        f"{config.name}.{name} is already registered for {base.__name__}."
                    )
                used.add(name)
                grant = f"{config.name}.{name}"
                path = f"/{config.name}/{name}"
                if model := getattr(getattr(target, "resource", None), "model", None):
                    if model is user_model or model.__module__ == "obox.contrib.auth.models":
                        raise ImproperlyConfigured(
                            "Authentication models use dedicated account routes."
                        )
                    self._models.add(model)
                ui = issubclass(target, ModelView)
                prefix = path if ui else self.settings.api_prefix + path
                router = target.as_router(prefix, permission_prefix=grant)
                if any(
                    not permission.startswith(config.name + ".")
                    for policy in iter_api_contexts(router.routes)
                    for permission in policy.permissions
                ):
                    raise ImproperlyConfigured(f"Route permissions must belong to {config.name}.")
                self.include_router(router, ui=ui)

    @property
    def routes(self) -> Mapping[tuple[str, str], Route]:
        return MappingProxyType(self._routes)

    @cached_property
    def signing_key(self) -> bytes:
        key = self.settings.secret_key
        if not key and self.settings.debug:
            return secrets.token_bytes(32)
        if isinstance(key, str):
            key = key.encode()
        if not key or len(key) < 32:
            raise ImproperlyConfigured(
                "SECRET_KEY must contain at least 32 bytes for signed features."
            )
        return key

    @property
    def auth(self) -> Any:
        return self.feature("auth")

    def feature(self, name: str) -> Any | None:
        return self._features.get(name)

    def activate(self, plugin: Any) -> None:
        lifespan_hook = getattr(plugin, "lifespan", None)
        if (
            not callable(getattr(plugin, "attach", None))
            or iscoroutinefunction(plugin.attach)
            or not isinstance(plugin.name, str)
            or re.fullmatch(r"[a-z][a-z0-9_-]*", plugin.name) is None
            or not isinstance(plugin.requires, tuple)
            or any(not isinstance(name, str) for name in plugin.requires)
            or (lifespan_hook is not None and not callable(lifespan_hook))
        ):
            raise ImproperlyConfigured("Invalid contrib service configuration.")
        name = plugin.name
        if name in self._features:
            raise ImproperlyConfigured(f"Any {name!r} is already installed.")
        for dependency in plugin.requires:
            if dependency not in self._features:
                raise ImproperlyConfigured(
                    f"Any {name!r} requires {dependency!r}; install it first."
                )
        self._features[name] = plugin
        plugin.attach(self)

    def add_ui_prefix(self, prefix: str) -> None:
        if not isinstance(prefix, str):
            raise ImproperlyConfigured("UI prefixes must be nonempty absolute URL paths.")
        prefix = prefix.rstrip("/") or "/"
        if not prefix.startswith("/") or any(char in prefix for char in "{}?#"):
            raise ImproperlyConfigured("UI prefixes must be nonempty absolute URL paths.")
        if prefix not in self.ui_prefixes:
            self.ui_prefixes.append(prefix)

    def mount_static(self, path: str, *, namespace: str, name: str) -> None:
        route = AssetMount(path, namespace=namespace, name=name, root=self.settings.static_root)
        self.router.routes.append(route)
        self._ui_routes.append(route)

    def include_router(
        self,
        router: APIRouter,
        *,
        ui: bool = False,
        prefix: str = "",
        permission: str | None = None,
    ) -> None:
        dependencies = (
            [Depends(_RoutePermission(permission, ui, csrf=False))]
            if self._enforce_permissions and permission
            else None
        )
        if self._checked:
            raise ImproperlyConfigured("Complete router registration before calling Obox.check().")
        self.router.include_router(router, prefix=prefix, dependencies=dependencies)
        if ui:
            self._ui_routes.extend(iter_route_contexts(self.router.routes[-1:]))

    def check(self) -> None:
        from jinja2 import TemplateNotFound

        if self._checked:
            return
        routes = tuple(iter_route_contexts(self.router.routes))
        check_route_conflicts(routes)
        names = {route.view.template_name for route in self._routes.values()}
        names.update(name for service in self._components.values() if (name := service.template))
        for name in sorted(name for name in names if name):
            try:
                self.templates.env.get_template(name)
            except TemplateNotFound as exc:
                raise ImproperlyConfigured(f"Missing template: {name}") from exc
        for config in self._apps.values():
            config.check()

        host_routes = tuple(iter_route_contexts(self.app.routes))
        host_paths = {
            (route.path_format, verb) for route in host_routes for verb in route.methods or ()
        }
        host_ids = {id(route.original_route) for route in host_routes}
        for route in routes:
            original = route.original_route
            if (
                isinstance(original, APIRoute)
                and id(original) not in host_ids
                and any((route.path_format, verb) in host_paths for verb in route.methods or ())
            ):
                original.include_in_schema = False
        self.app.include_router(self.router)
        self._checked = True

    @asynccontextmanager
    async def uow(
        self,
        *,
        principal: Identity = ANONYMOUS,
        source: str = "job",
        request: Request | None = None,
    ) -> AsyncIterator[Context]:
        ctx = None
        committing = False
        try:
            async with self.session_factory(
                expire_on_commit=False, close_resets_only=False
            ) as session:
                ctx = Context(
                    principal=principal,
                    session=session,
                    request=request,
                    source=source,
                    _owner=self,
                    _active=True,
                )
                session.info["obox.runtime.context"] = ctx

                def before_commit(_: Any) -> None:
                    if not committing and not session.in_nested_transaction():
                        raise ImproperlyConfigured("Only the unit of work may commit.")

                event.listen(session.sync_session, "before_commit", before_commit)
                try:
                    with commit_callbacks(session) as callbacks:
                        async with session.begin():
                            ctx._transaction = session.sync_session.get_transaction()
                            async with bind_session(session):
                                yield ctx
                            if session.sync_session.get_transaction() is not ctx._transaction:
                                raise ImproperlyConfigured(
                                    "The failed unit of work must be rolled back."
                                )
                            committing = True
                finally:
                    ctx._active = False
        except (IntegrityError, StaleDataError) as exc:
            raise ResourceConflict(
                "The transaction conflicts with current database state."
            ) from exc
        for _, callback in callbacks:
            try:
                await invoke(callback)
            except Exception:
                logger.exception("on_commit callback failed.")

    def context_dependency(self, source: str) -> Callable[..., Any]:
        return request_context(source)
