from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Self, cast

if TYPE_CHECKING:
    from .db import Model
    from .query import Aggregate
    from .ui import Inline, Link

from .theme import Color, Variant
from .ui import Button, Group


class ViewNode:
    """Components rendered via layout(self, ctx) or template_name."""

    template_name: str | None = None
    context: Any

    def layout(self, ctx: Any) -> Any:
        return None


class Form(ViewNode):
    """Declarative form rendered with field labels enabled by default."""


@dataclass(frozen=True)
class GridAction:
    name: str
    label: str
    handler: Callable[..., Any]
    perm: object = None
    form: type[Form] | None = None
    selection_field: str | None = None
    submit_label: str | None = None
    confirm: str | None = None
    color: Color = "primary"
    variant: Variant = "filled"
    icon: str | None = None
    template_name: str | None = None


class _GridNamespace:
    @staticmethod
    def action(
        label: str = "",
        *,
        name: str | None = None,
        perm: object = None,
        form: type[Form] | None = None,
        selection_field: str | None = None,
        submit_label: str | None = None,
        confirm: str | None = None,
        color: Color = "primary",
        variant: Variant = "filled",
        icon: str | None = None,
        template_name: str | None = None,
    ):
        def register[F: Callable[..., Any]](fn: F) -> F:
            if not inspect.isfunction(fn):
                raise TypeError(f"@grid.action() requires a function, got {fn!r}")
            action_name = name or fn.__name__
            if not re.fullmatch(r"[a-z][a-z0-9_]*", action_name):
                raise ValueError(f"Invalid action name: {action_name!r}")
            action_label = label or action_name.replace("_", " ").capitalize()
            raw_form = cast("object", form)
            if raw_form is not None and (
                not isinstance(raw_form, type) or not issubclass(raw_form, Form)
            ):
                raise TypeError(f"{action_name}: form must be a Form subclass")
            if selection_field is not None and form is None:
                raise ValueError(f"{action_name}: selection_field requires form")
            raw_tpl = cast("object", template_name)
            if raw_tpl is not None and not isinstance(raw_tpl, str):
                raise TypeError(f"{action_name}: template_name must be a string")
            vars(fn)["grid_action"] = GridAction(
                name=action_name,
                label=action_label,
                handler=fn,
                perm=perm,
                form=form,
                selection_field=selection_field,
                submit_label=submit_label,
                confirm=confirm,
                color=color,
                variant=variant,
                icon=icon,
                template_name=template_name,
            )
            return cast("F", fn)

        return register


grid = _GridNamespace()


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
    bottom_toolbar: type[ViewNode] | None = None
    fields: Sequence[FieldItem] | None = None
    fieldsets: Sequence[Fieldset] = ()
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


type FieldItem = str | tuple[str, ...]
type Fieldset = tuple[str | None, dict[str, Any]]
type FieldSection = tuple[str | None, str, list[tuple[str, ...]]]


def _normalize_rows(items: Sequence[Any], owner: str) -> list[tuple[str, ...]]:
    rows: list[tuple[str, ...]] = []
    seen: set[str] = set()
    for item in items:
        if isinstance(item, tuple):
            raw_row = cast("tuple[Any, ...]", item)
            if not raw_row or not all(isinstance(k, str) for k in raw_row):
                raise ValueError(f"{owner}: invalid field row {item!r}")
            row = cast("tuple[str, ...]", raw_row)
        elif isinstance(item, str):
            row = (item,)
        else:
            raise TypeError(f"{owner}: invalid field entry {item!r}")
        for key in row:
            if key in seen:
                raise ValueError(f"{owner}: duplicate field {key!r}")
            seen.add(key)
        rows.append(row)
    return rows


def field_sections(view: type[View]) -> list[FieldSection] | None:
    if view.fieldsets:
        if view.fields is not None:
            raise ValueError(f"{view.__name__}: set either fieldsets or fields, not both")
        sections: list[FieldSection] = []
        seen: set[str] = set()
        raw_fieldsets: Sequence[Any] = view.fieldsets
        for entry in raw_fieldsets:
            if not isinstance(entry, tuple) or len(cast("tuple[object, ...]", entry)) != 2:
                raise ValueError(f"{view.__name__}: invalid fieldset {entry!r}")
            title, options_obj = cast("tuple[object, object]", entry)
            if not isinstance(options_obj, dict) or "fields" not in options_obj:
                raise ValueError(f"{view.__name__}: invalid fieldset {entry!r}")
            options = cast("dict[str, Any]", options_obj)
            if title is not None and not isinstance(title, str):
                raise TypeError(
                    f"{view.__name__}: fieldset title must be str or None, "
                    f"got {type(title).__name__}"
                )
            raw_fields: Any = options["fields"]
            if isinstance(raw_fields, str) or not isinstance(raw_fields, Sequence):
                raise TypeError(f"{view.__name__}: fieldset 'fields' must be a sequence")
            rows = _normalize_rows(cast("Sequence[Any]", raw_fields), view.__name__)
            for row in rows:
                for key in row:
                    if key in seen:
                        raise ValueError(f"{view.__name__}: duplicate field {key!r}")
                    seen.add(key)
            sections.append((title, str(options.get("description", "")), rows))
        return sections
    if view.fields is None:
        return None
    raw_view_fields: Any = view.fields
    if isinstance(raw_view_fields, str) or not isinstance(raw_view_fields, Sequence):
        raise TypeError(f"{view.__name__}.fields must be a sequence of field names")
    return [(None, "", _normalize_rows(cast("Sequence[Any]", raw_view_fields), view.__name__))]


def field_names(view: type[View]) -> list[str] | None:
    sections = field_sections(view)
    if sections is None:
        return None
    return [key for _, _, rows in sections for row in rows for key in row]


class Page(View):
    action = "view"


class GridView(View):
    action = "list"
    actions: Sequence[Callable[..., Any]] = ()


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

    def event(self, obj: Any) -> CalendarEvent | None:
        return None


class _RecordBottomToolbar(ViewNode):
    def layout(self, ctx: Any) -> Any:
        return Group(justify="between")[
            Group(gap="sm")[ctx.actions.save, ctx.actions.save_add, ctx.actions.save_continue],
            ctx.actions.delete,
        ]


class _DeleteBottomToolbar(ViewNode):
    confirm = Button("Confirm delete", type="submit", color="danger", icon="ti-trash")


class DetailView(View):
    action = "read"

    def can_read(self, ctx: Any, obj: Any) -> Any:
        return True


class CreateView(View):
    action = "create"
    bottom_toolbar = _RecordBottomToolbar

    def can_create(self, ctx: Any) -> Any:
        return True


class UpdateView(View):
    action = "update"
    bottom_toolbar = _RecordBottomToolbar

    def can_update(self, ctx: Any, obj: Any) -> Any:
        return True


class DeleteView(View):
    action = "delete"
    bottom_toolbar = _DeleteBottomToolbar

    def can_delete(self, ctx: Any, obj: Any) -> Any:
        return True


class AppConfig:
    name: str | None = None
    tabs: Sequence[Tab] = ()


@dataclass
class Tab:
    title: str
    routes: list[str] = field(default_factory=list[str])

    def __getitem__(self, routes: str | Sequence[str]) -> Self:
        if self.routes:
            raise TypeError("Tab already has routes")
        items = (
            [routes]
            if isinstance(routes, str)
            else list(routes)
            if isinstance(routes, (list, tuple))
            else [cast("str", routes)]
        )
        return type(self)(self.title, items)


ACTIONS = {
    "list": "",
    "calendar": "/calendar",
    "read": "/{id}",
    "create": "/new",
    "update": "/{id}/edit",
    "delete": "/{id}/delete",
    "view": "",
}


HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass
class RouteSpec:
    path: str
    perm: object
    name: str
    methods: tuple[str, ...]
    action: str
    view: type[View] = View
    handler: Callable[..., Any] | None = None
    csrf: bool = True
    api: bool = False
    label: str | None = None

    @property
    def title(self) -> str | None:
        if self.label is not None:
            return self.label
        if self.view.label is not None:
            return self.view.label
        model = getattr(self.view, "model", None)
        return getattr(model, "__label__", None) if model is not None else None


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


def _normalize_methods(raw: Any, owner: str) -> tuple[str, ...]:
    if isinstance(raw, str) or not isinstance(raw, Sequence) or not raw:
        raise TypeError(f"{owner}: methods must be a non-empty sequence")
    items = cast("Sequence[Any]", raw)
    methods = tuple(dict.fromkeys(str(m).upper() for m in items))
    if not set(methods) <= HTTP_METHODS:
        raise ValueError(f"{owner}: invalid HTTP methods {raw!r}")
    return methods


def route(**opts: Any):
    if opts.keys() - {"path", "perm", "name", "methods", "csrf", "api", "label"}:
        raise TypeError(opts)

    def register[T](target: T) -> T:
        if inspect.isfunction(target):
            if "methods" in opts:
                _normalize_methods(opts["methods"], target.__name__)
            if "csrf" in opts and not isinstance(opts["csrf"], bool):
                raise TypeError(f"{target.__name__}: csrf must be a bool")
            if "api" in opts and not isinstance(opts["api"], bool):
                raise TypeError(f"{target.__name__}: api must be a bool")
            if "label" in opts and opts["label"] is not None and not isinstance(opts["label"], str):
                raise TypeError(f"{target.__name__}: label must be a string")
            vars(target)["route_options"] = opts
            return cast("T", target)
        if isinstance(target, type) and issubclass(target, View):
            if opts.keys() - {"path", "perm", "name"}:
                raise TypeError(opts)
            for key in ("path", "name", "perm"):
                if hasattr(target, key):
                    raise TypeError(f"Move {target.__name__}.{key} to @route({key}=...)")
            target.route_options = opts
            return cast("T", target)
        raise TypeError(f"@route() requires a View subclass or function, got {target!r}")

    return register


def resolve(target: type[View] | Callable[..., Any], app: str):
    if inspect.isfunction(target):
        from .auth import LOGIN

        opts = cast("dict[str, Any]", vars(target)["route_options"])
        methods = _normalize_methods(opts.get("methods", ("GET",)), target.__name__)
        path = opts.get("path", f"/{app}/{target.__name__}")
        name = opts.get("name", f"{app}.{target.__name__}")
        if not isinstance(path, str) or not path.startswith("/") or any(c in path for c in "?#\\"):
            raise ValueError(f"Invalid route path: {path!r}")
        if not isinstance(name, str) or not name:
            raise ValueError(f"Invalid route name: {name!r}")
        yield RouteSpec(
            path=path,
            perm=opts.get("perm", LOGIN),
            name=name,
            methods=methods,
            action="custom",
            handler=target,
            csrf=opts.get("csrf", True),
            api=opts.get("api", False),
            label=opts.get("label"),
        )
        return

    from .db import snake

    view = cast("type[View]", target)
    source = (
        view.model.__source__
        if hasattr(view, "model")
        else snake(re.sub("(View|Page)$", "", view.__name__))
    )
    spec = derive(getattr(view, "app", app), source, view.action)
    spec.view = view
    for key, value in view.route_options.items():
        setattr(spec, key, value)
    yield spec
