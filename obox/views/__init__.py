from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Literal

from markupsafe import Markup

from obox.db import Base
from obox.db.types import FieldName
from obox.resource import ModelResource
from obox.resource.context import ResourceContext
from obox.schema import Schema
from obox.widgets import Widget

Html = Markup


@dataclass(frozen=True, slots=True)
class Slot:
    expression: Any = None
    function: Callable[..., Any] | None = None
    name: str = ""
    label: str = ""
    sql: bool = False
    filterable: bool = False
    sortable: bool = False
    groupable: bool = False


class SlotDecorator:
    def field(self, *, name: str = "", label: str = "") -> Callable[[Callable[..., Any]], Slot]:
        def declare(function: Callable[..., Any]) -> Slot:
            return Slot(function=function, name=name, label=label)

        return declare

    def sql(
        self,
        *,
        name: str = "",
        label: str = "",
        filterable: bool = False,
        sortable: bool = False,
        groupable: bool = False,
    ) -> Callable[[Callable[..., Any]], Slot]:
        def declare(function: Callable[..., Any]) -> Slot:
            return Slot(None, function, name, label, True, filterable, sortable, groupable)

        return declare


slot = SlotDecorator()


def computed(expression: Any, *, label: str = "") -> Slot:
    return Slot(
        expression=expression, label=label, sql=True, filterable=True, sortable=True, groupable=True
    )


@dataclass(frozen=True, slots=True)
class Action:
    method: str
    permission: str
    path: str | None


class Actions:
    def declare(
        self,
        method: str,
        permission: str,
        path: str | None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorate(function: Callable[..., Any]) -> Callable[..., Any]:
            setattr(function, "__obox_action__", Action(method, permission, path))  # noqa: B010
            return function

        return decorate

    def get(self, *, permission: str, path: str | None = None) -> Any:
        return self.declare("GET", permission, path)

    def post(self, *, permission: str, path: str | None = None) -> Any:
        return self.declare("POST", permission, path)

    def patch(self, *, permission: str, path: str | None = None) -> Any:
        return self.declare("PATCH", permission, path)

    def delete(self, *, permission: str, path: str | None = None) -> Any:
        return self.declare("DELETE", permission, path)


action = Actions()


class IndexView:
    title: ClassVar[str] = "Obox"
    template: ClassVar[str] = "obox/index.html"


class AppPage:
    provider: ClassVar[str]


class HomeView:
    title: ClassVar[str] = ""
    template: ClassVar[str] = "obox/home.html"


class GridView[T: Base]:
    name: ClassVar[str] = ""
    title: ClassVar[str] = ""
    fields: ClassVar[Sequence[FieldName]] = []
    where: ClassVar[dict[str, Any] | None] = None
    pin_left: ClassVar[Sequence[FieldName]] = []
    sort: ClassVar[Sequence[FieldName]] = []
    group: ClassVar[Sequence[FieldName]] = []
    summaries: ClassVar[dict[str, str]] = {}
    scripts: ClassVar[list[str]] = []
    styles: ClassVar[list[str]] = []
    template: ClassVar[str] = "obox/grid.html"


class FormView[T: Base | Schema]:
    action: ClassVar[Literal["create", "update", "delete"]] = "create"
    fields: ClassVar[Sequence[FieldName]] = []
    widgets: ClassVar[dict[str, Widget]] = {}
    template: ClassVar[str] = "obox/form.html"
    schema: type[T]
    success_url: ClassVar[str]


class ModelView[T: Base]:
    name: ClassVar[str] = ""
    resource: type[ModelResource[T]]
    views: ClassVar[Sequence[str | type[GridView[Any]] | type[FormView[Any]]]] = []
    apis: ClassVar[Sequence[str]] = []
    public_views: ClassVar[Sequence[str | type[GridView[Any]] | type[FormView[Any]]]] = []
    public_apis: ClassVar[Sequence[str]] = []
    form_widgets: ClassVar[dict[str, Widget]] = {}
    scripts: ClassVar[list[str]] = []
    styles: ClassVar[list[str]] = []

    def __init__(self, ctx: ResourceContext):
        self.ctx = ctx
        self.session = ctx.session


__all__ = [
    "AppPage",
    "FormView",
    "GridView",
    "HomeView",
    "Html",
    "IndexView",
    "ModelView",
    "action",
    "computed",
    "slot",
]
