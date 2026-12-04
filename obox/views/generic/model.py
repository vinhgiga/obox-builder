"""HTML views for a model resource."""

from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, Depends, Request

from obox.core.exceptions import ImproperlyConfigured
from obox.resources import ModelResource, ViewAction
from obox.views.base import TemplateView, add_view
from obox.views.generic._model import ModelPageContext
from obox.views.generic.detail import DetailView
from obox.views.generic.edit import CreateView, DeleteView, FormView, UpdateView
from obox.views.generic.list import GridView
from obox.web.dependencies import _RoutePermission

_ROUTES: dict[ViewAction, tuple[type[TemplateView], str]] = {
    "list": (GridView, ""),
    "create": (CreateView, "/new"),
    "update": (UpdateView, "/{pk}/edit"),
    "delete": (DeleteView, "/{pk}/delete"),
    "read": (DetailView, "/{pk}"),
}


class ModelView:
    name: str
    resource: type[ModelResource[Any]]
    views: Sequence[type[TemplateView]] = []

    @classmethod
    def has_view(cls, base: type[TemplateView]) -> bool:
        return any(issubclass(view, base) for view in cls.views)

    @classmethod
    def as_router(cls, prefix: str, *, permission_prefix: str) -> APIRouter:
        if not isinstance(resource_type := getattr(cls, "resource", None), type) or not issubclass(
            resource_type, ModelResource
        ):
            raise ImproperlyConfigured("ModelView requires one shared ModelResource.")
        resource = resource_type()
        selected: dict[ViewAction, type[TemplateView]] = {}
        for declaration in cls.views:
            action = next(
                (
                    key
                    for key, (base, _) in _ROUTES.items()
                    if isinstance(declaration, type) and issubclass(declaration, base)
                ),
                None,
            )
            if action is None or action in selected:
                raise ImproperlyConfigured(f"Invalid or duplicate model view {declaration!r}.")
            selected[action] = declaration
        names = {action: f"obox:views:{permission_prefix}.{action}" for action in selected}
        page = ModelPageContext(resource, names, permission_prefix)
        router = APIRouter(prefix=prefix)

        def bind(request: Request) -> None:
            request.state.obox_model_page = page

        for action, (_, path) in _ROUTES.items():
            if (view := selected.get(action)) is None:
                continue
            if issubclass(view, GridView):
                view.validate(resource)
            elif issubclass(view, FormView):
                view.validate(resource, creating=action == "create")
            guard = _RoutePermission(f"{permission_prefix}.{action}", html=True, csrf=False)
            add_view(
                router, path, view, name=names[action], dependencies=[Depends(guard), Depends(bind)]
            )
        return router
