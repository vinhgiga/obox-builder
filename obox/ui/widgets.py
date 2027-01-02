"""Component protocol, widgets, data components, and layout nodes (§3.8, §14, §23)."""

from __future__ import annotations

import enum
import inspect
import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from copy import copy
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import Enum
from graphlib import CycleError, TopologicalSorter
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Self, cast

from markupsafe import Markup
from sqlalchemy import String, or_, update
from sqlalchemy import inspect as sa_inspect
from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, Response

from obox.core.context import register_actions_factory
from obox.core.plugins import RouteSpec
from obox.data.codecs import encode_pk
from obox.data.filters import (
    Aggregate,
    Bucket,
    Count,
    Predicate,
    Query,
    coerce,
    loaders,
    path,
    row_value,
    where,
)
from obox.data.model import Choices, Model
from obox.data.model import label as model_app_label
from obox.infra import theme
from obox.infra.i18n import gettext_noop
from obox.infra.theme import Align, Color, Gap, Justify, Radius, Size, Variant

if TYPE_CHECKING:
    from obox.core.context import Context

_UNSET: Any = object()
_PALETTE = ("#4385f5", "#176757", "#d97706", "#7c3aed", "#e11d48", "#0891b2", "#65a30d")


def _slug(text: str, sep: str = "_") -> str:
    return re.sub(r"[^a-z0-9]+", sep, text.lower()).strip(sep) or "item"


async def _call(fn: Any, *args: Any, **kw: Any) -> Any:
    if fn is None:
        return None
    res = fn(*args, **kw)
    return await res if inspect.isawaitable(res) else res


def attr_value(obj: Any, dotted: str) -> Any:
    for part_item in dotted.split("."):
        if obj is None:
            return None
        obj = getattr(obj, part_item)
    return obj


def choice_text(raw: Any) -> str:
    return "" if raw is None else str(getattr(raw, "label", raw))


def _static_options(raw_options: Any) -> list[tuple[Any, Any]]:
    if isinstance(raw_options, type) and issubclass(raw_options, enum.Enum):
        return (
            list(raw_options.options())
            if issubclass(raw_options, Choices)
            else [(str(m.value), str(m.value)) for m in raw_options]
        )
    if isinstance(raw_options, Mapping):
        return list(cast("Mapping[Any, Any]", raw_options).items())
    return [(x, x) for x in cast("Sequence[Any]", raw_options)]


def _next_period(start: date, unit: str) -> date:
    if unit == "year":
        return start.replace(year=start.year + 1)
    if unit == "month":
        return (start + timedelta(days=32)).replace(day=1)
    return start + timedelta(days=1)


def _bucket(key: Any, x: Any) -> dict[str, Any]:
    if not isinstance(key, Bucket):
        return {key: x}
    start = date.fromisoformat(x + {"year": "-01-01", "month": "-01", "day": ""}[key.unit])
    return {key.field: {"gte": start, "lt": _next_period(start, key.unit)}}


def _date_labels(ctx: Context, model: Any, key: Bucket, condition: Any) -> list[str]:
    col_obj = path(model, key.field)[1]
    if col_obj.type.python_type is not date:
        return []
    starts: list[date] = []
    ends: list[date] = []

    def collect(filters: Any) -> None:
        raw = filters.where if isinstance(filters, Predicate) else filters
        if not raw:
            return
        for part_item in raw.get("AND", []):
            collect(part_item)
        if isinstance(bounds := raw.get(key.field), Mapping):
            for op, target in (("gte", starts), ("gt", starts), ("lt", ends), ("lte", ends)):
                if op in bounds and isinstance(day := coerce(col_obj, bounds[op], ctx), date):
                    target.append(day + timedelta(days=1) if op in ("gt", "lte") else day)

    collect(condition)
    if not starts or not ends or max(starts) >= min(ends):
        return []
    start, end = max(starts), min(ends)
    if key.unit == "month":
        start = start.replace(day=1)
    elif key.unit == "year":
        start = start.replace(month=1, day=1)
    fmt = {"year": "%Y", "month": "%Y-%m", "day": "%Y-%m-%d"}[key.unit]
    labels: list[str] = []
    while start < end:
        labels.append(start.strftime(fmt))
        start = _next_period(start, key.unit)
    return labels


def _drilldown(ctx: Context, m: type[Model], enabled: bool, *clauses: Any) -> str | None:
    if not enabled:
        return None
    non_empty = [cl for cl in clauses if cl]
    return ctx.link(m, "grid", where={"AND": non_empty} if non_empty else {})


def build_tree(items: Sequence[tuple[tuple[str, ...], str, str]]) -> list[dict[str, Any]]:
    root: list[dict[str, Any]] = []
    branches: dict[tuple[str, ...], list[dict[str, Any]]] = {(): root}
    for groups, val, text in items:
        path_parts: list[str] = []
        container = root
        for part_item in groups:
            if not part_item:
                continue
            path_parts.append(part_item)
            prefix = tuple(path_parts)
            if (children := branches.get(prefix)) is None:
                children = []
                branches[prefix] = children
                container.append({"label": part_item, "children": children})
            container = children
        container.append({"value": val, "label": text})
    return root


async def load_tree_nodes(
    ctx: Context,
    model: type[Model],
    groups: Sequence[str],
    *,
    text: str | None = None,
    value_col: str = "id",
    condition: Any = None,
    base: Any = None,
    search: Any = None,
    distinct: bool = False,
) -> list[dict[str, Any]]:
    if text is None and value_col == "id":
        stmt = (
            Query(model, where=condition, order_by=[*groups, "id"], search=search)
            .compile(ctx, base=base)
            .options(*loaders(model, groups))
        )
        return build_tree(
            [
                (tuple(choice_text(attr_value(r, g)) for g in groups), str(r.id), str(r))
                for r in await ctx.db.scalars(stmt)
            ]
        )
    label_col = text or value_col
    cols = list(dict.fromkeys([*groups, label_col, value_col]))
    stmt = Query(model, select=cols, where=condition, order_by=cols, search=search).compile(
        ctx, base=base
    )
    if distinct:
        stmt = stmt.distinct()
    return build_tree(
        [
            (
                tuple(choice_text(r[g]) for g in groups),
                str(r[value_col]),
                choice_text(r[label_col]),
            )
            for r in (await ctx.db.execute(stmt)).mappings()
        ]
    )


async def search_autocomplete(
    ctx: Context,
    model: type[Model],
    term: str,
    *,
    text: str | None = None,
    limit: int = 20,
    condition: Any = None,
    base: Any = None,
    search: Any = None,
) -> list[tuple[Any, str]]:
    stmt = Query(model, where=condition, order_by=["id"], search=search).compile(ctx, base=base)
    if term:
        visible_cols = [c.key for c in sa_inspect(model).columns if not c.info.get("hidden")]
        search_col = text or next(
            (k for k in ("name", "display_name", "title", "code") if k in visible_cols), None
        )
        if search_col:
            rels, col_expr = path(model, search_col)
            for rel in rels:
                stmt = stmt.outerjoin(rel)
            stmt = stmt.where(col_expr.icontains(term, autoescape=True))
        elif term.isdecimal() and len(term) <= 10 and int(term) <= 2**31 - 1:
            stmt = stmt.where(model.id == int(term))
        else:
            return []
    stmt = stmt.limit(limit)
    if text:
        stmt = stmt.options(*loaders(model, [text]))
    return [
        (row.id, choice_text(attr_value(row, text)) if text else str(row))
        for row in await ctx.db.scalars(stmt)
    ]


@dataclass(frozen=True)
class ViewState:
    """Protocol context passed to Component.load() and Component.on_event() (§3.8)."""

    ctx: Context
    nodes: dict[str, Component] = field(default_factory=dict[str, "Component"])
    options: bool = False
    base: Any = None
    fallback_model: type[Model] | None = None
    render_partials: Callable[..., Any] | None = None


@dataclass(frozen=True)
class ClientAction:
    op: Literal["set", "clear", "show", "hide", "toggle", "refresh"]
    target: Component | str
    value: Any = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": self.op,
            "target": self.target.name if isinstance(self.target, Component) else str(self.target),
        }
        if self.op == "set":
            payload["value"] = self.value
        return payload


@dataclass(frozen=True)
class PartialUpdate:
    target: Component | str
    html: str = ""
    swap: str = "outerHTML"


def _extract_model_from_queryset(queryset: Any) -> type[Model] | None:
    descriptions = getattr(queryset, "column_descriptions", None) if queryset is not None else None
    if descriptions and isinstance(entity := descriptions[0].get("entity"), type):
        return cast("type[Model]", entity)
    return None


def _needs_id(path_str: str) -> bool:
    return "{id}" in path_str or "{id:" in path_str


async def _can_visit(ctx: Context, dest: RouteSpec | None, *, action: str = "") -> bool:
    if dest is None or not ctx.has_perm(dest.perm):
        return False
    view_inst = ctx.view_instance(dest.view)
    if action == "create" and (fn := getattr(view_inst, "can_create", None)):
        return bool(await _call(fn, ctx))
    if action == "delete" and (fn := getattr(view_inst, "can_delete", None)):
        return ctx.obj is not None and bool(await _call(fn, ctx, ctx.obj))
    return True


class Component:
    """Base protocol for all UI components, widgets, and plugin extensions (§3.8)."""

    template: ClassVar[str] = "component.html"
    is_component: ClassVar[bool] = True
    is_trigger: ClassVar[bool] = False
    is_action: ClassVar[bool] = False
    accepts_options: ClassVar[bool] = False
    name: str
    parent: Component | None = None
    ephemeral: bool = False
    origin: Component | None = None
    template_name: str | None = None
    size: Size = "md"
    radius: Radius = "sm"
    color: Color = "primary"
    keys: Sequence[Component | str] = ()
    perm: Any
    required = False
    lazy = False
    refresh_every: int | None = None
    refresh_on: Sequence[str] = ()
    emit: str | None = None
    where: Any = None
    data: type[Model] | None = None
    queryset: Any = None
    query: Query | None = None
    denied: Literal["hide", "placeholder"] = "hide"
    icon: str | Component | None = None
    title: str | None = None
    hidden: bool = False
    class_: str = ""
    filter_bindings: dict[str, Component | str]

    def __init__(self, label: str = "", **options: Any) -> None:
        self.label = label
        self.filter_bindings = {}
        if isinstance(source := options.get("data"), Query):
            self.query = source
            options["data"] = source.model
        if (
            options.get("queryset") is not None
            and options.get("data") is None
            and (inferred := _extract_model_from_queryset(options["queryset"]))
        ):
            options["data"] = inferred
        vars(self).update(options)
        self.slots = {k: v for k, v in options.items() if isinstance(v, Component)}

    def __set_name__(self, owner: type[Any], name: str) -> None:
        self.name = name

    def __call__(self, label: str = _UNSET, **overrides: Any) -> Self:
        clone = copy(self)
        clone.origin = self.origin or self
        if label is not _UNSET:
            clone.label = label
        if overrides:
            vars(clone).update(overrides)
            clone.slots = {
                **clone.slots,
                **{k: v for k, v in overrides.items() if isinstance(v, Component)},
            }
        return clone

    def permission(self) -> Any:
        if hasattr(self, "perm"):
            return self.perm
        return (
            f"{model_app_label(self.data)}.{self.data.__resource__}.view"
            if self.data is not None
            else None
        )

    def show(self) -> ClientAction:
        return ClientAction("show", self)

    def hide(self) -> ClientAction:
        return ClientAction("hide", self)

    def toggle(self) -> ClientAction:
        return ClientAction("toggle", self)

    def refresh(self) -> ClientAction:
        return ClientAction("refresh", self)

    def filter_by(self, **bindings: Component | str) -> Self:
        clone = copy(self)
        clone.filter_bindings = {**self.filter_bindings, **bindings}
        keys_list = list(clone.keys)
        for src in bindings.values():
            if src not in keys_list:
                keys_list.append(src)
        clone.keys = keys_list
        return clone

    def read(self, ctx: Context) -> Any:
        get = ctx.text if ctx.request.method == "POST" else ctx.params.get
        return get(getattr(self, "field_name", None) or self.name)

    async def effective_condition(self, ctx: Context) -> Any:
        raw_cond = (
            await _call(self.where, ctx, ctx.queryset) if callable(self.where) else self.where
        )
        parts: list[Any] = [p for p in (self.query.where if self.query else None, raw_cond) if p]
        if self.filter_bindings:
            bound: dict[str, Any] = {}
            for col_name, src in self.filter_bindings.items():
                val: Any = getattr(
                    ctx.values, src.name if isinstance(src, Component) else str(src), None
                )
                if val not in (None, "", []):
                    bound[col_name] = {"in": val} if isinstance(val, list) else val
            if bound:
                parts.append(bound)
        return None if not parts else (parts[0] if len(parts) == 1 else {"AND": parts})

    async def is_visible(
        self, ctx: Context, nodes: dict[str, Component], *, check_when: bool = True
    ) -> bool:
        return True

    async def load(self, view: ViewState) -> dict[str, Any]:
        handler = getattr(self, "render", None)
        return {"custom": await _call(handler, view.ctx, view.ctx.queryset)} if handler else {}

    async def on_event(self, view: ViewState, event: str) -> Response | None:
        raise HTTPException(405)

    def extra_render_params(self, ctx: Context) -> dict[str, Any]:
        return {}

    def default_show_label(self, *, in_form: bool) -> bool:
        return True if in_form else bool(getattr(self, "show_label", False))

    def is_nested(self, ctx: Context) -> bool:
        return self.parent is not None


class Text(Component):
    text: str = ""
    dimmed: bool = False
    fw: str = ""
    as_tag: str = "p"

    def __init__(self, text: str = "", **options: Any) -> None:
        super().__init__(text, text=text, **options)


class Icon(Component):
    pass


class Alert(Component):
    message: str = ""
    color: Color = "info"
    variant: Variant = "light"
    dismissible: bool = False

    def __init__(self, message: str = "", *, title: str | None = None, **options: Any) -> None:
        super().__init__(title or "", message=message, title=title, **options)


class Tooltip(Component):
    content: Component | str = ""
    position: Literal["top", "bottom", "left", "right"] = "top"


class Stat(Component):
    lazy = True
    drilldown = True
    prefix: str = ""
    suffix: str = ""
    description: str = ""
    cache_ttl: int | None = None

    async def _load_stat(self, view: ViewState) -> dict[str, Any]:
        ctx, m = view.ctx, self.data or view.fallback_model
        if m is None:
            raw_val = getattr(self, "value", None)
            return (
                {"number": raw_val, "url": None}
                if raw_val is not None
                else await super().load(view)
            )
        condition = await self.effective_condition(ctx)
        eff_base = view.base if view.base is not None else self.queryset
        query = (
            self.query
            if (self.query and self.query.aggs)
            else Query(
                m, aggregates={"n": Count()}, search=self.query.search if self.query else None
            )
        )
        stmt = query.compile(ctx, base=eff_base).where(where(m, condition, ctx))
        key = (m, repr(condition), id(self.query))
        if key not in ctx.memo:
            ctx.memo[key] = await ctx.db.scalar(stmt)
        return {
            "number": ctx.memo[key],
            "url": ctx.link(m, "grid", where=condition or {}) if self.drilldown else None,
        }

    async def load(self, view: ViewState) -> dict[str, Any]:
        ctx = view.ctx
        ttl = self.cache_ttl or getattr(ctx.spec.view, "cache_ttl", None)
        if ttl and type(self) is Stat and not view.options:
            uid = getattr(ctx.user, "id", None)
            ckey = (
                f"obox:widget:{ctx.spec.name}:{self.name}:{uid}:"
                f"{ctx.locale.language}:{sorted(ctx.params.multi_items())}"
            )
            if isinstance(cached_val := await ctx.reg.cache.get(ckey), dict):
                return cast("dict[str, Any]", cached_val)
            res = await self._load_stat(view)
            await ctx.reg.cache.set(ckey, res, ttl=int(ttl))
            return res
        return await self._load_stat(view)


class Badge(Stat):
    lazy = False
    variant: Variant = "light"
    drilldown = False


class Skeleton(Component):
    height: str = "1rem"
    width: str = "100%"
    circle: bool = False
    lines: int = 1


class Toast(Component):
    message: str = ""
    color: Color = "success"
    duration: int = 4000

    def __init__(self, message: str = "", **options: Any) -> None:
        super().__init__(message, message=message, **options)


class TextInput(Component):
    kind = "text"
    empty_value = ""
    field_name: str | None = None
    filter: str | None = None
    placeholder = ""
    description = ""
    show_label = False
    debounce: int | None = None
    rows: int | None = None
    maxlength: int | None = None
    readonly: bool = False
    disabled: bool = False

    def __init__(self, label: str = "", **options: Any) -> None:
        if (filt := options.get("filter")) is not None:
            options.setdefault("field_name", f"f.{filt}")
            options.setdefault("emit", "obox:filter")
            eff_kind = options.get("kind", self.kind)
            if (
                "debounce" not in options
                and eff_kind in ("text", "search", "number", "textarea")
                and not isinstance(
                    self, (Select, DatePickerInput, DateRangePicker, Switch, Checkbox, FileInput)
                )
            ):
                options["debounce"] = 300
        super().__init__(label, **options)

    def value_from_data(self, data: Mapping[str, Any], name: str) -> Any:
        return data.get(name)

    def set(self, value: Any) -> ClientAction:
        return ClientAction("set", self, value)

    def clear(self) -> ClientAction:
        return ClientAction("clear", self)


class NumberInput(TextInput):
    kind = "number"
    min: float | None = None
    max: float | None = None
    step: float | str | None = None

    def read(self, ctx: Context) -> Any:
        raw = super().read(ctx)
        return float(raw) if raw else raw


class Textarea(TextInput):
    kind = "textarea"


class BarcodeInput(TextInput):
    kind = "text"
    icon = "barcode"
    submit_on_scan: bool = False


class Checkbox(TextInput):
    kind = "checkbox"

    def read(self, ctx: Context) -> Any:
        return super().read(ctx) in ("on", "true", "1")


class Switch(Checkbox):
    is_switch = True


class DatePickerInput(TextInput):
    kind = "date"
    mode: Literal["single", "range"] = "single"
    presets: Sequence[str] = ()

    def read(self, ctx: Context) -> Any:
        if self.mode != "range":
            return super().read(ctx)
        get = ctx.text if ctx.request.method == "POST" else ctx.params.get
        name = self.field_name or self.name
        start, end = get(name + "-start"), get(name + "-end")
        if not start or not end:
            return None
        if date.fromisoformat(start) > date.fromisoformat(end):
            raise ValueError("range")
        return SimpleNamespace(start=start, end=end)


class DateRangePicker(DatePickerInput):
    mode: Literal["single", "range"] = "range"
    presets: Sequence[str] = ("this_month", "last_month")


class Select(TextInput):
    kind = "select"
    value = "id"
    text: str | None = None
    options: Sequence[Any] | Mapping[str, str] | type[Enum] = ()

    def __init__(self, label: str = "", **kw: Any) -> None:
        if "option_label" in kw:
            raise TypeError(f"{type(self).__name__}() got 'option_label'; use 'text'")
        super().__init__(label, **kw)

    def option_columns(self) -> list[str]:
        return list(dict.fromkeys([self.value, self.text or self.value]))

    async def load(self, view: ViewState) -> dict[str, Any]:
        ctx, m = view.ctx, self.data or view.fallback_model
        if not m:
            payload: dict[str, Any] = {"options": _static_options(self.options)}
            if (
                isinstance(self, SegmentedControl)
                and isinstance(self.options, type)
                and issubclass(self.options, Choices)
            ):
                payload["option_colors"] = {**self.options.colors(), **self.option_colors}
            return payload
        condition = await self.effective_condition(ctx)
        eff_base = view.base if view.base is not None else self.queryset
        q_search = self.query.search if self.query else None
        if self.text is None and self.value == "id":
            stmt = Query(m, where=condition, order_by=["id"], search=q_search).compile(
                ctx, base=eff_base
            )
            return {"options": [(row.id, str(row)) for row in await ctx.db.scalars(stmt)]}
        cols = self.option_columns()
        stmt = (
            Query(m, select=cols, where=condition, order_by=cols, search=q_search)
            .compile(ctx, base=eff_base)
            .distinct()
        )
        return {"options": [(r[0], choice_text(r[-1])) for r in await ctx.db.execute(stmt)]}


class Radio(Select):
    kind = "radio"
    show_label = True
    option_descriptions: Mapping[str, str] = {}
    default: Any = None

    def read(self, ctx: Context) -> Any:
        raw = super().read(ctx)
        return self.default if (ctx.request.method != "POST" and raw is None) else raw


class SegmentedControl(Select):
    kind = "radio"
    segmented = True
    option_colors: Mapping[str, str] = {}


class MultiSelect(Select):
    kind = "multiple"

    def read(self, ctx: Context) -> Any:
        name = self.field_name or self.name
        return (ctx.form if ctx.request.method == "POST" else ctx.params).getlist(name)

    def value_from_data(self, data: Mapping[str, Any], name: str) -> Any:
        return getlist(name) if (getlist := getattr(data, "getlist", None)) else data.get(name, [])

    def default_show_label(self, *, in_form: bool) -> bool:
        return True


class TreeSelect(MultiSelect):
    kind = "tree"
    group_by: str | Sequence[str] = ()
    nodes: Any = ()
    searchable = True

    def group_columns(self) -> list[str]:
        return [self.group_by] if isinstance(self.group_by, str) else list(self.group_by)

    def option_columns(self) -> list[str]:
        return list(dict.fromkeys([*self.group_columns(), *super().option_columns()]))

    async def load(self, view: ViewState) -> dict[str, Any]:
        ctx, m = view.ctx, self.data or view.fallback_model
        if self.nodes:
            resolved = (
                await _call(self.nodes, ctx, ctx.queryset) if callable(self.nodes) else self.nodes
            )
            return {"nodes": list(resolved or ())}
        if not m:
            return {
                "nodes": [
                    {"value": str(k), "label": str(v)} for k, v in _static_options(self.options)
                ]
            }
        condition = await self.effective_condition(ctx)
        eff_base = view.base if view.base is not None else self.queryset
        return {
            "nodes": await load_tree_nodes(
                ctx,
                m,
                self.group_columns(),
                text=self.text,
                value_col=self.value,
                condition=condition,
                base=eff_base,
                search=self.query.search if self.query else None,
                distinct=True,
            )
        }


class Autocomplete(Select):
    accepts_options: ClassVar[bool] = True
    min_chars = 2
    limit = 20

    async def load(self, view: ViewState) -> dict[str, Any]:
        ctx, m = view.ctx, self.data or view.fallback_model
        if not m:
            return await super().load(view)
        term = ctx.params.get("q", ctx.params.get(self.field_name or self.name, "")).strip()
        if not view.options or len(term) < self.min_chars:
            return {"options": []}
        condition = await self.effective_condition(ctx)
        eff_base = view.base if view.base is not None else self.queryset
        q_search = self.query.search if self.query else None
        if self.text is None and self.value == "id":
            return {
                "options": await search_autocomplete(
                    ctx,
                    m,
                    term,
                    limit=self.limit,
                    condition=condition,
                    base=eff_base,
                    search=q_search,
                )
            }
        cols = self.option_columns()
        stmt = (
            Query(m, select=cols, where=condition, order_by=cols, search=q_search)
            .compile(ctx, base=eff_base)
            .distinct()
        )
        if term and (
            text_cols := [col for col in cols if isinstance(path(m, col)[1].type, String)]
        ):
            stmt = stmt.where(
                or_(*(path(m, col)[1].icontains(term, autoescape=True) for col in text_cols))
            )
        return {
            "options": [
                (r[0], choice_text(r[-1])) for r in await ctx.db.execute(stmt.limit(self.limit))
            ]
        }


class FileInput(TextInput):
    kind = "file"
    accept: Sequence[str] = ()
    multiple: bool = False

    def read(self, ctx: Context) -> Any:
        name = self.field_name or self.name
        return (ctx.form if ctx.request.method == "POST" else ctx.params).getlist(name)


class Dropzone(FileInput):
    multiple = True
    max_size: int | str | None = None
    max_count: int | None = None


class FileButton(FileInput):
    variant: Variant = "outline"


class Attachments(Component):
    visible_count: int | None = 2
    compact = False


class Button(Component):
    is_trigger: ClassVar[bool] = True
    is_action: ClassVar[bool] = True
    when: Predicate | None = None
    message: str = ""
    fill: Mapping[str, Any] | tuple[str, str] | None = None
    clear: str | Sequence[str] | None = None
    variant: Variant = "filled"
    client: str | None = None
    onclick: Any = None
    client_actions: list[ClientAction]
    type: Literal["button", "submit", "reset"] = "button"

    def __init__(self, label: str = "", **options: Any) -> None:
        self.client_actions = []
        super().__init__(label, **options)

    def on_click(self, *actions: ClientAction | Callable[..., Any]) -> Self:
        clone = copy(self)
        client_list = list(self.client_actions)
        for act in actions:
            if isinstance(act, ClientAction):
                client_list.append(act)
            elif callable(act):
                clone.onclick = act
            else:
                raise TypeError(f"on_click expects ClientAction or callable, got {act!r}")
        clone.client_actions = client_list
        return clone

    def is_nested(self, ctx: Context) -> bool:
        return self.parent is not None or ctx.obj is not None

    def extra_render_params(self, ctx: Context) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.clear:
            keys = [self.clear] if isinstance(self.clear, str) else list(self.clear)
            vf = set(ctx.spec.view.filterable)
            out["clear_params"] = [
                f"f.{k}" if k in vf and not k.startswith("f.") else k for k in keys
            ]
        if self.client_actions:
            out["client_actions"] = [act.to_dict() for act in self.client_actions]
        return out

    async def is_visible(
        self, ctx: Context, nodes: dict[str, Component], *, check_when: bool = True
    ) -> bool:
        if (self.fill and ctx.readonly) or (
            self.type == "submit"
            and (
                (ctx.spec.action == "delete" and not ctx.can_delete)
                or (ctx.spec.action == "update" and ctx.readonly)
            )
        ):
            return False
        if check_when and self.when:
            return bool(
                ctx.obj is not None
                and ctx.obj.id is not None
                and await self.when.check(ctx, ctx.spec.view.model, ctx.obj.id)
            )
        return True

    async def on_event(self, view: ViewState, event: str) -> Response | None:
        ctx = view.ctx
        if not self.onclick:
            raise HTTPException(405)
        record_obj = (
            ctx.obj
            if isinstance(ctx.obj, Model) and getattr(ctx.obj, "id", None) is not None
            else None
        )
        if record_obj is not None:
            m = type(record_obj)
            guard = update(m).where(m.id == record_obj.id, ctx.scope(m)).values(id=record_obj.id)
            if self.when:
                guard = guard.where(self.when.sql(m, ctx))
            if (
                await ctx.db.scalar(
                    guard.returning(m.id).execution_options(synchronize_session=False)
                )
                is None
            ):
                raise HTTPException(409)
        response = await _call(self.onclick, ctx, ctx.queryset)
        if (
            view.render_partials is not None
            and isinstance(response, list)
            and all(isinstance(i, (PartialUpdate, Component)) for i in cast("list[Any]", response))
        ):
            return cast(
                "Response", await view.render_partials(ctx, cast("list[Any]", response), view.nodes)
            )
        if view.render_partials is not None and isinstance(response, PartialUpdate):
            return cast("Response", await view.render_partials(ctx, [response], view.nodes))
        if isinstance(response, dict):
            await ctx.db.rollback()
            ctx.events.clear()
            return HTMLResponse("", headers={"HX-Trigger": json.dumps({"obox:patch": response})})
        if isinstance(response, Response):
            return response
        if record_obj is not None:
            await ctx.db.flush()
            if any(
                n.endswith((".created", ".updated", ".deleted")) for n, _ in ctx.events
            ) and not any(n == "obox:saved" for n, _ in ctx.events):
                ctx.emit(
                    "obox:saved",
                    id=record_obj.id,
                    redirect=ctx.link(type(record_obj), "grid")
                    or ctx.request.url.path.split("/_c/")[0],
                )
        return HTMLResponse("", 204)


class Save(Button):
    is_action: ClassVar[bool] = False
    type: Literal["button", "submit", "reset"] = "submit"
    destination: str = ""

    def extra_render_params(self, ctx: Context) -> dict[str, Any]:
        return {}

    async def on_event(self, view: ViewState, event: str) -> Response | None:
        raise HTTPException(405)

    async def is_visible(
        self, ctx: Context, nodes: dict[str, Component], *, check_when: bool = True
    ) -> bool:
        if ctx.readonly or ctx.spec.action not in ("create", "update"):
            return False
        if self.destination in ("create", "update"):
            if ctx.spec.perm is None or not hasattr(ctx.spec.view, "model"):
                return False
            return await _can_visit(
                ctx,
                ctx.related_route(ctx.spec.view.model, self.destination),
                action=self.destination,
            )
        if self.destination == "next":
            return (
                ctx.spec.action == "update"
                and hasattr(ctx.spec.view, "model")
                and await _can_visit(ctx, ctx.related_route(ctx.spec.view.model, "grid"))
            )
        return True


class Link(Button):
    variant: Variant = "default"
    target: str = ""
    action: str = ""
    initial: dict[str, str] = {}

    def __init__(
        self,
        target: str = "",
        *,
        action: str = "",
        initial: dict[str, str] | None = None,
        **kw: Any,
    ) -> None:
        if bool(target) == bool(action):
            raise ValueError("Link requires either target or action")
        super().__init__(**kw)
        self.target, self.action = target, action
        if initial is not None:
            self.initial = initial

    def resolve_spec(self, ctx: Context) -> RouteSpec | None:
        if self.target:
            return ctx.reg.routes.get(self.target)
        return (
            ctx.related_route(ctx.spec.view.model, self.action)
            if (self.action and hasattr(ctx.spec.view, "model"))
            else None
        )

    async def is_visible(
        self, ctx: Context, nodes: dict[str, Component], *, check_when: bool = True
    ) -> bool:
        dest = self.resolve_spec(ctx)
        if not await _can_visit(ctx, dest, action=self.action):
            return False
        if self.action == "delete" and ctx.spec.action != "update":
            return False
        if dest and _needs_id(dest.path) and not getattr(ctx.obj, "id", None):
            return False
        return await super().is_visible(ctx, nodes, check_when=check_when)

    async def load(self, view: ViewState) -> dict[str, Any]:
        dest = self.resolve_spec(view.ctx)
        if dest is None:
            return {}
        kw = {"id": encode_pk(view.ctx.obj)} if _needs_id(dest.path) else {}
        return {"href": view.ctx.url(dest.name, **kw)}


class NavLink(Component):
    href: str = ""
    target: str = ""
    active: bool = False
    badge: str = ""

    async def load(self, view: ViewState) -> dict[str, Any]:
        return {
            "href": self.href
            or (
                view.ctx.url(self.target)
                if self.target and self.target in view.ctx.reg.routes
                else "#"
            )
        }


class Menu(Component):
    items: list[Any]

    def __init__(
        self, title: str = "", *, icon: str | None = None, items: Sequence[Any] = (), **options: Any
    ) -> None:
        super().__init__(title, icon=icon, **options)
        self.title, self.items = title, list(items)

    @property
    def routes(self) -> list[Any]:
        out: list[Any] = []
        for item in self.items:
            out.extend(item.routes) if isinstance(item, Menu) else out.append(item)
        return out

    def __getitem__(self, children: Any) -> Self:
        if self.items:
            raise TypeError("Menu already has items")
        clone = copy(self)
        clone.items = (
            list(cast("Sequence[Any]", children))
            if isinstance(children, (list, tuple))
            else [children]
        )
        return clone


class Pagination(Component):
    page: int = 1
    total_pages: int = 1
    base_url: str = ""


class Table(Component):
    fields: Sequence[str] = ()
    sortable: Sequence[str] = ()
    row_actions: Sequence[Any] = ()
    paginate_by = 25

    async def load(self, view: ViewState) -> dict[str, Any]:
        ctx, m = view.ctx, self.data or view.fallback_model
        if m is None:
            if (raw_rows := getattr(self, "rows", None)) is None:
                return await super().load(view)
            row_list: list[Any] = list(raw_rows)
            hdrs: list[str] = list(self.fields) or (
                [str(k) for k in cast("Mapping[Any, Any]", row_list[0])]
                if row_list and isinstance(row_list[0], Mapping)
                else []
            )
            cells: list[tuple[None, list[Any]]] = [
                (
                    None,
                    [cast("Mapping[Any, Any]", r).get(h, "") for h in hdrs]
                    if isinstance(r, Mapping)
                    else list(r),
                )
                for r in row_list
            ]
            return {"headers": hdrs, "rows": cells, "page": 1, "more": False, "sort": ""}
        condition = await self.effective_condition(ctx)
        eff_base = view.base if view.base is not None else self.queryset
        page = max(1, int(ctx.params.get(self.name + "_page", 1)))
        ps, offset = self.paginate_by, (page - 1) * self.paginate_by
        if self.query and (self.query.fields or self.query.aggs):
            data_rows = await ctx.db.execute(
                self.query.compile(ctx).where(where(m, condition, ctx)).limit(ps + 1).offset(offset)
            )
            recs = list(data_rows)
            return {
                "headers": list(data_rows.keys()),
                "rows": [(None, list(r)) for r in recs[:ps]],
                "page": page,
                "more": len(recs) > ps,
            }
        table_fields = (
            list(self.fields)
            if self.fields
            else [
                c.key for c in sa_inspect(m).columns if not c.info.get("hidden") and c.key != "id"
            ]
        )
        sort = ctx.params.get(self.name + "_sort", "")
        base_stmt = self.query.compile(ctx) if self.query else eff_base
        if sort:
            if (sc := sort.removeprefix("-")) not in self.sortable:
                raise HTTPException(
                    400,
                    ctx.locale.gettext(
                        gettext_noop("Invalid or duplicate field '{field}' in '{param}'."),
                        field=sc,
                        param=self.name + "_sort",
                    ),
                )
            stmt = Query(m, order_by=[sort, "id"]).compile(ctx, base=base_stmt)
        else:
            stmt = (base_stmt if base_stmt is not None else ctx.q(m)).order_by(m.id)
        records = list(
            await ctx.db.scalars(
                stmt.where(where(m, condition, ctx))
                .options(*loaders(m, table_fields))
                .offset(offset)
                .limit(ps + 1)
            )
        )
        return {
            "rows": [
                (ctx.link(m, "detail", encode_pk(r)), [row_value(r, k) for k in table_fields])
                for r in records[:ps]
            ],
            "headers": table_fields,
            "page": page,
            "more": len(records) > ps,
            "sort": sort,
            "sort_urls": {
                col: ctx.component_url(self.name, page=1, sort=f"-{col}" if sort == col else col)
                for col in self.sortable
            },
        }


def paths(component: Table) -> Iterator[str]:
    yield from component.fields


class _ChartBase(Stat):
    x: Any = None
    order: str | None = None

    async def _chart_query(
        self, view: ViewState, aggs: dict[str, Aggregate]
    ) -> tuple[Context, type[Model], Any, list[Any]] | None:
        ctx, m = view.ctx, self.data or view.fallback_model
        if m is None:
            return None
        condition = await self.effective_condition(ctx)
        eff_base = view.base if view.base is not None else self.queryset
        stmt = (
            self.query.compile(ctx).where(where(m, condition, ctx))
            if (self.query and self.query.aggs)
            else Query(
                m,
                group_by=[self.x],
                aggregates=aggs,
                where=condition,
                order_by=[self.order] if self.order else [getattr(self.x, "field", self.x)],
            ).compile(ctx, base=eff_base)
        )
        return ctx, m, condition, list(await ctx.db.execute(stmt))


class BarChart(_ChartBase):
    y: Aggregate | Mapping[str, Aggregate] | None = None
    summary = False

    async def load(self, view: ViewState) -> dict[str, Any]:
        aggs: dict[str, Aggregate] = (
            dict(self.y) if isinstance(self.y, Mapping) else {"y": self.y or Count()}
        )
        if (loaded := await self._chart_query(view, aggs)) is None:
            return {}
        ctx, m, condition, rows = loaded
        labels = (
            _date_labels(ctx, m, self.x, condition)
            if isinstance(self.x, Bucket) and not self.order
            else []
        )
        if labels:
            idx_map = {r[0]: r for r in rows}
            rows = [idx_map.get(lbl, (lbl, *((0,) * len(aggs)))) for lbl in labels]

        def url_for_pt(x: Any, val: Any, pred: Any) -> str | None:
            return _drilldown(
                ctx,
                m,
                self.drilldown and not (labels and not val),
                condition,
                pred,
                _bucket(self.x, x),
            )

        if isinstance(self.y, Mapping):
            totals = (
                [sum((float(r[i + 1] or 0) for r in rows), 0.0) for i in range(len(aggs))]
                if self.summary
                else []
            )
            return {
                "points": {
                    "labels": [str(r[0]) for r in rows],
                    "datasets": [
                        {
                            "label": lbl,
                            "data": [r[i + 1] for r in rows],
                            "backgroundColor": _PALETTE[i % len(_PALETTE)],
                            "borderRadius": 4,
                            "maxBarThickness": 72,
                            **({"total": totals[i]} if self.summary else {}),
                        }
                        for i, lbl in enumerate(aggs)
                    ],
                    "urls": [
                        [url_for_pt(r[0], r[i], agg.where) for r in rows]
                        for i, agg in enumerate(aggs.values(), 1)
                    ],
                }
            }
        single = next(iter(aggs.values()))
        return {
            "points": [[str(x), y, url_for_pt(x, y, single.where)] for x, y in rows],
            "summary": [{"label": "Count", "value": sum((float(r[1] or 0) for r in rows), 0.0)}]
            if self.summary
            else [],
        }


class DonutChart(_ChartBase):
    y: Aggregate | None = None

    async def load(self, view: ViewState) -> dict[str, Any]:
        agg = self.y or Count()
        if (loaded := await self._chart_query(view, {"y": agg})) is None:
            return {}
        ctx, m, condition, rows = loaded
        return {
            "chart_type": "doughnut",
            "points": {
                "labels": [
                    str(r[0]) if r[0] is not None else ctx.locale.gettext("(Empty)") for r in rows
                ],
                "datasets": [
                    {
                        "data": [float(r[1]) if r[1] is not None else 0 for r in rows],
                        "backgroundColor": [_PALETTE[i % len(_PALETTE)] for i in range(len(rows))],
                    }
                ],
                "urls": [
                    [
                        _drilldown(
                            ctx, m, self.drilldown, condition, agg.where, _bucket(self.x, r[0])
                        )
                        for r in rows
                    ]
                ],
            },
        }


class PivotTable(Stat):
    rows: Sequence[str] = ()
    cols: Sequence[str] = ()
    measures: Mapping[str, Aggregate] = {}
    selectable_rows: Sequence[str] = ()
    selectable_cols: Sequence[str] = ()
    selectable_measures: Sequence[str] = ()
    exportable: bool = True

    async def load(self, view: ViewState) -> dict[str, Any]:
        ctx, m = view.ctx, self.data or view.fallback_model
        if m is None:
            return {}
        condition = await self.effective_condition(ctx)
        eff_base = view.base if view.base is not None else self.queryset
        rdim = ctx.params.get(f"{self.name}_row") or (self.rows[0] if self.rows else "")
        cdim = ctx.params.get(f"{self.name}_col") or (self.cols[0] if self.cols else "")
        mname = ctx.params.get(f"{self.name}_measure") or next(iter(self.measures), "count")
        agg = self.measures.get(mname, Count())
        gcols = [d for d in (rdim, cdim) if d]
        raw_rows = list(
            await ctx.db.execute(
                Query(m, group_by=gcols, aggregates={"val": agg}, where=condition).compile(
                    ctx, base=eff_base
                )
            )
        )
        rkeys = list(dict.fromkeys(r[0] if len(gcols) >= 1 else "Total" for r in raw_rows))
        ckeys = list(dict.fromkeys(r[1] if len(gcols) >= 2 else mname for r in raw_rows))
        matrix = {
            (r[0] if len(gcols) >= 1 else "Total", r[1] if len(gcols) >= 2 else mname): r[-1]
            for r in raw_rows
        }
        return {
            "pivot": {
                "row_dim": rdim,
                "col_dim": cdim,
                "measure": mname,
                "col_keys": ckeys,
                "rows": [
                    {
                        "key": rk,
                        "cells": [
                            {
                                "value": matrix.get((rk, ck), 0),
                                "url": _drilldown(
                                    ctx,
                                    m,
                                    self.drilldown,
                                    condition,
                                    agg.where,
                                    {rdim: rk} if rdim else None,
                                    {cdim: ck} if cdim else None,
                                ),
                            }
                            for ck in ckeys
                        ],
                    }
                    for rk in rkeys
                ],
                "selectable_rows": list(self.selectable_rows or self.rows),
                "selectable_cols": list(self.selectable_cols or self.cols),
                "selectable_measures": list(self.selectable_measures or self.measures.keys()),
                "exportable": self.exportable,
            }
        }


class Inline(Component):
    dynamic = False
    headers: Sequence[str] = ()
    columns: str = ""
    readonly_fields: Sequence[str] = ()
    fields: Sequence[str] = ()
    widgets: dict[str, Any] = {}

    def __init__(self, relation: str, **kw: Any) -> None:
        super().__init__(**kw)
        self.relation = relation


# ---------------------------------------------------------------------------
# Layout & Overlay nodes with polymorphic render_html() (§3.8, §14)
# ---------------------------------------------------------------------------

type LayoutLeaf = LayoutNode | Component | Markup | str
type LayoutChild = LayoutLeaf | Literal[False] | Iterable[LayoutChild] | None
type ChildRenderer = Callable[[Any], Markup]


def _flatten_children(children: LayoutChild) -> tuple[LayoutLeaf, ...]:
    out: list[LayoutLeaf] = []

    def walk(item: object) -> None:
        if item is None or item is False:
            return
        if isinstance(item, (LayoutNode, Component, str)):
            out.append(item)
        elif isinstance(item, Iterable) and not isinstance(item, (bytes, bytearray)):
            for child in cast("Iterable[object]", item):
                walk(child)
        else:
            raise TypeError(f"Invalid layout child: {type(item).__name__}")

    walk(children)
    return tuple(out)


def _div(cls: str, body: Markup) -> Markup:
    return Markup('<div class="{}">{}</div>').format(cls, body) if body else Markup("")


@dataclass(frozen=True)
class RenderCtx:
    ctx: Context
    render: ChildRenderer
    parts: dict[str, str]
    extra: dict[str, Any]
    counter: list[int]


class _LayoutMeta(type):
    def __getitem__(cls, children: LayoutChild) -> LayoutNode:
        return cast("LayoutNode", cls())[children]


@dataclass(kw_only=True, eq=False)
class LayoutNode(metaclass=_LayoutMeta):
    class_: str = ""
    children: tuple[LayoutLeaf, ...] = field(default=(), init=False)

    def __getitem__(self, children: LayoutChild) -> Self:
        if self.children:
            raise TypeError(f"{type(self).__name__} already has children")
        clone = copy(self)
        clone.children = _flatten_children(children)
        return clone

    def iter_components(self) -> Iterator[Component]:
        for child in self.children:
            if isinstance(child, Component):
                yield child
            elif isinstance(child, LayoutNode):
                yield from child.iter_components()

    def iter_field_names(self) -> Iterator[str]:
        for child in self.children:
            if isinstance(child, str) and not isinstance(child, Markup):
                yield child
            elif isinstance(child, LayoutNode):
                yield from child.iter_field_names()

    def has_partial(self) -> bool:
        return any(child.has_partial() for child in self.children if isinstance(child, LayoutNode))

    def _body(self, rc: RenderCtx) -> Markup:
        return Markup("").join(rc.render(ch) for ch in self.children)

    def render_html(self, rc: RenderCtx) -> Markup:
        return Markup('<div class="{}">{}</div>').format(
            theme.join_classes("obox-layout", self.class_), self._body(rc)
        )


@dataclass(kw_only=True, eq=False)
class _FlexLayout(LayoutNode):
    gap: Gap = "sm"
    align: Align | None = None
    justify: Justify | None = None
    wrap: bool = True
    _dir_cls: ClassVar[str] = ""
    _allow_wrap: ClassVar[bool] = True

    def render_html(self, rc: RenderCtx) -> Markup:
        dir_cls = getattr(self, "direction", None)
        dir_str = (
            ("flex-column" if dir_cls == "column" else "flex-row") if dir_cls else self._dir_cls
        )
        wrap_cls = "" if not self._allow_wrap else ("flex-wrap" if self.wrap else "flex-nowrap")
        cls = theme.join_classes(
            "obox-layout",
            f"obox-{type(self).__name__.lower()}",
            "d-flex",
            dir_str,
            wrap_cls,
            theme.gap_class(self.gap),
            theme.align_class(self.align),
            theme.justify_class(self.justify),
            self.class_,
        )
        return _div(cls, self._body(rc))


@dataclass(kw_only=True, eq=False)
class Stack(_FlexLayout):
    gap: Gap = "md"
    wrap: bool = False
    _dir_cls: ClassVar[str] = "flex-column"
    _allow_wrap: ClassVar[bool] = False


@dataclass(kw_only=True, eq=False)
class Flex(_FlexLayout):
    direction: Literal["row", "column"] = "row"


@dataclass(kw_only=True, eq=False)
class Group(_FlexLayout):
    align: Align | None = "center"


@dataclass(kw_only=True, eq=False)
class Grid(LayoutNode):
    cols: int | None = None
    gap: Gap = "md"

    def __post_init__(self) -> None:
        if self.cols is not None and self.cols < 1:
            raise ValueError("Grid cols must be at least 1")

    def render_html(self, rc: RenderCtx) -> Markup:
        cls = theme.join_classes(
            "obox-layout obox-grid row",
            f"row-cols-1 row-cols-md-{self.cols}" if self.cols is not None else "",
            theme.grid_gap_class(self.gap),
            self.class_,
        )
        col_cls = "col" if self.cols is not None else "col-md"
        cols = [
            Markup('<div class="{}">{}</div>').format(col_cls, r)
            for ch in self.children
            if (r := rc.render(ch))
        ]
        return _div(cls, Markup("").join(cols))


@dataclass(kw_only=True, eq=False)
class Splitter(LayoutNode):
    orientation: Literal["horizontal", "vertical"] = "horizontal"
    sizes: Sequence[int] = ()

    def render_html(self, rc: RenderCtx) -> Markup:
        cls = theme.join_classes(
            "obox-layout obox-splitter d-flex gap-3",
            "flex-column" if self.orientation == "vertical" else "flex-row",
            self.class_,
        )
        panes = [
            Markup('<div class="obox-pane" style="flex:{}">{}</div>').format(
                str(self.sizes[i]) if i < len(self.sizes) else "1", r
            )
            for i, ch in enumerate(self.children)
            if (r := rc.render(ch))
        ]
        return _div(cls, Markup("").join(panes))


@dataclass(kw_only=True, eq=False)
class Divider(LayoutNode):
    label: str = ""

    def render_html(self, rc: RenderCtx) -> Markup:
        return (
            Markup('<div class="hr-text {}">{}</div>').format(
                self.class_, rc.ctx.locale.gettext(self.label)
            )
            if self.label
            else Markup('<hr class="{}">').format(self.class_)
        )


@dataclass(kw_only=True, eq=False)
class Card(LayoutNode):
    title: str = ""
    subtitle: str = ""
    footer: LayoutLeaf | None = None
    size: Literal["sm", "md", "lg"] | None = None

    def iter_components(self) -> Iterator[Component]:
        yield from super().iter_components()
        if isinstance(self.footer, Component):
            yield self.footer
        elif isinstance(self.footer, LayoutNode):
            yield from self.footer.iter_components()

    def has_partial(self) -> bool:
        return super().has_partial() or (
            isinstance(self.footer, LayoutNode) and self.footer.has_partial()
        )

    def render_html(self, rc: RenderCtx) -> Markup:
        t = rc.ctx.locale.gettext
        cls = theme.join_classes(
            "obox-layout card",
            f"card-{self.size}" if self.size in ("sm", "lg") else "",
            self.class_,
        )
        hdr = (
            Markup('<div class="card-header"><div>{}{}</div></div>').format(
                Markup('<h3 class="card-title">{}</h3>').format(t(self.title))
                if self.title
                else "",
                Markup('<div class="card-subtitle">{}</div>').format(t(self.subtitle))
                if self.subtitle
                else "",
            )
            if self.title or self.subtitle
            else Markup("")
        )
        ftr = (
            Markup('<div class="card-footer">{}</div>').format(fh)
            if (self.footer is not None and (fh := rc.render(self.footer)))
            else Markup("")
        )
        return Markup('<div class="{}">{}<div class="card-body">{}</div>{}</div>').format(
            cls, hdr, self._body(rc), ftr
        )


@dataclass(kw_only=True, eq=False)
class _OverlayNode(LayoutNode):
    id: str = ""
    title: str = ""
    size: Size = "md"

    def __post_init__(self) -> None:
        if not self.id:
            self.id = f"{type(self).__name__.lower()}-{_slug(self.title)}"

    def _overlay_html(
        self,
        rc: RenderCtx,
        *,
        cls: str,
        open_attr: Markup,
        card_cls: str,
        tag: str,
        h_cls: str,
        close_attr: Markup,
        body_cls: str,
    ) -> Markup:
        t, tid = rc.ctx.locale.gettext, f"{self.id}-title"
        return Markup(
            '<dialog id="{}" class="{}" {} aria-labelledby="{}">'
            '<div class="card border-0 {}"><div class="card-header d-flex justify-content-between">'
            '<{} id="{}" class="{} m-0">{}</{}>'
            '<button type="button" class="btn-close" {} aria-label="{}"></button>'
            '</div><div class="card-body{}">{}</div></div></dialog>'
        ).format(
            self.id,
            cls,
            open_attr,
            tid,
            card_cls,
            tag,
            tid,
            h_cls,
            t(self.title),
            tag,
            close_attr,
            t("Close"),
            body_cls,
            self._body(rc),
        )


@dataclass(kw_only=True, eq=False)
class Modal(_OverlayNode):
    closedby: Literal["closerequest", "any", "none"] = "closerequest"

    def render_html(self, rc: RenderCtx) -> Markup:
        return self._overlay_html(
            rc,
            cls=f"obox-modal modal-{self.size}",
            open_attr=Markup('closedby="{}"').format(self.closedby),
            card_cls="m-0",
            tag="h1",
            h_cls="h3",
            close_attr=Markup('command="close" commandfor="{}"').format(self.id),
            body_cls="",
        )


@dataclass(kw_only=True, eq=False)
class Drawer(_OverlayNode):
    position: Literal["left", "right", "top", "bottom"] = "right"

    def render_html(self, rc: RenderCtx) -> Markup:
        return self._overlay_html(
            rc,
            cls=f"obox-drawer obox-drawer-{self.position}",
            open_attr=Markup('popover="auto"'),
            card_cls="h-100",
            tag="h2",
            h_cls="h4",
            close_attr=Markup('popovertarget="{}" popovertargetaction="hide"').format(self.id),
            body_cls=" overflow-auto",
        )


@dataclass(eq=False)
class TabPanel(LayoutNode):
    title: str
    value: str = field(default="", kw_only=True)
    icon: str = field(default="", kw_only=True)

    def __post_init__(self) -> None:
        if not self.value:
            self.value = self.title.lower().replace(" ", "-")


@dataclass(kw_only=True, eq=False)
class Tabs(LayoutNode):
    default: str = ""
    variant: Literal["tabs", "pills"] = "tabs"
    panels: tuple[TabPanel, ...] = field(default=(), init=False)

    def __getitem__(self, children: LayoutChild) -> Self:
        clone = super().__getitem__(children)
        if not all(isinstance(child, TabPanel) for child in clone.children):
            raise TypeError("Tabs children must be TabPanel instances")
        clone.panels = cast("tuple[TabPanel, ...]", clone.children)
        return clone

    def render_html(self, rc: RenderCtx) -> Markup:
        t = rc.ctx.locale.gettext
        rc.counter[0] += 1
        prefix, active_val = (
            f"tabs-{rc.counter[0]}",
            self.default or (self.panels[0].value if self.panels else ""),
        )
        nav: list[Markup] = []
        panes: list[Markup] = []
        for idx, p in enumerate(self.panels):
            pid, act = f"{prefix}-{idx}-{_slug(p.value, '-')}", p.value == active_val
            ico = (
                Markup('<i class="{}" aria-hidden="true"></i> ').format(theme.icon_class(p.icon))
                if p.icon
                else Markup("")
            )
            nav.append(
                Markup(
                    '<li class="nav-item" role="presentation">'
                    '<button type="button" class="nav-link{}" data-bs-toggle="tab" '
                    'data-bs-target="#{}" role="tab" aria-selected="{}">{}{}</button></li>'
                ).format(" active" if act else "", pid, str(act).lower(), ico, t(p.title))
            )
            panes.append(
                Markup('<div class="{}" id="{}" role="tabpanel">{}</div>').format(
                    theme.join_classes("tab-pane", "active show" if act else "", p.class_),
                    pid,
                    p._body(rc),
                )
            )
        return Markup(
            '<div class="{}"><ul class="nav nav-{}" role="tablist">{}</ul>'
            '<div class="tab-content pt-3">{}</div></div>'
        ).format(
            theme.join_classes("obox-layout obox-tabs", self.class_),
            self.variant,
            Markup("").join(nav),
            Markup("").join(panes),
        )


class Partial(LayoutNode):
    def __init__(self, template_name: str, **context: Any) -> None:
        super().__init__()
        self.template_name, self.context = template_name, context

    def __getitem__(self, children: LayoutChild) -> Self:
        raise TypeError("Partial does not accept children")

    def has_partial(self) -> bool:
        return True

    def render_html(self, rc: RenderCtx) -> Markup:
        return Markup(  # noqa: S704 - autoescaped Jinja template
            rc.ctx.render(
                self.template_name, c=SimpleNamespace(**rc.parts), **rc.extra, **self.context
            )
        )


def tree_values(nodes: Sequence[Mapping[str, Any]]) -> set[str]:
    values: set[str] = set()
    for node in nodes:
        if children := node.get("children"):
            values.update(tree_values(children))
        elif "value" in node:
            values.add(str(node["value"]))
    return values


def uses_layout(cls: type[Any]) -> bool:
    for base in cls.__mro__:
        if base.__name__ == "ViewNode":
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


class RecordActions:
    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx

    @staticmethod
    def _make[T: Component](comp: T, name: str) -> T:
        comp.name, comp.ephemeral = name, True
        return comp

    save = property(lambda self: self._make(Save(), "save"))
    save_add = property(
        lambda self: self._make(
            Save("Save and add another", destination="create", variant="default"), "save_add"
        )
    )
    save_continue = property(
        lambda self: self._make(
            Save("Save and continue editing", destination="update", variant="default"),
            "save_continue",
        )
    )
    save_next = property(
        lambda self: self._make(
            Save("Save and open next", destination="next", variant="default"), "save_next"
        )
    )
    delete = property(
        lambda self: self._make(
            Link(action="delete", label="Delete", color="danger", variant="outline"), "delete"
        )
    )


register_actions_factory(RecordActions)


def graph(*views: type[Any]) -> dict[str, Component]:
    nodes = {
        k: v
        for view in views
        for cls in reversed(view.__mro__)
        for k, v in vars(cls).items()
        if isinstance(v, Component)
    }

    def bind(parent: Component) -> None:
        for key, value in parent.slots.items():
            child = copy(value)
            child.parent, child.name = parent, f"{parent.name}--{key}"
            nodes[child.name] = child
            bind(child)

    for parent in list(nodes.values()):
        bind(parent)
    deps: dict[str, list[str]] = {}
    for name, c in nodes.items():
        deps[name] = [key if isinstance(key, str) else key.name for key in c.keys]
        for key in deps[name]:
            if key not in nodes:
                raise ValueError(f"{name}: unknown key {key}")
            if not isinstance(nodes[key], (TextInput, Button)):
                raise ValueError(f"{name}: {key} must be input or button")
        for key in c.keys:
            if not isinstance(key, str) and nodes[key.name] is not key:
                raise ValueError(f"{name}: foreign key")
        if c.parent:
            deps[name].append(c.parent.name)
    try:
        return {name: nodes[name] for name in TopologicalSorter(deps).static_order()}
    except CycleError as e:
        raise ValueError(" -> ".join(e.args[1])) from e
