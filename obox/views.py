from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from .db import Model
    from .query import Aggregate
    from .ui import Inline, Link
import re
from collections.abc import Sequence
from dataclasses import dataclass


class ViewNode:
    """Components rendered via layout(self, ctx) or template_name."""

    template_name: str | None = None
    context: Any
    selection_name: str = "_selected"
    submit_label: str | None = None

    def layout(self, ctx: Any) -> Any:
        return None


def uses_layout(cls: type[ViewNode]) -> bool:
    for base in cls.__mro__:
        if base is ViewNode:
            break
        has_tpl = "template_name" in vars(base) and vars(base)["template_name"] is not None
        has_lay = "layout" in vars(base)
        if has_tpl and has_lay:
            raise ValueError(f"{base.__name__}: set either layout() or template_name, not both")
        if has_lay:
            return True
        if has_tpl:
            return False
    return False


class View(ViewNode):
    route_options: dict[str, Any]
    model: type[Model]
    get_queryset: Any
    action: str
    label: str | None = None
    labels: dict[str, str] = {}
    toolbar: type[ViewNode] | None = None
    fields: Sequence[str] | None = None
    filters: Sequence[str] = ()
    ordering: Sequence[str] = ()
    grouping: Sequence[str] = ()
    search: Sequence[str] = ()
    readonly_fields: Sequence[str] = ()
    inlines: Sequence[Inline] = ()
    row_actions: Sequence[Link] = ()
    summary: dict[str, Aggregate] = {}
    where: Any = None
    form_overrides: dict[str, Any] = {}
    date_field: str
    day_actions: Sequence[Link] = ()


class Page(View):
    action = "view"


class GridView(View):
    action = "list"


@dataclass(frozen=True)
class CalendarEvent:
    title: str
    subtitle: str = ""
    color: str = "blue"
    tag: str | None = None
    tag_color: str | None = None


class CalendarView(View):
    action = "calendar"
    modal = True
    event_limit = 3

    @staticmethod
    def event(obj: Any) -> CalendarEvent | None:
        return None


class DetailView(View):
    action = "read"


class CreateView(View):
    action = "create"


class UpdateView(View):
    action = "update"


class DeleteView(View):
    action = "delete"


class CrudView(View):
    save_options = True
    actions = ("list", "read", "create", "update", "delete")


class AppConfig:
    name: str | None = None
    tabs: Sequence[Tab] = ()


@dataclass
class Tab:
    title: str
    routes: list[str]


ACTIONS = {
    "list": "",
    "calendar": "/calendar",
    "read": "/{id}",
    "create": "/new",
    "update": "/{id}/edit",
    "delete": "/{id}/delete",
    "view": "",
}


@dataclass
class RouteSpec:
    path: str
    perm: object
    name: str
    methods: tuple[str, ...]
    action: str
    view: type[View] = View


def derive(app: str, source: str, action: str):
    if not re.fullmatch("[a-z][a-z0-9_]*", source):
        raise ValueError(source)
    base = f"{app}.{source}."
    methods = ("GET", "POST") if action in ("create", "update", "delete") else ("GET",)
    return RouteSpec(
        f"/{app}/{source}" + ACTIONS[action],
        base + ("list" if action == "calendar" else action),
        base + action,
        methods,
        action,
    )


def route(**opts: Any):
    if opts.keys() - {"path", "perm", "name"}:
        raise TypeError(opts)

    def register[V: View](view: type[V]) -> type[V]:
        for key in ("path", "name", "perm"):
            if hasattr(view, key):
                raise TypeError(f"Move {view.__name__}.{key} to @route({key}=...)")
        view.route_options = opts
        return view

    return register


def resolve(view: type[View], app: str):
    from .db import snake

    crud = issubclass(view, CrudView)
    source = (
        view.model.__source__
        if hasattr(view, "model")
        else snake(re.sub("(View|Page)$", "", view.__name__))
    )
    for action in view.actions if crud else [view.action]:
        spec = derive(getattr(view, "app", app), source, action)
        spec.view = view
        for key in view.route_options:
            value = view.route_options[key]
            if crud:
                if not isinstance(value, dict) or value.keys() - set(view.actions):
                    raise ValueError(f"{view}.{key}")
                value = cast("dict[str, Any]", value).get(action, getattr(spec, key))
            setattr(spec, key, value)
        yield spec
