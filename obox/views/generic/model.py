"""Compose the HTML routes for a resource namespace."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from obox.core.exceptions import ImproperlyConfigured
from obox.resources import ModelResource, _ResourceView
from obox.views.generic._model import ModelPage
from obox.views.generic.base import View, _ViewLink
from obox.views.generic.detail import DetailView
from obox.views.generic.edit import CreateView, DeleteView, FormView, UpdateView
from obox.views.generic.list import GridView
from obox.web.dependencies import permission_required


class _EditRedirectView(ModelPage[Any]):
    async def get(self, request: Request, **kwargs: object) -> RedirectResponse:
        await self.get_object()
        return RedirectResponse(
            self.reverse(self.route_names["update"], pk=str(self.kwargs["pk"])),
            status_code=307,
        )


class ModelView:
    name: str
    views: Sequence[type[View] | _ResourceView] = ()


def _view_name(view: type[View]) -> str:
    name = view.name
    if name is None:
        name = re.sub(
            r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", view.__name__
        ).lower()
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise ImproperlyConfigured("Saved view names must be lowercase identifiers.")
    return name


def _build_view_router(
    prefix: str, views: Sequence[type[View] | _ResourceView], *, permission_prefix: str
) -> APIRouter:
    from obox.contrib.activity.views import HISTORY_PERMISSION, HistoryView

    defaults = [view for view in views if isinstance(view, _ResourceView)]
    if len(defaults) > 1:
        raise ImproperlyConfigured("Declare one ModelResource.as_view() per ModelView.")
    resource = defaults[0].resource() if defaults else None
    standard: dict[str, type[View]] = {}
    saved: dict[str, type[View]] = {}
    for view in views:
        if isinstance(view, _ResourceView):
            continue
        if not isinstance(view, type) or not issubclass(view, View):
            raise ImproperlyConfigured("Use View classes or ModelResource.as_view().")
        role = next(
            (
                role
                for role, base in (
                    ("list", GridView),
                    ("create", CreateView),
                    ("detail", DetailView),
                    ("update", UpdateView),
                    ("delete", DeleteView),
                    ("history", HistoryView),
                )
                if issubclass(view, base)
            ),
            None,
        )
        if role and role not in standard:
            standard[role] = view
            continue
        if role not in {None, "list", "create"}:
            raise ImproperlyConfigured(f"Multiple views are declared for {role!r}.")
        name = _view_name(view)
        if name in saved:
            raise ImproperlyConfigured(f"Saved view {name!r} is already declared.")
        saved[name] = view

    if resource is not None:
        for role, view in (
            ("list", GridView),
            ("create", CreateView),
            ("update", UpdateView),
            ("delete", DeleteView),
            ("history", HistoryView),
        ):
            standard.setdefault(role, view)
        standard.setdefault("detail", _EditRedirectView)
    if "list" in standard and (name := _view_name(standard["list"])) in saved:
        raise ImproperlyConfigured(f"Saved view {name!r} is already declared.")

    routes = [
        (
            f"saved:{name}",
            f"saved:{name}",
            f"/-/views/{name}",
            view,
            "create" if issubclass(view, FormView) else "list",
        )
        for name, view in saved.items()
    ]
    routes.extend(
        (role, suffix, path, standard[role], operation)
        for role, suffix, path, operation in (
            ("list", "changelist", "", "list"),
            ("create", "new", "/new", "create"),
            ("update", "edit", "/{pk}/edit", "update"),
            ("delete", "delete", "/{pk}/delete", "delete"),
            ("history", "history", "/{pk}/history", "read"),
            (
                "detail",
                "detail",
                "/{pk}",
                "update" if standard.get("detail") is _EditRedirectView else "read",
            ),
        )
        if role in standard
    )
    names = {role: f"obox:views:{prefix}:{suffix}" for role, suffix, *_ in routes}
    if "detail" in standard and standard["detail"] is not _EditRedirectView:
        names["read_detail"] = names["detail"]
    links = {
        role: _ViewLink(
            names[role],
            view.title
            or (_view_name(view) if role == "list" else role[6:]).replace("_", " ").capitalize(),
            f"{permission_prefix}.{operation}",
        )
        for role, _, _, view, operation in routes
        if role == "list" or role.startswith("saved:")
    }
    saved_links = tuple(
        links[role] for role in ("list", *(f"saved:{name}" for name in saved)) if role in links
    )

    router = APIRouter(prefix=prefix, include_in_schema=False)
    for role, _, path, view, operation in routes:
        permissions = [f"{permission_prefix}.{operation}"]
        if role == "history":
            permissions.append(HISTORY_PERMISSION)
        options: dict[str, Any] = {}
        if issubclass(view, ModelPage):
            options.update(
                permission_prefix=permission_prefix,
                route_names={**names, "create": names[role]}
                if role.startswith("saved:") and issubclass(view, CreateView)
                else names,
            )
            definition = getattr(view, "resource", None)
            if resource is not None:
                options["resource"] = definition = resource
            if issubclass(view, CreateView):
                if isinstance(definition, type) and issubclass(definition, ModelResource):
                    definition = definition()
                if isinstance(definition, ModelResource):
                    definition.check_create()
        if role in links:
            options.update(_saved_view_links=saved_links, _active_view_route=names[role])
        view.as_route(
            router,
            path,
            name=names[role],
            initkwargs=options,
            dependencies=[Depends(permission_required(name, html=True)) for name in permissions],
        )
    return router
