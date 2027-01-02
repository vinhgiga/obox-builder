from __future__ import annotations

import inspect
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Literal, cast

from sqlalchemy import Integer, String, Text, UniqueConstraint
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Mapped
from starlette.responses import HTMLResponse

from obox.core.plugins import LOGIN, RouteSpec
from obox.data.filters import row_value
from obox.data.model import Model, ModelConfig, col, snake
from obox.forms.form import Form as BaseForm
from obox.infra.theme import Color, Variant
from obox.ui.render import node_context
from obox.ui.widgets import Button, Group

if TYPE_CHECKING:
    from obox.core.context import Context
    from obox.ui.widgets import Inline, Link

value = row_value


async def foreign_labels(ctx: Context, references: list[tuple[Any, Any, Any, Any]]) -> None:
    batches: dict[type[Model], list[tuple[Any, Any, int]]] = {}
    for column, container, key, pk in references:
        if column.foreign_keys and pk:
            target = ctx.database.models[next(iter(column.foreign_keys)).column.table.name]
            if isinstance(pk, str) and (not pk.isdecimal() or len(pk) > 10 or int(pk) > 2**31 - 1):
                continue
            batches.setdefault(target, []).append((container, key, int(pk)))
    for target, items in batches.items():
        ids = {pk for _, _, pk in items}
        labels = {
            row.id: str(row)
            for row in await ctx.db.scalars(ctx.q(target).where(target.id.in_(ids)))
        }
        for container, key, pk in items:
            container[key] = labels.get(pk, "")


def fields(m: type[Model]) -> list[str]:
    return [c.key for c in sa_inspect(m).columns if not c.info.get("hidden")]


def related_route(ctx: Context, m: type[Model], action: str) -> RouteSpec | None:
    return ctx.related_route(m, action)


def link(ctx: Context, m: type[Model], action: str, pk: Any = None, **kw: Any) -> str | None:
    return ctx.link(m, action, pk, **kw)


async def render(ctx: Context, template: str, **data: Any) -> HTMLResponse:
    data.update(await node_context(ctx))
    spec, v = ctx.spec, ctx.spec.view
    tabs, sidebar = ctx.page_navigation()
    return HTMLResponse(
        ctx.render(
            v.template_name or template,
            spec=spec,
            view=v,
            tabs=tabs,
            sidebar=sidebar,
            fragment=ctx.fragment,
            value=value,
            **data,
        )
    )


class ViewNode:
    """Components rendered via layout(self, ctx) or template_name."""

    template_name: str | None = None
    context: Any

    def layout(self, ctx: Any) -> Any:
        return None


class Form(BaseForm, ViewNode):
    """Declarative form supporting both Field attributes and UI Component attributes (§13, §17)."""


@dataclass(frozen=True)
class Action:
    """Unified action model for bulk (selection), row (record), and page actions (§3.7)."""

    name: str
    label: str
    handler: Callable[..., Any] | None = None
    target: Literal["selection", "record", "page"] = "selection"
    perm: object = None
    form: type[ViewNode] | None = None
    selection_field: str | None = None
    submit_label: str | None = None
    confirm: str | None = None
    when: Any = None
    href: str | None = None
    color: Color = "primary"
    variant: Variant = "filled"
    icon: str | None = None
    template_name: str | None = None
    background_over: int | None = None


GridAction = Action
GridRowAction = Action


@dataclass(frozen=True)
class GridAnnotation:
    name: str
    label: str
    fn: Callable[..., Any]


@dataclass(frozen=True)
class GridDisplay:
    name: str
    label: str
    fn: Callable[..., Any]


class GridPreference(Model):
    """Per-user saved column order, widths, visibility, pinning, and row height (§17.15)."""

    model_config = ModelConfig(table="obox_grid_pref", database="default")
    __table_args__ = (UniqueConstraint("user_id", "grid_name", name="uq_obox_grid_pref_user_grid"),)

    user_id: Mapped[int] = col(Integer, index=True)
    grid_name: Mapped[str] = col(String(200), index=True)
    prefs_json: Mapped[str] = col(Text, default="{}")

    @property
    def prefs(self) -> dict[str, Any]:
        try:
            return cast("dict[str, Any]", json.loads(self.prefs_json))
        except ValueError:
            return {}


class _GridNamespace:
    @staticmethod
    def _label(name: str, label: str) -> str:
        return label or name.replace("_", " ").capitalize()

    @staticmethod
    def annotate(label: str = "", *, name: str | None = None) -> Callable[[Any], Any]:
        """Declare a SQL computed column on a GridView (sortable & filterable, UC17.6)."""

        def register[F: Callable[..., Any]](fn: F) -> F:
            col_name = name or fn.__name__
            vars(fn)["grid_annotation"] = GridAnnotation(
                col_name, _GridNamespace._label(col_name, label), fn
            )
            return fn

        return register

    @staticmethod
    def display(label: str = "", *, name: str | None = None) -> Callable[[Any], Any]:
        """Declare a Python display-only column on a GridView (UC17.6)."""

        def register[F: Callable[..., Any]](fn: F) -> F:
            col_name = name or fn.__name__
            vars(fn)["grid_display"] = GridDisplay(
                col_name, _GridNamespace._label(col_name, label), fn
            )
            return fn

        return register

    @staticmethod
    def action(
        label: str = "",
        *,
        name: str | None = None,
        selection_field: str | None = None,
        form: type[ViewNode] | None = None,
        **kw: Any,
    ) -> Callable[[Any], Any]:
        def register[F: Callable[..., Any]](fn: F) -> F:
            action_name = name or fn.__name__
            if not re.fullmatch(r"[a-z][a-z0-9_]*", action_name):
                raise ValueError(f"Invalid action name: {action_name!r}")
            if selection_field is not None and form is None:
                raise ValueError(f"{action_name}: selection_field requires form")
            vars(fn)["grid_action"] = GridAction(
                name=action_name,
                label=_GridNamespace._label(action_name, label),
                handler=fn,
                form=form,
                selection_field=selection_field,
                **kw,
            )
            return fn

        return register

    @staticmethod
    def row_action(label: str = "", *, name: str | None = None, **kw: Any) -> Callable[[Any], Any]:
        def register[F: Callable[..., Any]](fn: F) -> F:
            action_name = name or fn.__name__
            if not re.fullmatch(r"[a-z][a-z0-9_]*", action_name):
                raise ValueError(f"Invalid row action name: {action_name!r}")
            vars(fn)["grid_row_action"] = Action(
                name=action_name,
                label=_GridNamespace._label(action_name, label),
                handler=fn,
                target="record",
                variant=kw.pop("variant", "ghost"),
                **kw,
            )
            return fn

        return register


grid = _GridNamespace()


type FieldItem = str | tuple[str, ...]
type FieldSection = tuple[str | None, str, list[tuple[str, ...]]]


class View(ViewNode):
    """Common view base class with standard §15 attributes and async lifecycle methods."""

    route_options: ClassVar[dict[str, Any]]
    model: ClassVar[type[Model]]
    queryset: ClassVar[Any] = None
    form_class: ClassVar[type[BaseForm] | None] = None
    context_object_name: ClassVar[str | None] = None
    extra_context: ClassVar[dict[str, Any]] = {}
    action: ClassVar[str] = "view"
    label: ClassVar[str | None] = None
    labels: ClassVar[dict[str, str]] = {}
    toolbar: ClassVar[type[ViewNode] | None] = None
    bottom_toolbar: ClassVar[type[ViewNode] | None] = None
    fields: ClassVar[Sequence[FieldItem] | None] = None
    filterable: ClassVar[Sequence[str]] = []
    filtering: ClassVar[Any] = None
    ordering: ClassVar[Sequence[str]] = []
    grouping: ClassVar[Sequence[str]] = []
    search: ClassVar[Sequence[str]] = []
    load: ClassVar[Sequence[str]] = []
    readonly_fields: ClassVar[Sequence[str]] = []
    inlines: ClassVar[Sequence[Inline]] = []
    row_actions: ClassVar[Sequence[Link]] = []
    summary: ClassVar[dict[str, Any]] = {}
    group_summary: ClassVar[dict[str, Any]] = {}
    form_overrides: ClassVar[dict[str, Any]] = {}
    date_field: ClassVar[str]
    end_field: ClassVar[str | None] = None
    day_actions: ClassVar[Sequence[Link]] = []

    def __init_subclass__(cls, model: type[Model] | None = None, **kw: Any) -> None:
        super().__init_subclass__(**kw)
        if model is not None:
            cls.model = model

    async def setup(self, ctx: Any) -> None:
        return None

    async def get_ordering(self, ctx: Any) -> list[str]:
        if self.ordering:
            return list(self.ordering)
        if hasattr(self, "model") and self.model.__ordering__:
            return list(self.model.__ordering__)
        return []

    async def get_context_object_name(self, obj: Any) -> str | None:
        return self.context_object_name

    async def get_context_data(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        return {**self.extra_context, **kwargs}


def _normalize_rows(items: Sequence[Any], owner: str) -> list[tuple[str, ...]]:
    rows: list[tuple[str, ...]] = []
    seen: set[str] = set()
    for item in items:
        row = cast("tuple[str, ...]", item) if isinstance(item, tuple) else (str(item),)
        for key in row:
            if key in seen:
                raise ValueError(f"{owner}: duplicate field {key!r}")
            seen.add(key)
        rows.append(row)
    return rows


def field_sections(view: type[View]) -> list[FieldSection] | None:
    if view.fields is None:
        return None
    return [(None, "", _normalize_rows(view.fields, view.__name__))]


def field_names(view: type[View]) -> list[str] | None:
    sections = field_sections(view)
    if sections is None:
        return None
    return [key for _, _, rows in sections for row in rows for key in row]


class GridView(View):
    """Data grid with filtering, sorting, grouping, keyset pagination, and actions (§17)."""

    action = "grid"
    actions: ClassVar[Sequence[Callable[..., Any]]] = []
    paginate_by: ClassVar[int] = 25
    paginator_class: ClassVar[type[Any] | None] = None
    row_height: ClassVar[str] = "md"
    pinned_columns: ClassVar[list[str]] = []
    modal: ClassVar[bool] = False
    accent_insensitive: ClassVar[bool] = False
    export_formats: ClassVar[list[str]] = ["xlsx", "csv"]


@dataclass(frozen=True)
class CalendarEvent:
    title: str
    subtitle: str = ""
    color: str = "blue"
    tag: str | None = None
    tag_color: str | None = None


class CalendarView(View):
    """Calendar view: month, week, and 3-day views, multi-day events, drag/resize (§21)."""

    action = "calendar"
    modal: ClassVar[bool] = True
    event_limit: ClassVar[int] = 3
    default_view: ClassVar[str] = "month"
    color_field: ClassVar[str | None] = None
    show_undated: ClassVar[bool] = True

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
    """Read-only record detail view with secondary panels and print view (§18)."""

    action = "detail"
    panels: ClassVar[list[tuple[str, str, Callable[..., Any]]]] = []
    print_enabled: ClassVar[bool] = True

    def can_read(self, ctx: Any, obj: Any) -> Any:
        return True


class _WriteView(View):
    bottom_toolbar = _RecordBottomToolbar
    success_url: ClassVar[str | None] = None

    async def get_success_url(self, ctx: Any, obj: Any) -> str | None:
        return self.success_url


class CreateView(_WriteView):
    """Record creation view (§19)."""

    action = "create"

    def can_create(self, ctx: Any) -> Any:
        return True


class UpdateView(_WriteView):
    """Record update view with optimistic locking and unsaved changes guard (§19)."""

    action = "update"

    def can_update(self, ctx: Any, obj: Any) -> Any:
        return True


class DeleteView(View):
    """Record deletion confirmation view with related record collector and soft delete (§20)."""

    action = "delete"
    bottom_toolbar = _DeleteBottomToolbar
    soft_delete: ClassVar[bool | None] = None
    attachment_policy: ClassVar[str] = "purge"
    comment_policy: ClassVar[str] = "keep"
    history_policy: ClassVar[str] = "keep"

    def can_delete(self, ctx: Any, obj: Any) -> Any:
        return True


class AnalyticsView(View):
    """Analytics dashboard view with Stat, BarChart, DonutChart, and PivotTable widgets (§23)."""

    action = "analytics"
    cache_ttl: ClassVar[int | None] = None


class ImportView(View):
    """Excel `.xlsx` import view with template download, preview, and single-tx commit (§17)."""

    action = "import"
    key: ClassVar[str | Sequence[str] | None] = None
    max_file_size: ClassVar[int] = 10 * 1024 * 1024
    async_threshold: ClassVar[int] = 500


class CrudView(View):
    """Quick CRUD generator providing grid, detail, create, update, and delete views (§22)."""

    exclude_views: ClassVar[list[str]] = []
    crud_options: ClassVar[dict[str, Any]] = {}


def crud(
    *,
    path: str | None = None,
    resource: str | None = None,
) -> Callable[[type[CrudView]], type[CrudView]]:
    """Register a CrudView generating grid, detail, create, update, and delete routes (§22)."""

    def register(cls: type[CrudView]) -> type[CrudView]:
        if not hasattr(cls, "model"):
            raise ValueError(f"{cls.__name__}: @crud() requires model=...")
        opts: dict[str, Any] = {}
        if path is not None:
            opts["path"] = path.rstrip("/")
        if resource is not None:
            opts["resource"] = resource
        cls.crud_options = opts
        cls.route_options = {"_crud": True, **opts}
        return cls

    return register


# §3 Canonical path suffixes, page names, and permission actions
ACTIONS: dict[str, str] = {
    "grid": "",
    "detail": "/{id}",
    "create": "/create",
    "update": "/{id}/update",
    "delete": "/{id}/delete",
    "calendar": "/calendar",
    "analytics": "/analytics",
    "import": "/import",
    "view": "",
}

PERM_ACTIONS: dict[str, str] = {
    "grid": "view",
    "detail": "view",
    "create": "create",
    "update": "update",
    "delete": "delete",
    "calendar": "view",
    "analytics": "view",
    "import": "import",
    "view": "view",
}

HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def derive(app: str, resource: str, action: str, *, base_path: str | None = None) -> RouteSpec:
    if not re.fullmatch(r"[a-z][a-z0-9_]*", resource):
        raise ValueError(f"Invalid resource name: {resource!r}")
    prefix = base_path.rstrip("/") if base_path else f"/{app}/{resource}"
    methods = ("GET", "POST") if action in ("create", "update", "delete", "import") else ("GET",)
    perm_action = PERM_ACTIONS.get(action, action)
    return RouteSpec(
        path=prefix + ACTIONS[action],
        perm=f"{app}.{resource}.{perm_action}",
        name=f"{app}.{resource}.{action}",
        methods=methods,
        action=action,
        view=View,
    )


def _normalize_methods(raw: Any, owner: str) -> tuple[str, ...]:
    if isinstance(raw, str) or not isinstance(raw, Sequence) or not raw:
        raise TypeError(f"{owner}: methods must be a non-empty sequence")
    methods = tuple(dict.fromkeys(str(m).upper() for m in cast("Sequence[Any]", raw)))
    if not set(methods) <= HTTP_METHODS:
        raise ValueError(f"{owner}: invalid HTTP methods {raw!r}")
    return methods


def _register_route_target[T](target: T, opts: dict[str, Any]) -> T:
    final_opts = dict(opts)
    if final_opts.pop("public", False):
        final_opts["perm"] = None
    if inspect.isfunction(target):
        if "methods" in final_opts:
            _normalize_methods(final_opts["methods"], target.__name__)
        vars(target)["route_options"] = final_opts
        return target
    if isinstance(target, type) and issubclass(target, View):
        if final_opts.keys() - {"path", "perm", "name", "label"}:
            raise TypeError(final_opts)
        for key in ("path", "name", "perm"):
            if hasattr(target, key):
                raise TypeError(f"Move {target.__name__}.{key} to @route({key}=...)")
        target.route_options = final_opts
        return cast("T", target)
    raise TypeError(f"@route() requires a View subclass or function, got {target!r}")


def route(**opts: Any) -> Callable[[Any], Any]:
    """Register a View subclass or view function as an Obox route (§3, §15.5)."""
    allowed_keys = {"path", "perm", "name", "public", "methods", "csrf", "api", "label"}
    if opts.keys() - allowed_keys:
        raise TypeError(opts)
    if opts.get("public") and opts.get("perm") is not None:
        raise ValueError("Cannot pass both public=True and perm=")
    if "csrf" in opts and not isinstance(opts["csrf"], bool):
        raise TypeError("csrf must be a bool")
    if "label" in opts and opts["label"] is not None and not isinstance(opts["label"], str):
        raise TypeError("label must be a str or None")
    return lambda target: _register_route_target(target, opts)


_CRUD_SHARED_ATTRS = (
    "model",
    "queryset",
    "form_class",
    "fields",
    "filterable",
    "filtering",
    "ordering",
    "grouping",
    "search",
    "load",
    "readonly_fields",
    "inlines",
    "row_actions",
    "summary",
    "group_summary",
    "form_overrides",
    "label",
    "labels",
    "extra_context",
)
_CRUD_VIEWS: tuple[tuple[str, type[View]], ...] = (
    ("grid", GridView),
    ("detail", DetailView),
    ("create", CreateView),
    ("update", UpdateView),
    ("delete", DeleteView),
)


def expand_crud(cls: type[CrudView], app: str) -> list[tuple[type[View], RouteSpec]]:
    """Expand a @crud() CrudView into concrete Grid/Detail/Create/Update/Delete views (§22)."""
    opts = cls.crud_options
    excluded = set(cls.exclude_views)
    if unknown := excluded - {k for k, _ in _CRUD_VIEWS}:
        raise ValueError(f"{cls.__name__}.exclude_views has unknown view names: {sorted(unknown)}")
    resource = opts.get("resource") or cls.model.__resource__
    base_path = opts.get("path")
    shared_attrs = {k: vars(cls)[k] for k in _CRUD_SHARED_ATTRS if k in vars(cls)}
    out: list[tuple[type[View], RouteSpec]] = []
    for action_key, base_cls in _CRUD_VIEWS:
        if action_key in excluded:
            continue
        sub_attrs = dict(shared_attrs)
        if action_key == "grid":
            for k in ("paginate_by", "modal"):
                if k in vars(cls):
                    sub_attrs[k] = vars(cls)[k]
        sub_cls = cast(
            "type[View]", type(f"{cls.__name__}_{action_key.title()}", (base_cls,), sub_attrs)
        )
        sub_cls.__module__ = cls.__module__
        sub_cls.route_options = {}
        spec = derive(app, resource, action_key, base_path=base_path)
        spec.view = sub_cls
        out.append((sub_cls, spec))
    return out


def resolve(target: type[View] | Callable[..., Any], app: str) -> Any:
    if inspect.isfunction(target):
        opts = cast("dict[str, Any]", vars(target)["route_options"])
        methods = _normalize_methods(opts.get("methods", ("GET",)), target.__name__)
        path_val = opts.get("path", f"/{app}/{target.__name__}")
        name = opts.get("name", f"{app}.{target.__name__}")
        if (
            not isinstance(path_val, str)
            or not path_val.startswith("/")
            or any(c in path_val for c in "?#\\")
        ):
            raise ValueError(f"Invalid route path: {path_val!r}")
        if not isinstance(name, str) or not name:
            raise ValueError(f"Invalid route name: {name!r}")
        yield RouteSpec(
            path=path_val,
            perm=opts.get("perm", LOGIN),
            name=name,
            methods=methods,
            action="custom",
            view=View,
            handler=target,
            csrf=opts.get("csrf", True),
            api=opts.get("api", False),
            label=opts.get("label"),
        )
        return

    view = cast("type[View]", target)
    if issubclass(view, CrudView) and view.route_options.get("_crud"):
        for _, spec in expand_crud(view, getattr(view, "app", app)):
            yield spec
        return

    if hasattr(view, "model"):
        resource = view.model.__resource__
    else:
        resource = snake(re.sub("(View|Page)$", "", view.__name__))
    spec = derive(getattr(view, "app", app), resource, view.action)
    spec.view = view
    for key, value in view.route_options.items():
        if key != "_crud":
            setattr(spec, key, value)
    yield spec
