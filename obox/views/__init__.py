from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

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
    label: str
    name: str = ""
    function: Callable[..., Any] | None = None
    expression: Any = None


def field(name: str, *, label: str = "") -> Callable[[Callable[..., Any]], Slot]:
    return lambda function: Slot(label, name, function)


def computed(expression: Any, *, label: str = "") -> Slot:
    return Slot(label, expression=expression)


@dataclass(frozen=True, slots=True)
class Action:
    method: str
    permission: str
    path: str | None


def action(*, permission: str, method: str = "POST", path: str | None = None) -> Any:
    def decorate(function: Callable[..., Any]) -> Callable[..., Any]:
        setattr(function, "__obox_action__", Action(method.upper(), permission, path))  # noqa: B010
        return function

    return decorate


class IndexView:
    title: ClassVar[str] = "Obox"
    template: ClassVar[str] = "obox/index.html"


class AppPage:
    provider: ClassVar[str]


class HomeView:
    title: ClassVar[str] = ""
    template: ClassVar[str] = "obox/home.html"


class PageView:
    schema: ClassVar[type[Schema] | None] = None
    template_name: ClassVar[str] = "obox/form.html"
    fields: ClassVar[Sequence[FieldName]] = []
    labels: ClassVar[dict[str, str]] = {}
    widgets: ClassVar[dict[str, Widget]] = {}


class GridView(PageView):
    name: ClassVar[str] = ""
    title: ClassVar[str] = ""
    template_name = "obox/grid.html"
    where: ClassVar[dict[str, Any] | None] = None
    pin_left: ClassVar[Sequence[FieldName]] = []
    sort: ClassVar[Sequence[FieldName]] = []
    group: ClassVar[Sequence[FieldName]] = []
    summaries: ClassVar[dict[str, str]] = {}
    scripts: ClassVar[list[str]] = []
    styles: ClassVar[list[str]] = []


class DetailView(PageView):
    template_name = "obox/detail.html"


class CreateView(PageView): ...


class UpdateView(PageView): ...


class DeleteView(PageView): ...


class FormView:
    name: ClassVar[str]
    template_name: ClassVar[str]
    schema: ClassVar[type[Schema]]
    success_url: ClassVar[str]


class ModelView[T: Base]:
    name: ClassVar[str] = ""
    resource: type[ModelResource[T]]
    views: ClassVar[Sequence[str | type[PageView]]] = []
    apis: ClassVar[Sequence[str]] = []
    public_views: ClassVar[Sequence[str | type[PageView]]] = []
    public_apis: ClassVar[Sequence[str]] = []
    read_schema: ClassVar[type[Schema] | None] = None
    create_schema: ClassVar[type[Schema] | None] = None
    update_schema: ClassVar[type[Schema] | None] = None
    labels: ClassVar[dict[str, str]] = {}
    widgets: ClassVar[dict[str, Widget]] = {}
    scripts: ClassVar[list[str]] = []
    styles: ClassVar[list[str]] = []

    def __init__(self, ctx: ResourceContext):
        self.ctx = ctx
        self.session = ctx.session


__all__ = [
    "AppPage",
    "CreateView",
    "DeleteView",
    "DetailView",
    "FormView",
    "GridView",
    "HomeView",
    "Html",
    "IndexView",
    "ModelView",
    "UpdateView",
    "action",
    "computed",
    "field",
]
