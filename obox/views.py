from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from .db import Model
    from .query import Aggregate
    from .ui import Inline, Link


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


def flatten_fields(items: Sequence[FieldItem] | None, owner: str = "View") -> list[str]:
    if items is None:
        return []
    return [key for row in _normalize_rows(items, owner) for key in row]


def list_field_names(view: type[View]) -> list[str] | None:
    raw: Any = getattr(view, "list_fields", None)
    if raw is not None:
        if isinstance(raw, str) or not isinstance(raw, Sequence):
            raise TypeError(f"{view.__name__}.list_fields must be a sequence of field names")
        raw_seq = cast("Sequence[Any]", raw)
        if not all(isinstance(k, str) for k in raw_seq):
            raise TypeError(f"{view.__name__}.list_fields must be a sequence of field names")
        return list(cast("Sequence[str]", raw_seq))
    return flatten_fields(view.fields, view.__name__) if view.fields is not None else None


def record_field_sections(view: type[View]) -> list[FieldSection] | None:
    if view.fieldsets:
        if getattr(view, "form_fields", None) is not None:
            raise ValueError(f"{view.__name__}: set either fieldsets or form_fields, not both")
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
    raw: Sequence[FieldItem] | None = getattr(view, "form_fields", None)
    if raw is None:
        raw = view.fields
    if raw is None:
        return None
    return [(None, "", _normalize_rows(raw, view.__name__))]


def record_field_names(view: type[View]) -> list[str] | None:
    sections = record_field_sections(view)
    if sections is None:
        return None
    return [key for _, _, rows in sections for row in rows for key in row]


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
    list_fields: Sequence[str] | None = None
    form_fields: Sequence[FieldItem] | None = None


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
        return self.label if self.label is not None else self.view.label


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
