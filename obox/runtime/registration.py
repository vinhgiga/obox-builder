"""Mount model adapters in FastAPI."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, TypeVar

import sqlalchemy as sa
from sqlalchemy.orm import Mapper

from obox.api import ModelApi
from obox.core.exceptions import ImproperlyConfigured
from obox.resources import ModelResource
from obox.runtime.metadata import ResourceMetadata, metadata_router
from obox.views.generic import ModelViewSet
from obox.web.dependencies import permission_names

if TYPE_CHECKING:
    from obox.apps import AppConfig
    from obox.runtime.runtime import _Runtime

T = TypeVar("T")


def mount_resource(
    runtime: _Runtime,
    target: type[Any],
    *,
    slug: str | None = None,
    api: type[ModelApi[T]] | None = ModelApi,
    views: type[ModelViewSet[T]] | None = ModelViewSet,
    app: AppConfig | None = None,
) -> None:
    runtime.check_mutable()
    if api is None and views is None:
        raise ImproperlyConfigured("Choose at least one resource adapter.")
    target = _resource_class(target)
    if api is not None and (not isinstance(api, type) or not issubclass(api, ModelApi)):
        raise ImproperlyConfigured("Use a ModelApi subclass.")
    if views is not None and (not isinstance(views, type) or not issubclass(views, ModelViewSet)):
        raise ImproperlyConfigured("Use a ModelViewSet subclass.")
    resource = target()
    model = resource.model
    auth_model = getattr(getattr(runtime.auth, "backend", None), "user_model", None)
    if model is auth_model or model.__module__ == "obox.contrib.auth.models":
        raise ImproperlyConfigured("Authentication models use the dedicated account routes.")
    slug = slug or getattr(views, "slug", None) or getattr(api, "slug", None)
    resource_slug = _slug(slug or _model_slug(model.__name__))
    service = app.label if app else "admin"
    resource_name = resource_slug.replace("-", "_")
    identity = service, resource_name
    permission_prefix = f"{service}.{resource_name}"
    if identity in runtime._resources:
        raise ImproperlyConfigured(f"Resource {permission_prefix!r} is already registered.")
    ui = api_router = None
    if views is not None:
        view_path = (app.ui_path() if app else "/admin") + "/" + resource_slug
        ui = views.build_router(view_path, resource, permission_prefix=permission_prefix)
    if api is not None:
        base = app.api_path(runtime.settings) if app else runtime.settings.api_prefix + "/admin"
        api_router = api().build_resource_router(
            f"{base}/{resource_slug}", resource, permission_prefix=permission_prefix
        )

    if ui is not None:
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
    if api_router is not None:
        runtime.include_router(
            api_router,
            app_api=app is not None and getattr(app, "api_prefix", None) is not None,
        )
        # Custom dependencies can further restrict listing outside the shared permission policy.
        if (
            api is not None
            and (api.actions is None or "list" in api.actions)
            and api.principal_dependency is None
            and not api.dependencies
        ):
            policy = api.permissions.get("list", f"{permission_prefix}.list")
            permissions = permission_names(policy, allow_public=True)
            if not runtime._resource_metadata:
                runtime.include_router(
                    metadata_router(runtime.settings.api_prefix, runtime._resource_metadata)
                )
            runtime._resource_metadata.append(
                ResourceMetadata(api_router.prefix, resource, permissions)
            )
    runtime._resources[identity] = model


def _resource_class(target: type[Any]) -> type[ModelResource[Any]]:
    if isinstance(target, type) and issubclass(target, ModelResource):
        return target
    mapper = sa.inspect(target, raiseerr=False) if isinstance(target, type) else None
    if isinstance(mapper, Mapper):
        return type(f"{target.__name__}Resource", (ModelResource,), {"model": target})
    raise ImproperlyConfigured("Register a mapped model or ModelResource subclass.")


def _slug(name: str) -> str:
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]*", name):
        raise ImproperlyConfigured("Use a resource slug starting with a lowercase letter.")
    return name


def _model_slug(name: str) -> str:
    words = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", words).lower()
