from collections.abc import Mapping, Sequence
from typing import Any, ClassVar, Generic, NotRequired, TypedDict

from typing_extensions import TypeVar

from obox.core.async_utils import invoke
from obox.core.exceptions import ImproperlyConfigured, NotFound
from obox.core.principal import has_permission
from obox.db.identity import model_permission
from obox.db.query import field_kind, filter_operators
from obox.resources import ModelResource, WriteAction
from obox.views.generic.base import View

ModelT = TypeVar("ModelT", default=Any)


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
            "choices": spec.choices,
            "operators": (
                ["is_empty", "is_not_empty"]
                if "obox_files" in column.info
                else filter_operators(kind)
            ),
            "nullable": spec.nullable,
            "required": spec.required,
        }
    return options


class ModelPage(View, Generic[ModelT]):
    resource: type[ModelResource[ModelT]] | ModelResource[ModelT]
    fields: Sequence[str] | None = None
    permission_prefix: str | None = None
    route_names: ClassVar[Mapping[str, str]] = {}
    object: ModelT | None = None
    template_name_suffix = "detail"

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

    async def get_object(self) -> ModelT:
        if "pk" not in self.kwargs:
            raise NotFound("Record is unavailable.")
        return await self.bound_resource().get_object(
            self.kwargs["pk"], action=getattr(self, "action", "retrieve")
        )

    def get_context_data(self, **kwargs: Any) -> Any:
        kwargs.setdefault("object", self.object)
        return super().get_context_data(**kwargs)

    def get_template_names(self) -> list[str]:
        if self.template_name:
            return [self.template_name]
        suffix = self.template_name_suffix
        model: type[Any] = self.bound_resource().model
        return [f"{model.__tablename__}_{suffix}.html", f"obox/generic/{suffix}.html"]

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
        return has_permission(self.request.user, model_permission(model, operation))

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
