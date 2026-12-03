"""Group the HTML views generated for a ModelResource."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from obox.core.exceptions import ImproperlyConfigured
from obox.db.identity import model_permission
from obox.resources import ModelResource
from obox.views.generic._model import ModelPage
from obox.views.generic.base import View, _ViewLink
from obox.views.generic.detail import DetailView
from obox.views.generic.edit import CreateView, DeleteView, FormView, UpdateView
from obox.views.generic.list import GridView
from obox.web.dependencies import permission_required

ModelT = TypeVar("ModelT")


if TYPE_CHECKING:
    from obox.contrib.activity.views import HistoryView


class _EditRedirectView(ModelPage[ModelT]):
    async def get(self, request: Request, **kwargs: object) -> RedirectResponse:
        await self.get_object()
        return RedirectResponse(
            self.reverse(self.route_names["update"], pk=str(self.kwargs["pk"])),
            status_code=307,
        )


class ModelView(Generic[ModelT]):
    resource: type[ModelResource[ModelT]]
    name: str | None = None
    saved_views: Sequence[type[GridView[ModelT]] | type[FormView]] = ()
    detail_view: type[DetailView[ModelT]] | None = None
    create_view: type[CreateView[ModelT]] | None = None
    update_view: type[UpdateView[ModelT]] | None = None
    delete_view: type[DeleteView[ModelT]] | None = None
    history_view: type[HistoryView[ModelT]] | None = None
    form_view: type[CreateView[ModelT] | UpdateView[ModelT]] | None = None

    @classmethod
    def build_router(
        cls,
        prefix: str,
        resource: ModelResource[ModelT],
        *,
        permission_prefix: str | None = None,
    ) -> APIRouter:
        from obox.contrib.activity.views import HISTORY_PERMISSION, HistoryView

        resource.check_create()
        router = APIRouter(prefix=prefix, include_in_schema=False)

        def permission_for(action: str) -> str:
            if permission_prefix is not None:
                return f"{permission_prefix}.{action}"
            return model_permission(resource.model, action)

        declarations: object = cls.saved_views
        if not isinstance(declarations, Sequence) or isinstance(declarations, str | bytes):
            raise ImproperlyConfigured("ModelView.saved_views must be a sequence of view classes.")
        views: list[type[View]] = list(cls.saved_views)
        for view in views:
            if (
                not isinstance(view, type)
                or not issubclass(view, (GridView, FormView))
                or issubclass(view, (UpdateView, DeleteView))
            ):
                raise ImproperlyConfigured("Use GridView or form classes in ModelView.saved_views.")
        default_view = next((view for view in views if issubclass(view, GridView)), GridView)
        if default_view not in views:
            views.insert(0, default_view)

        saved_routes: list[tuple[str, str, str, type[View], str]] = []
        links: dict[str, _ViewLink] = {}
        seen: set[str] = set()
        for view in views:
            name = view.name
            if name is None:
                name = re.sub(
                    r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", view.__name__
                ).lower()
            if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", name):
                raise ImproperlyConfigured("Saved view names must be lowercase identifiers.")
            if name in seen:
                raise ImproperlyConfigured(f"Saved view {name!r} is already declared.")
            seen.add(name)
            action = "list" if issubclass(view, GridView) else "create"
            if view is default_view:
                role, suffix, path = "list", "changelist", ""
            else:
                role = suffix = f"saved:{name}"
                path = f"/-/views/{name}"
            saved_routes.append((role, suffix, path, view, action))
            links[role] = _ViewLink(
                f"obox:views:{prefix}:{suffix}",
                view.title or name.replace("_", " ").capitalize(),
                permission_for(action),
            )

        routes = (
            *saved_routes,
            ("create", "new", "/new", cls.create_view or cls.form_view or CreateView, "create"),
            (
                "detail",
                "detail",
                "/{pk}",
                cls.detail_view or _EditRedirectView,
                "read" if cls.detail_view else "update",
            ),
            (
                "update",
                "edit",
                "/{pk}/edit",
                cls.update_view or cls.form_view or UpdateView,
                "update",
            ),
            ("delete", "delete", "/{pk}/delete", cls.delete_view or DeleteView, "delete"),
            (
                "history",
                "history",
                "/{pk}/history",
                cls.history_view or HistoryView,
                "read",
            ),
        )
        names = {role: f"obox:views:{prefix}:{name}" for role, name, *_ in routes}
        if cls.detail_view is not None:
            names["read_detail"] = names["detail"]
        saved_links = tuple(links.values())
        for role, _, path, view, operation in routes:
            permissions = [permission_for(operation)]
            if role == "history":
                permissions.append(HISTORY_PERMISSION)
            options: dict[str, Any] = {}
            if issubclass(view, ModelPage):
                options.update(
                    resource=resource,
                    route_names={**names, "create": names[role]}
                    if role in links and issubclass(view, CreateView)
                    else names,
                    permission_prefix=permission_prefix,
                )
            if role in {"create", "update"} and view is cls.form_view:
                options["action"] = operation
            if role in links:
                options.update(_saved_view_links=saved_links, _active_view_route=names[role])
            view.as_route(
                router,
                path,
                name=names[role],
                initkwargs=options,
                dependencies=[
                    Depends(permission_required(name, html=True)) for name in permissions
                ],
            )
        return router
