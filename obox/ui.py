from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from copy import copy
from dataclasses import dataclass
from enum import Enum
from graphlib import CycleError, TopologicalSorter
from typing import TYPE_CHECKING, Any, Literal, Self, cast

from markupsafe import Markup

from .db import label as model_app_label
from .query import Aggregate, Predicate, Query
from .theme import Align, Color, Gap, Justify, Radius, Size, Variant

if TYPE_CHECKING:
    from .db import Model
    from .views import ViewNode

__all__ = [
    "Alert",
    "Attachments",
    "Autocomplete",
    "Badge",
    "Bar",
    "BarChart",
    "BarcodeInput",
    "Button",
    "Card",
    "Checkbox",
    "ClientAction",
    "Col",
    "Component",
    "DatePicker",
    "DatePickerInput",
    "DateRangePicker",
    "Divider",
    "DonutChart",
    "Drawer",
    "Dropzone",
    "FileButton",
    "FileInput",
    "Flex",
    "Grid",
    "Group",
    "Icon",
    "Inline",
    "LayoutNode",
    "Link",
    "Menu",
    "Modal",
    "MultiSelect",
    "NavLink",
    "Number",
    "NumberInput",
    "Pagination",
    "Partial",
    "PartialUpdate",
    "Pivot",
    "PivotTable",
    "Radio",
    "RadioGroup",
    "Save",
    "SegmentedControl",
    "Select",
    "Skeleton",
    "Splitter",
    "Stack",
    "Stat",
    "Switch",
    "TabPanel",
    "Table",
    "Tabs",
    "Text",
    "TextInput",
    "Textarea",
    "Toast",
    "Tooltip",
    "TreeSelect",
    "graph",
    "paths",
]

_UNSET: Any = object()


def _slug_name(text: str) -> str:
    slug = re.sub(r"[^a-z0-9_]+", "_", text.lower()).strip("_")
    return slug or "component"


@dataclass(frozen=True)
class ClientAction:
    """Declarative browser/htmx action (set, clear, show, hide, toggle, refresh)."""

    op: Literal["set", "clear", "show", "hide", "toggle", "refresh"]
    target: Component | str
    value: Any = None

    def to_dict(self) -> dict[str, Any]:
        target_name = self.target.name if isinstance(self.target, Component) else str(self.target)
        payload: dict[str, Any] = {"op": self.op, "target": target_name}
        if self.op == "set":
            payload["value"] = self.value
        return payload


@dataclass(frozen=True)
class PartialUpdate:
    """Server action response descriptor rendered as an htmx 4 `<hx-partial>` (§14.7)."""

    target: Component | str
    html: str = ""
    swap: str = "outerHTML"


def _extract_model_from_queryset(queryset: Any) -> type[Model] | None:
    if queryset is None:
        return None
    descriptions = getattr(queryset, "column_descriptions", None)
    if descriptions:
        entity = descriptions[0].get("entity")
        if isinstance(entity, type):
            return cast("type[Model]", entity)
    return None


class Component:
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

    def __init__(
        self,
        label: str = "",
        *,
        size: Size = _UNSET,
        radius: Radius = _UNSET,
        color: Color = _UNSET,
        keys: Sequence[Component | str] = _UNSET,
        perm: Any = _UNSET,
        required: bool = _UNSET,
        lazy: bool = _UNSET,
        refresh_every: int | None = _UNSET,
        refresh_on: Sequence[str] = _UNSET,
        emit: str | None = _UNSET,
        where: Any = _UNSET,
        data: type[Model] | Query | None = _UNSET,
        queryset: Any = _UNSET,
        template_name: str | None = _UNSET,
        denied: Literal["hide", "placeholder"] = _UNSET,
        icon: str | Component | None = _UNSET,
        title: str | None = _UNSET,
        hidden: bool = _UNSET,
        class_: str = _UNSET,
        **options: Any,
    ) -> None:
        self.label = label
        self.filter_bindings = {}
        attrs: dict[str, Any] = {
            k: v
            for k, v in (
                ("size", size),
                ("radius", radius),
                ("color", color),
                ("keys", keys),
                ("perm", perm),
                ("required", required),
                ("lazy", lazy),
                ("refresh_every", refresh_every),
                ("refresh_on", refresh_on),
                ("emit", emit),
                ("where", where),
                ("data", data),
                ("queryset", queryset),
                ("template_name", template_name),
                ("denied", denied),
                ("icon", icon),
                ("title", title),
                ("hidden", hidden),
                ("class_", class_),
            )
            if v is not _UNSET
        }
        attrs.update(options)
        source = attrs.get("data")
        if isinstance(source, Query):
            self.query = source
            attrs["data"] = source.model
        if attrs.get("queryset") is not None and attrs.get("data") is None:
            inferred = _extract_model_from_queryset(attrs["queryset"])
            if inferred is not None:
                attrs["data"] = inferred
        vars(self).update(attrs)
        self.slots = {k: v for k, v in attrs.items() if isinstance(v, Component)}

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
        if self.data is not None:
            return f"{model_app_label(self.data)}.{self.data.__resource__}.view"
        return None

    # Composable client & reactive interaction helpers (§14.6-14.7)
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
        existing_keys = list(clone.keys)
        for source in bindings.values():
            if source not in existing_keys:
                existing_keys.append(source)
        clone.keys = existing_keys
        return clone


# ---------------------------------------------------------------------------
# Display components (§14)
# ---------------------------------------------------------------------------


class Text(Component):
    text: str = ""
    dimmed: bool = False
    fw: str = ""
    as_tag: str = "p"

    def __init__(
        self,
        text: str = "",
        *,
        dimmed: bool = False,
        fw: str = "",
        as_tag: str = "p",
        **options: Any,
    ) -> None:
        super().__init__(text, text=text, dimmed=dimmed, fw=fw, as_tag=as_tag, **options)


class Icon(Component):
    pass


class Badge(Component):
    variant: Variant = "light"
    drilldown = False

    def __init__(
        self,
        label: str = "",
        *,
        variant: Variant = _UNSET,
        drilldown: bool = _UNSET,
        **options: Any,
    ) -> None:
        if variant is not _UNSET:
            options["variant"] = variant
        if drilldown is not _UNSET:
            options["drilldown"] = drilldown
        super().__init__(label, **options)


class Alert(Component):
    message: str = ""
    variant: Variant = "light"
    dismissible: bool = False

    def __init__(
        self,
        message: str = "",
        *,
        title: str | None = None,
        color: Color = "info",
        variant: Variant = "light",
        dismissible: bool = False,
        **options: Any,
    ) -> None:
        super().__init__(
            title or "",
            message=message,
            title=title,
            color=color,
            variant=variant,
            dismissible=dismissible,
            **options,
        )


class Tooltip(Component):
    content: Component | str = ""
    position: Literal["top", "bottom", "left", "right"] = "top"

    def __init__(
        self,
        label: str,
        *,
        content: Component | str = "",
        position: Literal["top", "bottom", "left", "right"] = "top",
        **options: Any,
    ) -> None:
        super().__init__(label, content=content, position=position, **options)


class Stat(Component):
    lazy = True
    drilldown = True
    prefix: str = ""
    suffix: str = ""
    description: str = ""
    cache_ttl: int | None = None


Number = Stat


class Skeleton(Component):
    height: str = "1rem"
    width: str = "100%"
    circle: bool = False
    lines: int = 1

    def __init__(
        self,
        *,
        height: str = "1rem",
        width: str = "100%",
        circle: bool = False,
        lines: int = 1,
        **options: Any,
    ) -> None:
        super().__init__("", height=height, width=width, circle=circle, lines=lines, **options)


# ---------------------------------------------------------------------------
# Input components (§14)
# ---------------------------------------------------------------------------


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

    def __init__(
        self,
        label: str = "",
        *,
        kind: str = _UNSET,
        field_name: str | None = _UNSET,
        filter: str | None = _UNSET,  # noqa: A002
        placeholder: str = _UNSET,
        description: str = _UNSET,
        show_label: bool = _UNSET,
        debounce: int | None = _UNSET,
        rows: int | None = _UNSET,
        maxlength: int | None = _UNSET,
        readonly: bool = _UNSET,
        disabled: bool = _UNSET,
        **options: Any,
    ) -> None:
        options.update(
            {
                key: value
                for key, value in (
                    ("kind", kind),
                    ("field_name", field_name),
                    ("filter", filter),
                    ("placeholder", placeholder),
                    ("description", description),
                    ("show_label", show_label),
                    ("debounce", debounce),
                    ("rows", rows),
                    ("maxlength", maxlength),
                    ("readonly", readonly),
                    ("disabled", disabled),
                )
                if value is not _UNSET
            }
        )
        if filter is not _UNSET and filter is not None:
            options.setdefault("field_name", f"f.{filter}")
            options.setdefault("emit", "obox:filter")
            effective_kind = options.get("kind", self.kind)
            if (
                debounce is _UNSET
                and effective_kind in ("text", "search", "number", "textarea")
                and not isinstance(
                    self, (Select, DatePicker, DateRangePicker, Switch, Checkbox, FileInput)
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


class Textarea(TextInput):
    kind = "textarea"


class BarcodeInput(TextInput):
    kind = "text"
    icon = "barcode"
    submit_on_scan: bool = False


class Checkbox(TextInput):
    kind = "checkbox"


class Switch(TextInput):
    kind = "checkbox"
    is_switch = True


class DatePicker(TextInput):
    kind = "date"
    mode: Literal["single", "range"] = "single"
    presets: Sequence[str] = ()


DatePickerInput = DatePicker


class DateRangePicker(DatePicker):
    mode: Literal["single", "range"] = "range"
    presets: Sequence[str] = ("this_month", "last_month")


class Select(TextInput):
    kind = "select"
    value = "id"
    text: str | None = None
    options: Sequence[Any] | Mapping[str, str] | type[Enum] = ()

    def __init__(
        self,
        label: str = "",
        *,
        value: str = _UNSET,
        text: str | None = _UNSET,
        options: Sequence[Any] | Mapping[str, str] | type[Enum] = _UNSET,
        **kw: Any,
    ) -> None:
        if "option_label" in kw:
            raise TypeError(
                f"{type(self).__name__}() got unexpected keyword argument 'option_label'; "
                "use 'text'"
            )
        if value is not _UNSET:
            kw["value"] = value
        if text is not _UNSET:
            kw["text"] = text
        if options is not _UNSET:
            kw["options"] = options
        super().__init__(label, **kw)

    def option_columns(self) -> list[str]:
        return list(dict.fromkeys([self.value, self.text or self.value]))


class Radio(Select):
    kind = "radio"
    show_label = True
    option_descriptions: Mapping[str, str] = {}
    default: Any = None


RadioGroup = Radio


class SegmentedControl(Select):
    kind = "radio"
    segmented = True
    option_colors: Mapping[str, str] = {}


class MultiSelect(Select):
    kind = "multiple"

    def value_from_data(self, data: Mapping[str, Any], name: str) -> Any:
        if getlist := getattr(data, "getlist", None):
            return getlist(name)
        return data.get(name, [])


class TreeSelect(MultiSelect):
    kind = "tree"
    group_by: str | Sequence[str] = ()
    nodes: Any = ()
    searchable = True

    def group_columns(self) -> list[str]:
        if isinstance(self.group_by, str):
            return [self.group_by]
        return list(self.group_by)

    def option_columns(self) -> list[str]:
        return list(dict.fromkeys([*self.group_columns(), *super().option_columns()]))


class Autocomplete(Select):
    min_chars = 2
    limit = 20


# ---------------------------------------------------------------------------
# File components (§14, §25)
# ---------------------------------------------------------------------------


class FileInput(TextInput):
    kind = "file"
    accept: Sequence[str] = ()
    multiple: bool = False


class Dropzone(FileInput):
    multiple = True
    max_size: int | str | None = None
    max_count: int | None = None


class FileButton(FileInput):
    variant: Variant = "outline"


class Attachments(Component):
    visible_count: int | None = 2
    compact = False


# ---------------------------------------------------------------------------
# Actions and navigation (§3, §14)
# ---------------------------------------------------------------------------


class Button(Component):
    when: Predicate | None = None
    message: str = ""
    fill: Mapping[str, Any] | tuple[str, str] | None = None
    clear: str | Sequence[str] | None = None
    variant: Variant = "filled"
    client: str | None = None
    onclick: Any = None
    client_actions: list[ClientAction]
    type: Literal["button", "submit", "reset"] = "button"

    def __init__(
        self,
        label: str = "",
        *,
        variant: Variant = _UNSET,
        type: Literal["button", "submit", "reset"] = _UNSET,  # noqa: A002
        when: Predicate | None = _UNSET,
        message: str = _UNSET,
        fill: Mapping[str, Any] | tuple[str, str] | None = _UNSET,
        clear: str | Sequence[str] | None = _UNSET,
        client: str | None = _UNSET,
        onclick: Any = _UNSET,
        **options: Any,
    ) -> None:
        self.client_actions = []
        options.update(
            {
                key: value
                for key, value in (
                    ("variant", variant),
                    ("type", type),
                    ("when", when),
                    ("message", message),
                    ("fill", fill),
                    ("clear", clear),
                    ("client", client),
                    ("onclick", onclick),
                )
                if value is not _UNSET
            }
        )
        super().__init__(label, **options)

    def on_click(self, *actions: ClientAction | Callable[..., Any]) -> Self:
        """Attach client-side actions (set/clear/show/hide/refresh) or a server handler (§14.7)."""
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


class Save(Button):
    type: Literal["button", "submit", "reset"] = "submit"
    destination: str = ""

    def __init__(self, label: str = "", *, destination: str = _UNSET, **options: Any) -> None:
        if destination is not _UNSET:
            options["destination"] = destination
        super().__init__(label, **options)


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
        if not target and not action:
            raise ValueError("Link requires target or action")
        if target and action:
            raise ValueError("Link accepts either target or action, not both")
        super().__init__(**kw)
        self.target = target
        self.action = action
        if initial is not None:
            self.initial = initial


class NavLink(Component):
    href: str = ""
    target: str = ""
    active: bool = False
    badge: str = ""

    def __init__(
        self,
        label: str,
        *,
        href: str = "",
        target: str = "",
        active: bool = False,
        badge: str = "",
        **options: Any,
    ) -> None:
        super().__init__(label, href=href, target=target, active=active, badge=badge, **options)


class Menu(Component):
    """Dual-purpose Menu supporting AppConfig navigation trees (§3) and dropdown menus (§14)."""

    items: list[Any]

    def __init__(
        self,
        title: str = "",
        *,
        icon: str | None = None,
        items: Sequence[Any] = (),
        **options: Any,
    ) -> None:
        super().__init__(title, icon=icon, **options)
        self.title = title
        self.items = list(items)

    @property
    def routes(self) -> list[str]:
        out: list[str] = []
        for item in self.items:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, Menu):
                out.extend(item.routes)
        return out

    def __getitem__(self, children: Any) -> Self:
        if self.items:
            raise TypeError("Menu already has items")
        if isinstance(children, (str, Menu, NavLink, Link)):
            raw_items: list[Any] = [children]
        elif isinstance(children, (list, tuple)):
            raw_items = list(cast("Sequence[Any]", children))
        else:
            raw_items = [children]
        clone = copy(self)
        clone.items = raw_items
        return clone


class Pagination(Component):
    page: int = 1
    total_pages: int = 1
    base_url: str = ""


# ---------------------------------------------------------------------------
# Complex data & overlay components (§14, §23)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Pivot:
    field: str
    cell: str
    order: str | None = None


@dataclass(frozen=True)
class Col:
    predicate: Predicate
    label: str
    labels: tuple[str, str]


class Table(Component):
    fields: Sequence[str | Pivot | Col] = ()
    sortable: Sequence[str] = ()
    row_actions: Sequence[Any] = ()
    page_size = 25


def paths(component: Table) -> Iterator[str]:
    for key in component.fields:
        if isinstance(key, Pivot):
            yield key.field
            yield key.cell
            if key.order:
                yield key.order
        elif isinstance(key, str):
            yield key


class BarChart(Stat):
    x: Any = None
    y: Aggregate | Mapping[str, Aggregate] | None = None
    order: str | None = None
    summary = False


Bar = BarChart


class DonutChart(Stat):
    x: Any = None
    y: Aggregate | None = None
    order: str | None = None


class PivotTable(Stat):
    rows: Sequence[str] = ()
    cols: Sequence[str] = ()
    measures: Mapping[str, Aggregate] = {}
    selectable_rows: Sequence[str] = ()
    selectable_cols: Sequence[str] = ()
    selectable_measures: Sequence[str] = ()
    exportable: bool = True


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
# Layout & Overlay nodes (§14)
# ---------------------------------------------------------------------------


type LayoutLeaf = LayoutNode | Component | Markup | str
type LayoutChild = LayoutLeaf | Literal[False] | Iterable[LayoutChild] | None


def _flatten_children(children: LayoutChild) -> tuple[LayoutLeaf, ...]:
    out: list[LayoutLeaf] = []

    def walk(item: object) -> None:
        if item is None or item is False:
            return
        if isinstance(item, (LayoutNode, Component, str)):
            out.append(item)
            return
        if isinstance(item, Iterable) and not isinstance(item, (bytes, bytearray)):
            for child in cast("Iterable[object]", item):
                walk(child)
            return
        raise TypeError(f"Invalid layout child: {type(item).__name__}")

    walk(children)
    return tuple(out)


class _LayoutMeta(type):
    def __getitem__(cls, children: LayoutChild) -> LayoutNode:
        node: LayoutNode = cls()
        return node[children]


class LayoutNode(metaclass=_LayoutMeta):
    def __init__(self, *, class_: str = "") -> None:
        self.children: tuple[LayoutLeaf, ...] = ()
        self.class_ = class_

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


class Stack(LayoutNode):
    def __init__(
        self,
        *,
        gap: Gap = "md",
        align: Align | None = None,
        justify: Justify | None = None,
        class_: str = "",
    ) -> None:
        super().__init__(class_=class_)
        self.gap: Gap = gap
        self.align: Align | None = align
        self.justify: Justify | None = justify


class Flex(LayoutNode):
    def __init__(
        self,
        *,
        gap: Gap = "sm",
        direction: Literal["row", "column"] = "row",
        align: Align | None = None,
        justify: Justify | None = None,
        wrap: bool = True,
        class_: str = "",
    ) -> None:
        super().__init__(class_=class_)
        self.gap: Gap = gap
        self.direction = direction
        self.align: Align | None = align
        self.justify: Justify | None = justify
        self.wrap = wrap


class Group(LayoutNode):
    def __init__(
        self,
        *,
        gap: Gap = "sm",
        align: Align | None = "center",
        justify: Justify | None = None,
        wrap: bool = True,
        class_: str = "",
    ) -> None:
        super().__init__(class_=class_)
        self.gap: Gap = gap
        self.align: Align | None = align
        self.justify: Justify | None = justify
        self.wrap = wrap


class Grid(LayoutNode):
    def __init__(
        self,
        *,
        cols: int | None = None,
        gap: Gap = "md",
        class_: str = "",
    ) -> None:
        super().__init__(class_=class_)
        if cols is not None and cols < 1:
            raise ValueError("Grid cols must be at least 1")
        self.cols = cols
        self.gap: Gap = gap


class Splitter(LayoutNode):
    def __init__(
        self,
        *,
        orientation: Literal["horizontal", "vertical"] = "horizontal",
        sizes: Sequence[int] = (),
        class_: str = "",
    ) -> None:
        super().__init__(class_=class_)
        self.orientation = orientation
        self.sizes = list(sizes)


class Divider(LayoutNode):
    def __init__(self, *, label: str = "", class_: str = "") -> None:
        super().__init__(class_=class_)
        self.label = label


class Card(LayoutNode):
    def __init__(
        self,
        *,
        title: str = "",
        subtitle: str = "",
        footer: LayoutLeaf | None = None,
        size: Literal["sm", "md", "lg"] | None = None,
        class_: str = "",
    ) -> None:
        super().__init__(class_=class_)
        self.title = title
        self.subtitle = subtitle
        self.footer = footer
        self.size = size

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


class Modal(LayoutNode):
    def __init__(
        self,
        *,
        id: str = "",  # noqa: A002
        title: str = "",
        size: Size = "md",
        closedby: Literal["closerequest", "any", "none"] = "closerequest",
        class_: str = "",
    ) -> None:
        super().__init__(class_=class_)
        self.id = id or f"modal-{_slug_name(title)}"
        self.title = title
        self.size = size
        self.closedby = closedby


class Drawer(LayoutNode):
    def __init__(
        self,
        *,
        id: str = "",  # noqa: A002
        title: str = "",
        position: Literal["left", "right", "top", "bottom"] = "right",
        size: Size = "md",
        class_: str = "",
    ) -> None:
        super().__init__(class_=class_)
        self.id = id or f"drawer-{_slug_name(title)}"
        self.title = title
        self.position = position
        self.size = size


class Toast(Component):
    message: str = ""
    duration: int = 4000

    def __init__(
        self,
        message: str = "",
        *,
        color: Color = "success",
        duration: int = 4000,
        **options: Any,
    ) -> None:
        super().__init__(message, message=message, color=color, duration=duration, **options)


class TabPanel(LayoutNode):
    def __init__(
        self,
        title: str,
        *,
        value: str = "",
        icon: str = "",
        class_: str = "",
    ) -> None:
        super().__init__(class_=class_)
        self.title = title
        self.value = value or title.lower().replace(" ", "-")
        self.icon = icon


class Tabs(LayoutNode):
    def __init__(
        self,
        *,
        default: str = "",
        variant: Literal["tabs", "pills"] = "tabs",
        class_: str = "",
    ) -> None:
        super().__init__(class_=class_)
        self.panels: tuple[TabPanel, ...] = ()
        self.default = default
        self.variant = variant

    def __getitem__(self, children: LayoutChild) -> Self:
        clone = super().__getitem__(children)
        panels: list[TabPanel] = []
        for child in clone.children:
            if not isinstance(child, TabPanel):
                raise TypeError("Tabs children must be TabPanel instances")
            panels.append(child)
        clone.panels = tuple(panels)
        return clone


class Partial(LayoutNode):
    def __init__(self, template_name: str, **context: Any) -> None:
        super().__init__()
        self.template_name = template_name
        self.context = context

    def __getitem__(self, children: LayoutChild) -> Self:
        raise TypeError("Partial does not accept children")

    def has_partial(self) -> bool:
        return True


def graph(*views: type[ViewNode]) -> dict[str, Component]:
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
            child.parent = parent
            child.name = f"{parent.name}--{key}"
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
