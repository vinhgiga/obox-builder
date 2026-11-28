"""Mount template pages and their explicitly declared components."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends
from fastapi.routing import iter_route_contexts

from obox.components.ui import build_component_ui
from obox.core.exceptions import ImproperlyConfigured
from obox.routes import Route
from obox.views.generic import TemplateView
from obox.web.dependencies import permission_required

if TYPE_CHECKING:
    from obox.runtime.runtime import _Runtime


def bind_templates(runtime: _Runtime) -> None:
    for label, config in runtime.apps.items():
        router = APIRouter()
        used = {}
        for declaration in config.routes:
            if not isinstance(declaration, Route):
                raise ImproperlyConfigured("AppConfig.routes must contain Route instances.")
            name = declaration.name
            key = label, name
            if key in runtime._routes:
                raise ImproperlyConfigured(f"Route {label}.{name} is already registered.")
            permission = declaration.permission
            page = replace(
                declaration,
                path=config.ui_path() + declaration.path,
                title=declaration.title or name.replace("_", " ").title(),
            )
            components = []
            for component in dict.fromkeys(page.components):
                service = runtime.components.get((label, component))
                if service is None:
                    raise ImproperlyConfigured(
                        f"Unknown component {component!r} on {label}.{name}."
                    )
                components.append(service)
                used[component] = service
            runtime._routes[key] = page
            route_name = page.route_name(label)
            (page.view or TemplateView).as_route(
                router,
                page.path,
                name=route_name,
                initkwargs={
                    "template_name": page.template,
                    "title": page.title,
                    "components": components,
                },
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
                prefix=config.ui_path(),
            )
