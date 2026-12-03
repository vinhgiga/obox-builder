"""Mount model adapters in FastAPI."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from sqlalchemy import inspect
from sqlalchemy.orm import Mapper

from obox.api import ModelApi
from obox.core.exceptions import ImproperlyConfigured
from obox.resources import ModelResource
from obox.views.generic import ModelView

if TYPE_CHECKING:
    from obox.apps import AppConfig
    from obox.runtime.runtime import _Runtime


def mount_resource(runtime: _Runtime, target: object, *, app: AppConfig | None = None) -> None:
    runtime.check_mutable()
    view_class: type[ModelView[Any]] = ModelView
    api_class: type[ModelApi[Any]] = ModelApi
    name: object = None
    if isinstance(target, type) and issubclass(target, ModelResource):
        resource_class = target
    elif isinstance(target, type) and issubclass(target, (ModelView, ModelApi)):
        declared = getattr(target, "resource", None)
        if not isinstance(declared, type) or not issubclass(declared, ModelResource):
            raise ImproperlyConfigured("Define a ModelResource class on the model adapter.")
        resource_class = declared
        name = target.name
        if issubclass(target, ModelView):
            view_class = target
        else:
            api_class = target
    elif isinstance(target, type) and isinstance(inspect(target, raiseerr=False), Mapper):
        resource_class = type(f"{target.__name__}Resource", (ModelResource,), {"model": target})
    else:
        raise ImproperlyConfigured(
            "Register a mapped SQLAlchemy model, ModelResource, ModelView or ModelApi."
        )

    resource = resource_class()
    model = resource.model
    auth_model = getattr(getattr(runtime.auth, "backend", None), "user_model", None)
    if model is auth_model or model.__module__ == "obox.contrib.auth.models":
        raise ImproperlyConfigured("Authentication models use the dedicated account routes.")
    if name is None:
        name = resource.name if resource.name is not None else _model_name(model)
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise ImproperlyConfigured("Resource names must be lowercase identifiers.")
    if app is None:
        app = max(
            (config for config in runtime.apps.values() if config._owns_model(model)),
            key=lambda config: len(config._package),
            default=None,
        )
    service = app._label if app else "admin"
    identity = service, name
    permission_prefix = f"{service}.{name}"
    if identity in runtime._resources:
        raise ImproperlyConfigured(f"Resource {permission_prefix!r} is already registered.")
    path = f"/{service}/{name}"
    ui = view_class.build_router(path, resource, permission_prefix=permission_prefix)
    api = api_class().build_resource_router(
        runtime.settings.api_prefix + path, resource, permission_prefix=permission_prefix
    )

    runtime.add_ui_prefix(ui.prefix)
    runtime.include_router(ui, ui=True)
    runtime.include_router(api)
    if app:
        app._registered_resources.append(
            {
                "label": model.__name__,
                "url": ui.prefix,
                "list_permission": f"{permission_prefix}.list",
                "create_permission": f"{permission_prefix}.create",
            }
        )
    runtime._resources[identity] = model


def _model_name(model: type[Any]) -> object:
    words = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", model.__name__)
    default = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", words).lower()
    return vars(model).get("__obox_name__", default)
