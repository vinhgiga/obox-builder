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
from typing import Any, cast

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.routing import RouteContext, iter_route_contexts
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from starlette.routing import BaseRoute, Match, Mount
from starlette.routing import Route as StarletteRoute
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from obox.apps import AppConfig, validate_app_prefix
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
from obox.runtime.metadata import ResourceMetadata
from obox.web.dependencies import (
    READ_METHODS,
    _RoutePermission,
    api_context_dependency,
    iter_api_contexts,
    permission_required,
    request_context,
)
from obox.web.i18n import LANGUAGES, LanguageMiddleware
from obox.web.routes import api_problem
from obox.web.staticfiles import AssetMount

logger = logging.getLogger(__name__)


async def _mark_app_api(request: Request) -> None:
    request.state.obox_app_api = True


def _secure_fastapi_docs(app: FastAPI, permission: str) -> None:
    route_permissions: dict[tuple[str, str], bool] = {}
    if app.openapi_url:
        route_permissions[app.openapi_url, "openapi"] = False
        if app.docs_url:
            route_permissions[app.docs_url, "swagger_ui_html"] = True
            if app.swagger_ui_oauth2_redirect_url:
                route_permissions[app.swagger_ui_oauth2_redirect_url, "swagger_ui_redirect"] = (
                    True
                )
        if app.redoc_url:
            route_permissions[app.redoc_url, "redoc_html"] = True

    routes = [
        (index, route, route_permissions[route.path, route.name])
        for index, route in enumerate(app.router.routes)
        if isinstance(route, StarletteRoute)
        and (route.path, route.name) in route_permissions
    ]
    for index, route, html in reversed(routes):
        app.router.routes.pop(index)
        app.add_api_route(
            route.path,
            route.endpoint,
            methods=sorted(route.methods or {"GET"}),
            name=route.name,
            include_in_schema=False,
            dependencies=[Depends(permission_required(permission, html=html))],
        )
        protected_route = app.router.routes.pop()
        app.router.routes.insert(index, protected_route)


class _RouteAuditMiddleware:
    def __init__(self, app: ASGIApp, *, runtime: _Runtime) -> None:
        self.app, self.runtime = app, runtime

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "lifespan" and not self.runtime._frozen:
            self.runtime.check()
            self.runtime._frozen = True
        await self.app(scope, receive, send)


class _Runtime:
    _configured = False

    def __init__(
        self,
        app: FastAPI,
        *,
        settings: RuntimeConfig | None = None,
        app_configs: Sequence[AppConfig] = (),
        features: Sequence[Any] = (),
        enforce_permissions: bool = False,
        docs_permission: str = "site.view_api_docs",
    ) -> None:
        from obox.web.identity import get_principal

        if getattr(app.state, "obox", None) is not None:
            raise ImproperlyConfigured("_Runtime is already installed on this application.")
        if app.middleware_stack is not None:
            raise ImproperlyConfigured("Install _Runtime before the application starts.")
        if enforce_permissions:
            _secure_fastapi_docs(app, docs_permission)
        self.app = app
        self.settings = settings if settings is not None else RuntimeConfig.from_settings()

        original_openapi = app.openapi

        def openapi() -> dict[str, Any]:
            schema = original_openapi()
            from obox.web.routes import ApiRoute

            routes = tuple(iter_route_contexts(self.app.routes))
            if not self._features and not any(
                isinstance(route.original_route, ApiRoute) for route in routes
            ):
                return schema
            from obox.web.schemas import Problem

            definitions = Problem.model_json_schema(ref_template="#/components/schemas/{model}")
            components = schema.setdefault("components", {})
            schemas = components.setdefault("schemas", {})
            schemas.setdefault(
                "Problem", {key: value for key, value in definitions.items() if key != "$defs"}
            )
            schemas.update(definitions.get("$defs", {}))
            cookie_name = getattr(self.auth, "cookie_name", None)
            if isinstance(cookie_name, str) and cookie_name:
                components.setdefault("securitySchemes", {})["cookieAuth"] = {
                    "type": "apiKey",
                    "in": "cookie",
                    "name": cookie_name,
                }
                prefix = self.settings.api_prefix
                token_auth = bool(getattr(self.auth, "api_tokens", False))
                if token_auth:
                    components["securitySchemes"]["bearerAuth"] = {
                        "type": "http",
                        "scheme": "bearer",
                    }
                for route in routes:
                    policies = tuple(iter_api_contexts((route,)))
                    if not isinstance(route.original_route, ApiRoute) and not policies:
                        continue
                    path = route.path_format
                    if path is None:
                        continue
                    for method in route.methods or ():
                        operation = schema.get("paths", {}).get(path, {}).get(method.lower())
                        if operation is None:
                            continue
                        security: list[dict[str, list[str]]] = []
                        if policies and all(policy.public for policy in policies):
                            security.append({})
                        security.append({"cookieAuth": []})
                        if token_auth and (
                            not path.startswith(prefix + "/auth/") or path == prefix + "/auth/me"
                        ):
                            security.append({"bearerAuth": []})
                        operation.setdefault("security", security)
            return schema

        cast(Any, app).openapi = openapi

        app.exception_handlers.setdefault(DomainError, api_problem)
        self.session_factory = self.settings.session_factory
        self._features: dict[str, Any] = {}
        self._enforce_permissions = enforce_permissions
        self._public_routes: set[int] = set()
        self._resources: dict[tuple[str, str], type[Any]] = {}
        self._resource_metadata: list[ResourceMetadata] = []
        self._apps: dict[str, AppConfig] = {}
        self._routes: dict[tuple[str, str], Route] = {}
        self._components: dict[tuple[str, str], ComponentService] = {}
        self.ui_prefixes = ["/"]
        self._ui_routes: list[BaseRoute | RouteContext] = []
        self._frozen = False
        app.dependency_overrides.setdefault(api_context_dependency, self.context_dependency("api"))
        if self.settings.principal_dependency is not None:
            app.dependency_overrides.setdefault(get_principal, self.settings.principal_dependency)
        original_lifespan = app.router.lifespan_context

        @asynccontextmanager
        async def lifespan(app: FastAPI) -> AsyncIterator[Any]:
            self.check()
            self._frozen = True
            async with AsyncExitStack() as stack:
                for plugin in self._features.values():
                    if callable(getattr(plugin, "lifespan", None)):
                        await stack.enter_async_context(plugin.lifespan(self))
                async with original_lifespan(app) as state:
                    self.check()
                    yield state

        app.router.lifespan_context = lifespan
        app.add_middleware(CsrfCookieMiddleware)
        app.add_middleware(LanguageMiddleware, prefixes=self.ui_prefixes, routes=self._ui_routes)
        if enforce_permissions:
            app.add_middleware(_RouteAuditMiddleware, runtime=self)
        self.mount_static(
            "/_static",
            namespace="builder",
            name="obox_static",
        )
        app.state.obox = self
        for config in app_configs:
            self.add_app(config)
        for feature in features:
            self.activate(feature)
        for config in tuple(self._apps.values()):
            factory = getattr(config, "_service_factory", None)
            if factory is not None and (feature := factory()) is not None:
                self.activate(feature)
        from obox.components.binding import bind_templates
        from obox.runtime.registration import mount_resource

        self.finish_apps()
        for config in self._apps.values():
            for target, options in config._resource_declarations:
                mount_resource(self, target, app=config, **options)
        bind_templates(self)
        if any(config.routes or config._registered_resources for config in self._apps.values()):
            from obox.web.navigation import build_catalog

            self.include_router(build_catalog(self), ui=True, permission="site.view_home")
        self._configured = True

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
        for model in self._resources.values():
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
                        getattr(route.view, "title", None) or route.name,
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
        for dependency in iter_api_contexts(self.app.routes):
            for name in dependency.permissions:
                result.setdefault(name, Permission(name, name.rsplit(".", 1)[-1].title(), "api"))
        return MappingProxyType(result)

    def add_app(self, config: AppConfig) -> None:
        self.check_mutable()
        if hasattr(config, "views") or hasattr(config, "apis"):
            raise ImproperlyConfigured("Replace views and apis with AppConfig.register().")
        config = copy(config)
        config._registered_resources = []
        if (
            not isinstance(config.label, str)
            or not re.fullmatch(r"[a-z][a-z0-9_]*", config.label)
            or config.label in LANGUAGES
        ):
            raise ImproperlyConfigured("Application labels must be lowercase identifiers.")
        tab_bar_color = getattr(config, "tab_bar_color", "#f3f4f6")
        if not re.fullmatch(r"#[\da-fA-F]{6}", tab_bar_color):
            raise ImproperlyConfigured("AppConfig.tab_bar_color must be a six-digit hex color.")
        if any(not isinstance(router, APIRouter) for router in getattr(config, "routers", ())):
            raise ImproperlyConfigured("AppConfig.routers must contain APIRouter instances.")
        validate_app_prefix(getattr(config, "api_prefix", None), "api_prefix")
        if config.label in self._apps or any(c.name == config.name for c in self._apps.values()):
            raise ImproperlyConfigured(f"Application {config.label!r} is already installed.")
        self._apps[config.label] = config

    def finish_apps(self) -> None:
        from obox.components.api import build_component_api
        from obox.web.ui import create_templates

        paths = [config.ui_path() for config in self._apps.values()]
        if any(path.split("/")[1] in LANGUAGES for path in paths):
            raise ImproperlyConfigured("Application UI paths must not use language prefixes.")
        if any(
            path == self.settings.api_prefix or path.startswith(self.settings.api_prefix + "/")
            for path in paths
        ):
            raise ImproperlyConfigured("Application UI paths must not overlap the API prefix.")
        if any(
            right == left or right.startswith(left + "/")
            for left, right in pairwise(sorted(paths, key=lambda path: path.split("/")))
        ):
            raise ImproperlyConfigured("Application UI prefixes must not overlap.")
        self.templates = create_templates(self.settings, tuple(self._apps.values()))
        for config in self._apps.values():
            components = getattr(config, "components", ())
            routers = getattr(config, "routers", ())
            api_prefix = getattr(config, "api_prefix", None)
            for declaration in components:
                service = ComponentService.bind(self, declaration, app_label=config.label)
                key = config.label, service.name
                if key in self._components:
                    raise ImproperlyConfigured(
                        "Component names must be unique within an application."
                    )
                self._components[key] = service
            if components:
                self.include_router(
                    build_component_api(self, config.label),
                    permission=f"{config.label}.components.access",
                )
            for router in routers:
                self.include_router(
                    router,
                    prefix=config.api_path(self.settings),
                    app_api=api_prefix is not None,
                )
            if config.has_directory("static"):
                route = Mount(
                    config.ui_path() + "/_static",
                    app=StaticFiles(packages=[(config.name, "static")]),
                    name=f"obox_{config.label}_static",
                )
                self.app.routes.append(route)
                self._public_routes.add(id(route))
                self._ui_routes.append(route)
            self.add_ui_prefix(config.ui_path())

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

    def check_mutable(self) -> None:
        if self._frozen or self.app.middleware_stack is not None:
            raise ImproperlyConfigured("Registration is frozen after application startup.")

    def activate(self, plugin: Any) -> None:
        self.check_mutable()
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
        self.check_mutable()
        if not isinstance(prefix, str):
            raise ImproperlyConfigured("UI prefixes must be nonempty absolute URL paths.")
        prefix = prefix.rstrip("/") or "/"
        if not prefix.startswith("/") or any(char in prefix for char in "{}?#"):
            raise ImproperlyConfigured("UI prefixes must be nonempty absolute URL paths.")
        if prefix not in self.ui_prefixes:
            self.ui_prefixes.append(prefix)

    def mount_static(self, path: str, *, namespace: str, name: str) -> None:
        self.check_mutable()
        route = AssetMount(path, namespace=namespace, name=name, root=self.settings.static_root)
        self.app.routes.append(route)
        self._public_routes.add(id(route))
        self._ui_routes.append(route)

    def include_router(
        self,
        router: APIRouter,
        *,
        ui: bool = False,
        prefix: str = "",
        permission: str | None = None,
        app_api: bool = False,
    ) -> None:
        self.check_mutable()
        dependencies = [Depends(_mark_app_api)] if app_api else []
        if self._enforce_permissions and permission:
            dependencies.append(Depends(_RoutePermission(permission, ui, csrf=False)))
        self.app.include_router(router, prefix=prefix, dependencies=dependencies or None)
        self.app.openapi_schema = None
        if ui:
            owned = {id(r.original_route) for r in iter_route_contexts(router.routes)}
            self._ui_routes.extend(
                r for r in iter_route_contexts(self.app.routes) if id(r.original_route) in owned
            )

    def _audit_routes(self) -> None:
        routes = list(iter_route_contexts(self.app.routes))
        from obox.api import _ModelRoute, check_route_conflicts

        check_route_conflicts(routes)

        def generated(route: RouteContext) -> bool:
            return isinstance(route.original_route, _ModelRoute) or (route.name or "").startswith(
                ("obox:api:", "obox:views:")
            )

        for i, route in enumerate(routes):
            if id(route.original_route) in self._public_routes:
                continue
            methods = route.methods or set()
            policies = tuple(iter_api_contexts((route,)))
            if any(policy.public for policy in policies) and methods - READ_METHODS:
                raise ImproperlyConfigured("PUBLIC is only supported on GET and HEAD routes.")
            if not methods or not any(
                policy.public or policy.permissions or getattr(policy, "authenticated", False)
                for policy in policies
            ):
                raise ImproperlyConfigured(
                    f"Missing route permission: {', '.join(sorted(methods))} {route.path}."
                )
            if not route.path:
                continue
            dynamic = "{" in route.path
            target = re.sub(
                r"\{[^}:]+(?::([^}]+))?\}",
                lambda match: {
                    "uuid": "01234567-89ab-4def-8123-0123456789ab",
                    "float": "1.0",
                }.get(match[1], "1"),
                route.path,
            )
            for previous in routes[:i]:
                if not (generated(route) or generated(previous)):
                    continue
                if dynamic and "{" not in (previous.path or ""):
                    continue
                if any(
                    previous.matches({"type": "http", "path": target, "method": method})[0]
                    is Match.FULL
                    for method in methods
                ):
                    raise ImproperlyConfigured(
                        f"Route is shadowed: {route.path} by {previous.path}."
                    )

    def check(self) -> None:
        from jinja2 import TemplateNotFound

        from obox.api import check_route_conflicts

        if not self._configured:
            raise ImproperlyConfigured("Application setup failed.")
        if self._enforce_permissions:
            self._audit_routes()
        else:
            check_route_conflicts(iter_route_contexts(self.app.routes), generated_only=True)

        names = {
            name
            for route in self._routes.values()
            if isinstance((name := getattr(route.view, "template_name", None)), str)
        }
        names.update(name for service in self._components.values() if (name := service.template))
        for name in sorted(names):
            try:
                self.templates.env.get_template(name)
            except TemplateNotFound as exc:
                raise ImproperlyConfigured(f"Missing template: {name}") from exc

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
