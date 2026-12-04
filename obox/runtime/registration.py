"""Mount model adapters in FastAPI."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from fastapi.routing import iter_route_contexts
from sqlalchemy import inspect
from sqlalchemy.orm import Mapper

from obox.api import ModelApi, _build_api_router
from obox.core.exceptions import ImproperlyConfigured
from obox.resources import ModelResource
from obox.views.generic.model import ModelRoute, ModelView, _build_view_router

if TYPE_CHECKING:
    from obox.apps import AppConfig
    from obox.runtime.runtime import _Runtime


def mount_resource(runtime: _Runtime, target: object, *, app: AppConfig | None = None) -> None:
    runtime.check_mutable()
    if not isinstance(target, type):
        raise ImproperlyConfigured(
            "Register a mapped SQLAlchemy model, ModelResource, ModelView or ModelApi."
        )

    views: Sequence[ModelRoute] | None = None
    api_class: type[ModelApi] | None = None
    resource: type[ModelResource[Any]] | None = None
    name: object
    kind = "Resource"
    if issubclass(target, ModelView):
        kind = "ModelView"
        name = getattr(target, "name", None)
        views = target.routes
        _check_sequence(views, "ModelView.routes")
    elif issubclass(target, ModelApi):
        kind = "ModelApi"
        name = getattr(target, "name", None)
        api_class = target
        resource = target.resource
    else:
        if issubclass(target, ModelResource):
            resource = target
        elif isinstance(inspect(target, raiseerr=False), Mapper):
            resource = type(f"{target.__name__}Resource", (ModelResource,), {"model": target})
        else:
            raise ImproperlyConfigured(
                "Register a mapped SQLAlchemy model, ModelResource, ModelView or ModelApi."
            )
        model = getattr(resource, "model", None)
        if not isinstance(model, type):
            raise ImproperlyConfigured("Define a mapped model on the ModelResource.")
        name = resource.name if resource.name is not None else _model_name(model)
        views = [resource.as_view()]

    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise ImproperlyConfigured(f"{kind} names are required and must be lowercase identifiers.")
    models = _resource_models(views)
    model = getattr(resource, "model", None)
    if isinstance(model, type):
        models.add(model)
    auth_model = getattr(getattr(runtime.auth, "backend", None), "user_model", None)
    if any(
        model is auth_model or model.__module__ == "obox.contrib.auth.models" for model in models
    ):
        raise ImproperlyConfigured("Authentication models use the dedicated account routes.")
    if app is None and models:
        app = max(
            (
                config
                for config in runtime.apps.values()
                if all(config._owns_model(model) for model in models)
            ),
            key=lambda config: len(config._package),
            default=None,
        )
    if issubclass(target, ModelView) and app is not None and app.name != app._label:
        raise ImproperlyConfigured("ModelView requires a lowercase AppConfig.name identifier.")
    service = app._label if app else "admin"
    permission_prefix = f"{service}.{name}"
    view_key = (service, name, "view")
    if views is not None and view_key in runtime._resources:
        raise ImproperlyConfigured(f"Resource {permission_prefix!r} is already registered.")
    path = f"/{service}/{name}"
    ui = (
        _build_view_router(path, views, permission_prefix=permission_prefix)
        if views is not None
        else None
    )
    api_prefix = runtime.settings.api_prefix + path
    if api_class is not None:
        api = api_class.as_router(api_prefix, permission_prefix=permission_prefix)
    elif resource is not None:
        api = _build_api_router(api_prefix, resource=resource, permission_prefix=permission_prefix)
    else:
        api = None
    if ui is not None:
        runtime.add_ui_prefix(ui.prefix)
        runtime.include_router(ui, ui=True)
        runtime._resources[view_key] = models
        paths = {route.path for route in iter_route_contexts(ui.routes)}
        if app is not None and path in paths:
            label = next(iter(models)).__name__ if len(models) == 1 else name
            app._registered_resources.append(
                {
                    "label": label,
                    "url": path,
                    "list_permission": f"{permission_prefix}.list",
                    "create_permission": f"{permission_prefix}.create"
                    if f"{path}/new" in paths
                    else "",
                }
            )
    if api is not None:
        runtime.include_router(api)
        runtime._resources.setdefault((service, name, "api"), set()).update(models)


def _check_sequence(entries: object, field: str) -> None:
    if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
        raise ImproperlyConfigured(f"{field} must be a sequence.")


def _resource_models(declarations: object) -> set[type[Any]]:
    if not isinstance(declarations, Sequence) or isinstance(declarations, (str, bytes)):
        return set()
    models = set()
    for declaration in declarations:
        resource = getattr(declaration, "resource", None)
        if isinstance(resource, ModelResource) or (
            isinstance(resource, type) and issubclass(resource, ModelResource)
        ):
            model = getattr(resource, "model", None)
            if isinstance(model, type):
                models.add(model)
    return models


def _model_name(model: type[Any]) -> object:
    words = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", model.__name__)
    default = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", words).lower()
    return vars(model).get("__obox_name__", default)
