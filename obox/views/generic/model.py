"""Group the HTML views generated for a ModelResource."""

from typing import Generic, TypeVar

from fastapi import APIRouter, Depends

from obox.resources import ModelResource
from obox.views.generic._model import model_permission
from obox.views.generic.detail import DetailView
from obox.views.generic.edit import CreateView, DeleteView, UpdateView
from obox.views.generic.list import GridView
from obox.web.dependencies import permission_required

ModelT = TypeVar("ModelT")


class ModelViewSet(Generic[ModelT]):
    resource: type[ModelResource[ModelT]]
    slug: str | None = None
    list_view: type[GridView[ModelT]] | None = None
    detail_view: type[DetailView[ModelT]] | None = None
    create_view: type[CreateView[ModelT]] | None = None
    update_view: type[UpdateView[ModelT]] | None = None
    delete_view: type[DeleteView[ModelT]] | None = None

    @classmethod
    def build_router(cls, prefix: str, resource: ModelResource[ModelT]) -> APIRouter:
        resource.check_create()
        router = APIRouter(prefix=prefix, include_in_schema=False)
        routes = (
            ("list", "changelist", "", cls.list_view or GridView, "view"),
            ("detail", "detail", "/{pk}/view", cls.detail_view or DetailView, "view"),
            ("create", "add", "/add", cls.create_view or CreateView, "add"),
            ("update", "change", "/{pk}/change", cls.update_view or UpdateView, "change"),
            ("delete", "delete", "/{pk}/delete", cls.delete_view or DeleteView, "delete"),
        )
        names = {role: f"obox:views:{prefix}:{name}" for role, name, *_ in routes}
        for role, _, path, view, operation in routes:
            view.as_route(
                router,
                path,
                name=names[role],
                initkwargs={"resource": resource, "route_names": names},
                dependencies=[
                    Depends(
                        permission_required(model_permission(resource.model, operation), html=True)
                    )
                ],
            )
        return router
