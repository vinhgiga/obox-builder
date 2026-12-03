"""Mount view pages and their explicitly declared components."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends
from fastapi.routing import iter_route_contexts

from obox.components.ui import build_component_ui
from obox.components.views import ComponentView
from obox.core.exceptions import ImproperlyConfigured
from obox.routes import Route
from obox.web.dependencies import permission_required

if TYPE_CHECKING:
    from obox.runtime.runtime import _Runtime


def bind_templates(runtime: _Runtime) -> None:
    for label, config in runtime.apps.items():
        router = APIRouter()
        used = {}
        for declaration in config.routes:
            if not isinstance(declaration, Route):
                continue
            name = declaration.name
            key = label, name
            if key in runtime._routes:
                raise ImproperlyConfigured(f"Route {label}.{name} is already registered.")
            permission = declaration.permission
            page = replace(declaration, path=config._ui_prefix + declaration.path)
            view = page.view
            initkwargs = {}
            if issubclass(view, ComponentView):
                components = []
                for component in dict.fromkeys(view.component_names):
                    service = runtime.components.get((label, component))
                    if service is None:
                        raise ImproperlyConfigured(
                            f"Unknown component {component!r} on {label}.{name}."
                        )
                    components.append(service)
                    used[component] = service
                initkwargs["components"] = components
            elif getattr(view, "component_names", ()):
                raise ImproperlyConfigured(
                    f"Route {label}.{name} must use ComponentView to declare component_names."
                )
            runtime._routes[key] = page
            route_name = page.route_name(label)
            view.as_route(
                router,
                page.path,
                name=route_name,
                initkwargs=initkwargs,
                dependencies=[Depends(permission_required(permission, html=True))]
                if permission
                else [],
            )
            if permission is None:
                runtime._public_routes.update(
                    id(route.original_route)
                    for route in iter_route_contexts(router.routes)
                    if route.name == route_name
                )
        if router.routes:
            runtime.include_router(router, ui=True)
        services = [service for service in used.values() if service.query_model is not None]
        if services:
            runtime.include_router(
                build_component_ui(runtime, label, services),
                ui=True,
                prefix=config._ui_prefix,
            )
