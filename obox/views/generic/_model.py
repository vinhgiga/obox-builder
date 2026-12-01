from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, Generic, NotRequired, TypedDict

import sqlalchemy as sa
from typing_extensions import TypeVar

from obox.core.async_utils import invoke
from obox.core.exceptions import ImproperlyConfigured
from obox.core.principal import has_permission
from obox.db.identity import model_label
from obox.db.query import field_kind, filter_operators
from obox.resources import ModelResource, WriteAction
from obox.views.generic.base import TemplateResponseMixin, View

ModelT = TypeVar("ModelT", default=Any)
GRID_CONTEXT_PARAMS = {
    "_obox_grid_page": "page",
    "_obox_grid_q": "q",
    "_obox_grid_filter": "filter",
    "_obox_grid_ordering": "ordering",
    "_obox_grid_group": "group",
}
GRID_PAGE_SIZE_PARAM = "_obox_grid_page_size"


class Column(TypedDict):
    name: str
    label: str
    kind: str
    choices: list[str]
    operators: list[str]
    nullable: bool
    required: bool
    foreign_choices: NotRequired[list[tuple[str, str]]]


def field_options(resource: ModelResource[Any]) -> dict[str, Column]:
    options: dict[str, Column] = {}
    for name in resource.readable:
        spec = resource.specs[name]
        column = spec.column
        kind = field_kind(column)
        options[name] = {
            "name": name,
            "label": name.replace("_", " ").capitalize(),
            "kind": kind,
            "choices": list(column.type.enums) if isinstance(column.type, sa.Enum) else [],
            "operators": (
                ["is_empty", "is_not_empty"]
                if "obox_files" in column.info
                else filter_operators(kind)
            ),
            "nullable": bool(column.nullable),
            "required": spec.required,
        }
    return options


def model_permission(model: type[Any], operation: str) -> str:
    label, name = model_label(model)
    return f"{label}.{operation}_{name}"


class ModelContextMixin(View, Generic[ModelT]):
    resource: type[ModelResource[ModelT]] | ModelResource[ModelT]
    fields: Sequence[str] | None = None
    permission_prefix: str | None = None
    route_names: ClassVar[Mapping[str, str]] = {}

    def check(self) -> None:
        super().check()
        if isinstance(self.fields, str):
            raise ImproperlyConfigured("View fields must be a sequence of names.")
        resource = getattr(self, "resource", None)
        if isinstance(resource, type) and issubclass(resource, ModelResource):
            resource()
        elif not isinstance(resource, ModelResource):
            raise ImproperlyConfigured("Define a ModelResource.")

    def bound_resource(self) -> ModelResource[ModelT]:
        if isinstance(self.resource, type):
            self.resource = self.resource()
        if self.resource.session is not self.session:
            self.resource = self.resource.bind(self.session, self.principal)
        return self.resource

    def has_model_permission(self, model: type[Any], operation: str) -> bool:
        if self.permission_prefix is not None:
            action = {
                "view": "list",
                "read": "read",
                "add": "create",
                "change": "update",
                "delete": "delete",
            }.get(operation, operation)
            return has_permission(self.request.user, f"{self.permission_prefix}.{action}")
        return has_permission(
            self.request.user, model_permission(model, "view" if operation == "read" else operation)
        )

    def route_url(self, operation: str, **params: Any) -> str | None:
        if name := self.route_names.get(operation):
            return str(self.reverse(name, **params))
        return None

    async def write_url(
        self, action: WriteAction, resource: ModelResource[ModelT], obj: ModelT | None = None
    ) -> str | None:
        permission = {"create": "add", "update": "change", "delete": "delete"}[action]
        if (
            action not in self.route_names
            or not self.has_model_permission(resource.model, permission)
            or not await invoke(resource.can, action, obj, self.request.user)
        ):
            return None
        params = {"pk": str(getattr(obj, resource.lookup_name))} if obj is not None else {}
        return self.route_url(action, **params)


class ModelTemplateMixin(TemplateResponseMixin):
    def model_template_names(self, model: type[Any], template: str) -> list[str]:
        if self.template_name:
            return [self.template_name]
        return [f"{model.__tablename__}_{template}.html", f"obox/generic/{template}.html"]
