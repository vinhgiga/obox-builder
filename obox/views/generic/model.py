"""Compose model pages and native FastAPI actions."""

from collections.abc import AsyncIterator, Sequence
from typing import Annotated, Any, ClassVar

from fastapi import APIRouter, Depends, Request
from fastapi.routing import APIRoute, iter_route_contexts

from obox.core.exceptions import ImproperlyConfigured, PermissionDenied
from obox.core.principal import Identity
from obox.resources import ModelResource, ViewAction, _ResourceView
from obox.views.base import TemplateView, add_view
from obox.views.generic._model import ModelPageContext
from obox.views.generic.detail import DetailView
from obox.views.generic.edit import CreateView, DeleteView, FormView, UpdateView
from obox.views.generic.list import GridView
from obox.web.dependencies import _RoutePermission, api_context
from obox.web.identity import identify
from obox.web.routes import check_route_conflicts

_ROUTES: dict[ViewAction, tuple[type[TemplateView], str]] = {
    "list": (GridView, ""),
    "create": (CreateView, "/new"),
    "update": (UpdateView, "/{pk}/edit"),
    "delete": (DeleteView, "/{pk}/delete"),
    "read": (DetailView, "/{pk}"),
}
ModelRoute = type[TemplateView] | _ResourceView | APIRouter


class ModelView:
    name: str
    routes: ClassVar[Sequence[ModelRoute]] = []


def _include_actions(router: APIRouter, source: APIRouter, prefix: str) -> None:
    grants: dict[int, str] = {}
    for item in iter_route_contexts(source.routes):
        name = item.name or ""
        action = name.removeprefix(prefix + ".")
        if (
            not isinstance(item.original_route, APIRoute)
            or not action.isidentifier()
            or action in _ROUTES
        ):
            raise ImproperlyConfigured(f"Invalid custom action {name!r} in {prefix}.")
        grants[id(item.original_route)] = f"{prefix}.{action}"
    if not grants:
        return

    async def authorize(
        request: Request, principal: Annotated[Identity, Depends(identify)]
    ) -> AsyncIterator[None]:
        try:
            permission = grants.get(id(request.scope.get("route")))
            if permission is None:
                raise PermissionDenied("This operation is not permitted.")
            await _RoutePermission(permission, html=True)(request, principal)
            yield
        finally:
            await request.close()

    authorize.__dict__["obox_api_policy"] = api_context(
        permission=tuple(dict.fromkeys(grants.values()))
    )
    router.include_router(source, dependencies=[Depends(authorize, scope="function")])


def _build_view_router(
    prefix: str,
    routes: Sequence[ModelRoute],
    *,
    permission_prefix: str,
) -> APIRouter:
    selected: dict[ViewAction, type[TemplateView]] = {}
    resources: set[type[ModelResource[Any]]] = set()
    defaults = None
    custom = []
    for entry in routes:
        if isinstance(entry, APIRouter):
            custom.append(entry)
        elif isinstance(entry, _ResourceView):
            if defaults is not None:
                raise ImproperlyConfigured("Declare one ModelResource.as_view() per ModelView.")
            defaults = entry.actions
            resources.add(entry.resource)
        elif isinstance(entry, type) and issubclass(entry, TemplateView):
            action = next(
                (key for key, (cls, _) in _ROUTES.items() if issubclass(entry, cls)), None
            )
            if action is None or action in selected:
                raise ImproperlyConfigured(f"Invalid or duplicate model view {entry.__name__}.")
            selected[action] = entry
            if (
                issubclass(entry, (DetailView, FormView))
                and (resource := getattr(entry, "resource", None)) is not None
            ):
                if not isinstance(resource, type) or not issubclass(resource, ModelResource):
                    raise ImproperlyConfigured("Declare a ModelResource class on the view.")
                resources.add(resource)
        else:
            raise ImproperlyConfigured(
                "Use CRUD view classes, ModelResource.as_view() or APIRouter."
            )
    if defaults is not None:
        if selected.keys() - set(defaults):
            raise ImproperlyConfigured("Explicit views must use actions selected by as_view().")
        for action in defaults:
            selected.setdefault(action, _ROUTES[action][0])
    if len(resources) > 1 or (selected and not resources):
        raise ImproperlyConfigured("ModelView requires one shared ModelResource.")
    router = APIRouter(prefix=prefix)
    resource = next(iter(resources))() if resources else None
    names = {action: f"obox:views:{permission_prefix}.{action}" for action in selected}

    page = ModelPageContext(resource, names, permission_prefix) if resource is not None else None

    def bind(request: Request) -> None:
        request.state.obox_model_page = page

    for action, (_, path) in _ROUTES.items():
        if action == "read":
            for source in custom:
                _include_actions(router, source, permission_prefix)
        if resource is None or (view := selected.get(action)) is None:
            continue
        if issubclass(view, GridView):
            view.validate(resource)
        elif issubclass(view, FormView):
            view.validate(resource, creating=action == "create")
        guard = _RoutePermission(f"{permission_prefix}.{action}", html=True, csrf=False)
        add_view(
            router, path, view, name=names[action], dependencies=[Depends(guard), Depends(bind)]
        )
    check_route_conflicts(iter_route_contexts(router.routes), kind="model view route")
    return router
