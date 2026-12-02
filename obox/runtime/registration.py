"""Mount model adapters in FastAPI."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from obox.api import ModelApi
from obox.core.exceptions import ImproperlyConfigured
from obox.resources import ModelResource
from obox.runtime.metadata import ResourceMetadata, metadata_router
from obox.views.generic import ModelView
from obox.web.dependencies import permission_names

if TYPE_CHECKING:
    from obox.apps import AppConfig
    from obox.runtime.runtime import _Runtime


def mount_resource(
    runtime: _Runtime,
    target: type[Any],
    *,
    slug: str | None = None,
    app: AppConfig | None = None,
) -> None:
    runtime.check_mutable()
    view_class: type[ModelView[Any]]
    if isinstance(target, type) and issubclass(target, ModelView):
        view_class = target
        resource_class = getattr(target, "resource", None)
        if not isinstance(resource_class, type) or not issubclass(resource_class, ModelResource):
            raise ImproperlyConfigured("Define a ModelResource class on the ModelView.")
        slug = slug or target.slug
    elif isinstance(target, type) and issubclass(target, ModelResource):
        resource_class = target
        view_class = ModelView
    else:
        raise ImproperlyConfigured("Register a ModelResource or ModelView subclass.")
    resource = resource_class()
    model = resource.model
    auth_model = getattr(getattr(runtime.auth, "backend", None), "user_model", None)
    if model is auth_model or model.__module__ == "obox.contrib.auth.models":
        raise ImproperlyConfigured("Authentication models use the dedicated account routes.")
    resource_slug = _slug(slug or _model_slug(model.__name__))
    service = app.label if app else "admin"
    resource_name = resource_slug.replace("-", "_")
    identity = service, resource_name
    permission_prefix = f"{service}.{resource_name}"
    if identity in runtime._resources:
        raise ImproperlyConfigured(f"Resource {permission_prefix!r} is already registered.")
    view_path = (app.ui_path() if app else "/admin") + "/" + resource_slug
    ui = view_class.build_router(view_path, resource, permission_prefix=permission_prefix)
    base = app.api_path(runtime.settings) if app else runtime.settings.api_prefix + "/admin"
    api: ModelApi[Any] = ModelApi()
    api_router = api.build_resource_router(
        f"{base}/{resource_slug}", resource, permission_prefix=permission_prefix
    )

    runtime.add_ui_prefix(ui.prefix)
    runtime.include_router(ui, ui=True)
    if app:
        app._registered_resources.append(
            {
                "label": model.__name__,
                "url": ui.prefix,
                "list_permission": f"{permission_prefix}.list",
                "create_permission": f"{permission_prefix}.create",
            }
        )
    runtime.include_router(
        api_router,
        app_api=app is not None and getattr(app, "api_prefix", None) is not None,
    )
    policy = api.permissions.get("list", f"{permission_prefix}.list")
    permissions = permission_names(policy, allow_public=True)
    if not runtime._resource_metadata:
        runtime.include_router(
            metadata_router(runtime.settings.api_prefix, runtime._resource_metadata)
        )
    runtime._resource_metadata.append(ResourceMetadata(api_router.prefix, resource, permissions))
    runtime._resources[identity] = model


def _slug(name: str) -> str:
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]*", name):
        raise ImproperlyConfigured("Use a resource slug starting with a lowercase letter.")
    return name


def _model_slug(name: str) -> str:
    words = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", words).lower()
