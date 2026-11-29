"""Group the HTML views generated for a ModelResource."""

from typing import Generic, TypeVar

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from obox.resources import ModelResource
from obox.views.generic._model import model_permission
from obox.views.generic.detail import DetailView, SingleObjectMixin
from obox.views.generic.edit import CreateView, DeleteView, UpdateView
from obox.views.generic.history import HistoryView
from obox.views.generic.list import GridView
from obox.web.dependencies import permission_required

ModelT = TypeVar("ModelT")


class _EditRedirectView(SingleObjectMixin[ModelT]):
    async def get(self, request: Request, **kwargs: object) -> RedirectResponse:
        await self.get_object()
        return RedirectResponse(
            self.reverse(self.route_names["update"], pk=str(self.kwargs["pk"])),
            status_code=307,
        )


class ModelViewSet(Generic[ModelT]):
    resource: type[ModelResource[ModelT]]
    slug: str | None = None
    list_view: type[GridView[ModelT]] | None = None
    detail_view: type[DetailView[ModelT]] | None = None
    create_view: type[CreateView[ModelT]] | None = None
    update_view: type[UpdateView[ModelT]] | None = None
    delete_view: type[DeleteView[ModelT]] | None = None
    history_view: type[HistoryView[ModelT]] | None = None

    @classmethod
    def build_router(
        cls,
        prefix: str,
        resource: ModelResource[ModelT],
        *,
        permission_prefix: str | None = None,
    ) -> APIRouter:
        resource.check_create()
        router = APIRouter(prefix=prefix, include_in_schema=False)
        routes = (
            ("list", "changelist", "", cls.list_view or GridView, "list"),
            ("create", "new", "/new", cls.create_view or CreateView, "create"),
            (
                "detail",
                "detail",
                "/{pk}",
                cls.detail_view or _EditRedirectView,
                "read" if cls.detail_view else "update",
            ),
            ("update", "edit", "/{pk}/edit", cls.update_view or UpdateView, "update"),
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
        for role, _, path, view, operation in routes:
            permission = (
                f"{permission_prefix}.{operation}"
                if permission_prefix is not None
                else model_permission(
                    resource.model,
                    {
                        "list": "view",
                        "read": "view",
                        "create": "add",
                        "update": "change",
                        "delete": "delete",
                    }[operation],
                )
            )
            permissions = [permission]
            if role == "history":
                permissions.append("activity.access_history")
            view.as_route(
                router,
                path,
                name=names[role],
                initkwargs={
                    "resource": resource,
                    "route_names": names,
                    "permission_prefix": permission_prefix,
                },
                dependencies=[
                    Depends(permission_required(name, html=True)) for name in permissions
                ],
            )
        return router
