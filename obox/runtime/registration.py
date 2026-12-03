"""Mount model adapters in FastAPI."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from fastapi.routing import iter_route_contexts
from sqlalchemy import inspect
from sqlalchemy.orm import Mapper

from obox.api import BaseApi, ModelApi, _build_api_router
from obox.core.exceptions import ImproperlyConfigured
from obox.resources import ModelResource, _ResourceApi, _ResourceView
from obox.views.generic import ModelView, View
from obox.views.generic.model import _build_view_router

if TYPE_CHECKING:
    from obox.apps import AppConfig
    from obox.runtime.runtime import _Runtime


def mount_resource(runtime: _Runtime, target: object, *, app: AppConfig | None = None) -> None:
    runtime.check_mutable()
    if not isinstance(target, type):
        raise ImproperlyConfigured(
            "Register a mapped SQLAlchemy model, ModelResource, ModelView or ModelApi."
        )

    views: Sequence[type[View] | _ResourceView] | None = None
    apis: Sequence[type[BaseApi[Any]] | _ResourceApi] | None = None
    name: object
    kind = "Resource"
    if issubclass(target, ModelView):
        kind = "ModelView"
        name = getattr(target, "name", None)
        views = target.views
        _check_sequence(views, "ModelView.views")
    elif issubclass(target, ModelApi):
        kind = "ModelApi"
        name = getattr(target, "name", None)
        apis = target.apis
        _check_sequence(apis, "ModelApi.apis")
    else:
        if issubclass(target, ModelResource):
            resource_class = target
        elif isinstance(inspect(target, raiseerr=False), Mapper):
            resource_class = type(f"{target.__name__}Resource", (ModelResource,), {"model": target})
        else:
            raise ImproperlyConfigured(
                "Register a mapped SQLAlchemy model, ModelResource, ModelView or ModelApi."
            )
        model = getattr(resource_class, "model", None)
        if not isinstance(model, type):
            raise ImproperlyConfigured("Define a mapped model on the ModelResource.")
        name = resource_class.name if resource_class.name is not None else _model_name(model)
        views = [resource_class.as_view()]
        apis = [resource_class.as_api()]

    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise ImproperlyConfigured(f"{kind} names are required and must be lowercase identifiers.")
    models = _resource_models(views) | _resource_models(apis)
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
    service = app._label if app else "admin"
    permission_prefix = f"{service}.{name}"
    keys = [
        (service, name, kind)
        for kind, entries in (("view", views), ("api", apis))
        if entries is not None
    ]
    if any(key in runtime._resources for key in keys):
        raise ImproperlyConfigured(f"Resource {permission_prefix!r} is already registered.")
    path = f"/{service}/{name}"
    ui = (
        _build_view_router(path, views, permission_prefix=permission_prefix)
        if views is not None
        else None
    )
    api = (
        _build_api_router(
            runtime.settings.api_prefix + path, apis, permission_prefix=permission_prefix
        )
        if apis is not None
        else None
    )
    if ui is not None:
        runtime.add_ui_prefix(ui.prefix)
        runtime.include_router(ui, ui=True)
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
    runtime._resources.update(dict.fromkeys(keys, models))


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
