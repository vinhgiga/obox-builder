from __future__ import annotations

import inspect
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Self, cast

from sqlalchemy import Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped

from .db import Model, ModelConfig, col
from .forms import Form as BaseForm
from .theme import Color, Variant
from .ui import Button, Group, Menu

if TYPE_CHECKING:
    from .ui import Inline, Link

__all__ = [
    "ACTIONS",
    "HTTP_METHODS",
    "RESERVED_APP_NAMES",
    "SAFE_METHODS",
    "AnalyticsPage",
    "AppConfig",
    "CalendarEvent",
    "CalendarPage",
    "CalendarView",
    "CreatePage",
    "CreateView",
    "CrudPage",
    "DeletePage",
    "DeleteView",
    "DetailPage",
    "DetailView",
    "Form",
    "GridAction",
    "GridAnnotation",
    "GridDisplay",
    "GridPage",
    "GridPreference",
    "GridRowAction",
    "GridView",
    "ImportPage",
    "Menu",
    "Page",
    "RouteSpec",
    "Selection",
    "Tab",
    "UpdatePage",
    "UpdateView",
    "View",
    "ViewNode",
    "crud",
    "derive",
    "field_names",
    "field_sections",
    "grid",
    "resolve",
    "route",
    "uses_layout",
]

RESERVED_APP_NAMES = frozenset({"auth", "static", "api"})


class ViewNode:
    """Components rendered via layout(self, ctx) or template_name."""

    template_name: str | None = None
    context: Any

    def layout(self, ctx: Any) -> Any:
        return None


class Form(BaseForm, ViewNode):
    """Declarative form supporting both Field attributes and UI Component attributes (§13, §17)."""


@dataclass(frozen=True)
class GridAction:
    name: str
    label: str
    handler: Callable[..., Any]
    perm: object = None
    form: type[ViewNode] | None = None
    selection_field: str | None = None
    submit_label: str | None = None
    confirm: str | None = None
    color: Color = "primary"
    variant: Variant = "filled"
    icon: str | None = None
    template_name: str | None = None


@dataclass(frozen=True)
class GridRowAction:
    name: str
    label: str
    handler: Callable[..., Any]
    perm: object = None
    form: type[ViewNode] | None = None
    confirm: str | None = None
    href: str | None = None
    color: Color = "primary"
    variant: Variant = "ghost"
    icon: str | None = None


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


class Selection:
    """Selected rows (or 'select all matching' queryset) passed to bulk actions (§17.16)."""

    def __init__(self, ctx: Any, model: type[Model], queryset: Any) -> None:
        self.ctx = ctx
        self.model = model
        self.queryset = queryset

    async def ids(self) -> list[Any]:
        return list(
            await self.ctx.db.scalars(
                self.queryset.with_only_columns(self.model.id).order_by(self.model.id)
            )
        )

    async def records(self) -> list[Any]:
        return list(await self.ctx.db.scalars(self.queryset.order_by(self.model.id)))

    async def count(self) -> int:
        from sqlalchemy import func, select

        sub = self.queryset.with_only_columns(self.model.id).subquery()
        return int(await self.ctx.db.scalar(select(func.count()).select_from(sub)) or 0)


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
    def annotate(label: str = "", *, name: str | None = None) -> Callable[[Any], Any]:
        """Declare a SQL computed column on a GridPage (sortable & filterable, UC17.6)."""

        def register[F: Callable[..., Any]](fn: F) -> F:
            col_name = name or fn.__name__
            col_label = label or col_name.replace("_", " ").capitalize()
            vars(fn)["grid_annotation"] = GridAnnotation(name=col_name, label=col_label, fn=fn)
            return fn

        return register

    @staticmethod
    def display(label: str = "", *, name: str | None = None) -> Callable[[Any], Any]:
        """Declare a Python display-only column on a GridPage (UC17.6)."""

        def register[F: Callable[..., Any]](fn: F) -> F:
            col_name = name or fn.__name__
            col_label = label or col_name.replace("_", " ").capitalize()
            vars(fn)["grid_display"] = GridDisplay(name=col_name, label=col_label, fn=fn)
            return fn

        return register

    @staticmethod
    def action(
        label: str = "",
        *,
        name: str | None = None,
        perm: object = None,
        form: type[ViewNode] | None = None,
        selection_field: str | None = None,
        submit_label: str | None = None,
        confirm: str | None = None,
        color: Color = "primary",
        variant: Variant = "filled",
        icon: str | None = None,
        template_name: str | None = None,
    ) -> Callable[[Any], Any]:
        def register[F: Callable[..., Any]](fn: F) -> F:
            if not inspect.isfunction(fn):
                raise TypeError(f"@grid.action() requires a function, got {fn!r}")
            action_name = name or fn.__name__
            if not re.fullmatch(r"[a-z][a-z0-9_]*", action_name):
                raise ValueError(f"Invalid action name: {action_name!r}")
            action_label = label or action_name.replace("_", " ").capitalize()
            raw_form = cast("object", form)
            if raw_form is not None and (
                not isinstance(raw_form, type) or not issubclass(raw_form, (ViewNode, BaseForm))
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

    @staticmethod
    def row_action(
        label: str = "",
        *,
        name: str | None = None,
        perm: object = None,
        form: type[ViewNode] | None = None,
        confirm: str | None = None,
        href: str | None = None,
        color: Color = "primary",
        variant: Variant = "ghost",
        icon: str | None = None,
    ) -> Callable[[Any], Any]:
        def register[F: Callable[..., Any]](fn: F) -> F:
            if not inspect.isfunction(fn):
                raise TypeError(f"@grid.row_action() requires a function, got {fn!r}")
            action_name = name or fn.__name__
            if not re.fullmatch(r"[a-z][a-z0-9_]*", action_name):
                raise ValueError(f"Invalid row action name: {action_name!r}")
            action_label = label or action_name.replace("_", " ").capitalize()
            vars(fn)["grid_row_action"] = GridRowAction(
                name=action_name,
                label=action_label,
                handler=fn,
                perm=perm,
                form=form,
                confirm=confirm,
                href=href,
                color=color,
                variant=variant,
                icon=icon,
            )
            return cast("F", fn)

        return register


grid = _GridNamespace()


def uses_layout(cls: type[ViewNode]) -> bool:
    for base in cls.__mro__:
        if base is ViewNode:
            break
        has_tpl = "template_name" in vars(base) and vars(base)["template_name"] is not None
        has_lay = "layout" in vars(base) and vars(base)["layout"] is not None
        if has_tpl and has_lay:
            raise ValueError(f"{base.__name__}: set either layout() or template_name, not both")
        if has_lay:
            return True
        if has_tpl:
            return False
    return False


type FieldItem = str | tuple[str, ...]
type Fieldset = tuple[str | None, dict[str, Any]]
type FieldSection = tuple[str | None, str, list[tuple[str, ...]]]


class View(ViewNode):
    """Common page base class with standard §15 attributes and async lifecycle methods."""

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
    fieldsets: ClassVar[Sequence[Fieldset]] = []
    filters: ClassVar[Sequence[str]] = []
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
    where: ClassVar[Any] = None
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


class GridPage(Page):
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


GridView = GridPage


@dataclass(frozen=True)
class CalendarEvent:
    title: str
    subtitle: str = ""
    color: str = "blue"
    tag: str | None = None
    tag_color: str | None = None


class CalendarPage(Page):
    """Calendar page: month, week, and 3-day views, multi-day events, drag/resize (§21)."""

    action = "calendar"
    modal: ClassVar[bool] = True
    event_limit: ClassVar[int] = 3
    default_view: ClassVar[str] = "month"
    color_field: ClassVar[str | None] = None
    show_undated: ClassVar[bool] = True

    def event(self, obj: Any) -> CalendarEvent | None:
        return None


CalendarView = CalendarPage


class _RecordBottomToolbar(ViewNode):
    def layout(self, ctx: Any) -> Any:
        return Group(justify="between")[
            Group(gap="sm")[ctx.actions.save, ctx.actions.save_add, ctx.actions.save_continue],
            ctx.actions.delete,
        ]


class _DeleteBottomToolbar(ViewNode):
    confirm = Button("Confirm delete", type="submit", color="danger", icon="ti-trash")


class DetailPage(Page):
    """Read-only record detail page with secondary panels and print view (§18)."""

    action = "detail"
    panels: ClassVar[list[tuple[str, str, Callable[..., Any]]]] = []
    print_enabled: ClassVar[bool] = True

    def can_read(self, ctx: Any, obj: Any) -> Any:
        return True


DetailView = DetailPage


class CreatePage(Page):
    """Record creation page (§19)."""

    action = "create"
    bottom_toolbar = _RecordBottomToolbar
    success_url: ClassVar[str | None] = None

    def can_create(self, ctx: Any) -> Any:
        return True

    async def get_success_url(self, ctx: Any, obj: Any) -> str | None:
        return self.success_url


CreateView = CreatePage


class UpdatePage(Page):
    """Record update page with optimistic locking and unsaved changes guard (§19)."""

    action = "update"
    bottom_toolbar = _RecordBottomToolbar
    success_url: ClassVar[str | None] = None

    def can_update(self, ctx: Any, obj: Any) -> Any:
        return True

    async def get_success_url(self, ctx: Any, obj: Any) -> str | None:
        return self.success_url


UpdateView = UpdatePage


class DeletePage(Page):
    """Record deletion confirmation page with related record collector and soft delete (§20)."""

    action = "delete"
    bottom_toolbar = _DeleteBottomToolbar
    soft_delete: ClassVar[bool | None] = None
    attachment_policy: ClassVar[str] = "purge"
    comment_policy: ClassVar[str] = "keep"
    history_policy: ClassVar[str] = "keep"

    def can_delete(self, ctx: Any, obj: Any) -> Any:
        return True


DeleteView = DeletePage


class AnalyticsPage(Page):
    """Analytics dashboard page with Stat, BarChart, DonutChart, and PivotTable widgets (§23)."""

    action = "analytics"
    cache_ttl: ClassVar[int | None] = None


class ImportPage(Page):
    """Excel `.xlsx` import page with template download, preview, and single-tx commit (§17)."""

    action = "import"
    key: ClassVar[str | Sequence[str] | None] = None
    max_file_size: ClassVar[int] = 10 * 1024 * 1024
    async_threshold: ClassVar[int] = 500


class CrudPage(Page):
    """Quick CRUD generator providing grid, detail, create, update, and delete pages (§22)."""

    exclude_views: ClassVar[list[str]] = []
    crud_options: ClassVar[dict[str, Any]] = {}


def crud(
    *,
    path: str | None = None,
    resource: str | None = None,
) -> Callable[[type[CrudPage]], type[CrudPage]]:
    """Register a CrudPage generating grid, detail, create, update, and delete routes (§22)."""

    def register(cls: type[CrudPage]) -> type[CrudPage]:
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


class AppConfig:
    """Application config declaring metadata, menus, routes, permissions, and startup (§3)."""

    name: ClassVar[str | None] = None
    label: ClassVar[str | None] = None
    icon: ClassVar[str | None] = None
    menu: ClassVar[Sequence[Menu]] = []
    tabs: ClassVar[Sequence[Any]] = []
    routes: ClassVar[Sequence[Any]] = []
    permissions: ClassVar[Sequence[str]] = []

    async def startup(self, app: Any) -> None:
        return None


@dataclass
class Tab:
    """Backwards-compatible alias for Menu groups."""

    title: str
    routes: list[str] = field(default_factory=list[str])
    icon: str | None = None

    @property
    def items(self) -> list[str]:
        return self.routes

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
        return type(self)(self.title, items, self.icon)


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
    )


def _normalize_methods(raw: Any, owner: str) -> tuple[str, ...]:
    if isinstance(raw, str) or not isinstance(raw, Sequence) or not raw:
        raise TypeError(f"{owner}: methods must be a non-empty sequence")
    items = cast("Sequence[Any]", raw)
    methods = tuple(dict.fromkeys(str(m).upper() for m in items))
    if not set(methods) <= HTTP_METHODS:
        raise ValueError(f"{owner}: invalid HTTP methods {raw!r}")
    return methods


def route(**opts: Any) -> Callable[[Any], Any]:
    """Register a Page subclass or view function as an Obox route (§3, §15.5)."""
    allowed_keys = {"path", "perm", "name", "public", "methods", "csrf", "api", "label"}
    if opts.keys() - allowed_keys:
        raise TypeError(opts)
    if opts.get("public") and "perm" in opts and opts["perm"] is not None:
        raise ValueError("Cannot pass both public=True and perm=")

    def register[T](target: T) -> T:
        final_opts = dict(opts)
        if final_opts.pop("public", False):
            final_opts["perm"] = None
        if inspect.isfunction(target):
            if "methods" in final_opts:
                _normalize_methods(final_opts["methods"], target.__name__)
            if "csrf" in final_opts and not isinstance(final_opts["csrf"], bool):
                raise TypeError(f"{target.__name__}: csrf must be a bool")
            if "api" in final_opts and not isinstance(final_opts["api"], bool):
                raise TypeError(f"{target.__name__}: api must be a bool")
            if (
                "label" in final_opts
                and final_opts["label"] is not None
                and not isinstance(final_opts["label"], str)
            ):
                raise TypeError(f"{target.__name__}: label must be a string")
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
        raise TypeError(f"@route() requires a Page/View subclass or function, got {target!r}")

    return register


def expand_crud(cls: type[CrudPage], app: str) -> list[tuple[type[View], RouteSpec]]:
    """Expand a @crud() CrudPage into concrete Grid/Detail/Create/Update/Delete pages (§22)."""
    opts = cls.crud_options
    excluded = set(cls.exclude_views)
    valid_views = {"grid", "detail", "create", "update", "delete"}
    unknown = excluded - valid_views
    if unknown:
        raise ValueError(f"{cls.__name__}.exclude_views has unknown view names: {sorted(unknown)}")
    resource = opts.get("resource") or cls.model.__resource__
    base_path = opts.get("path")
    shared_attrs: dict[str, Any] = {}
    for attr in (
        "model",
        "queryset",
        "form_class",
        "fields",
        "fieldsets",
        "filters",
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
        "where",
        "form_overrides",
        "label",
        "labels",
        "extra_context",
    ):
        if attr in vars(cls):
            shared_attrs[attr] = vars(cls)[attr]

    mapping: list[tuple[str, type[Page]]] = [
        ("grid", GridPage),
        ("detail", DetailPage),
        ("create", CreatePage),
        ("update", UpdatePage),
        ("delete", DeletePage),
    ]
    out: list[tuple[type[View], RouteSpec]] = []
    for action_key, base_cls in mapping:
        if action_key in excluded:
            continue
        sub_attrs = dict(shared_attrs)
        if action_key == "grid" and "paginate_by" in vars(cls):
            sub_attrs["paginate_by"] = vars(cls)["paginate_by"]
        if action_key == "grid" and "modal" in vars(cls):
            sub_attrs["modal"] = vars(cls)["modal"]
        sub_cls = cast(
            "type[View]",
            type(f"{cls.__name__}_{action_key.title()}", (base_cls,), sub_attrs),
        )
        sub_cls.__module__ = cls.__module__
        sub_cls.route_options = {}
        spec = derive(app, resource, action_key, base_path=base_path)
        spec.view = sub_cls
        out.append((sub_cls, spec))
    return out


def resolve(target: type[View] | Callable[..., Any], app: str) -> Any:
    if inspect.isfunction(target):
        from .auth import LOGIN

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
            handler=target,
            csrf=opts.get("csrf", True),
            api=opts.get("api", False),
            label=opts.get("label"),
        )
        return

    from .db import snake

    view = cast("type[View]", target)
    if issubclass(view, CrudPage) and view.route_options.get("_crud"):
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
