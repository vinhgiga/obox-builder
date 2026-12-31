from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from copy import copy
from dataclasses import dataclass
from enum import Enum
from graphlib import CycleError, TopologicalSorter
from typing import TYPE_CHECKING, Any, Literal, Self, cast

from markupsafe import Markup

from .db import label
from .query import Aggregate, Predicate, Query
from .theme import Align, Color, Gap, Justify, Radius, Size, Variant

if TYPE_CHECKING:
    from .db import Model
    from .views import ViewNode

__all__ = [
    "Attachments",
    "Autocomplete",
    "Badge",
    "Bar",
    "Button",
    "Card",
    "Col",
    "Component",
    "DatePickerInput",
    "FileInput",
    "Grid",
    "Group",
    "Icon",
    "Inline",
    "LayoutNode",
    "Link",
    "MultiSelect",
    "Number",
    "NumberInput",
    "Partial",
    "Pivot",
    "RadioGroup",
    "Save",
    "SegmentedControl",
    "Select",
    "Stack",
    "Switch",
    "TabPanel",
    "Table",
    "Tabs",
    "TextInput",
    "Textarea",
    "TreeSelect",
    "graph",
    "paths",
]

_UNSET: Any = object()


class Component:
    parent: Component | None = None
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
    query: Query | None = None
    denied: Literal["hide", "placeholder"] = "hide"
    icon: str | Component | None = None
    title: str | None = None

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
        template_name: str | None = _UNSET,
        denied: Literal["hide", "placeholder"] = _UNSET,
        icon: str | Component | None = _UNSET,
        title: str | None = _UNSET,
        **options: Any,
    ):
        self.label = label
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
                ("template_name", template_name),
                ("denied", denied),
                ("icon", icon),
                ("title", title),
            )
            if v is not _UNSET
        }
        attrs.update(options)
        source = attrs.get("data")
        if isinstance(source, Query):
            self.query = source
            attrs["data"] = source.model
        vars(self).update(attrs)
        self.slots = {k: v for k, v in attrs.items() if isinstance(v, Component)}

    def __set_name__(self, owner: type, name: str):
        self.name = name

    def __call__(self, label: str = _UNSET, **overrides: Any) -> Self:
        clone = copy(self)
        if label is not _UNSET:
            clone.label = label
        if overrides:
            vars(clone).update(overrides)
            clone.slots = {
                **clone.slots,
                **{k: v for k, v in overrides.items() if isinstance(v, Component)},
            }
        return clone

    def permission(self):
        if hasattr(self, "perm"):
            return self.perm
        if self.data is not None:
            return f"{label(self.data)}.{self.data.__source__}.list"
        return None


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
        **options: Any,
    ):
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
                and not isinstance(self, (Select, DatePickerInput, Switch, FileInput))
            ):
                options["debounce"] = 300
        super().__init__(label, **options)

    def value_from_data(self, data: Mapping[str, Any], name: str) -> Any:
        return data.get(name)


class NumberInput(TextInput):
    kind = "number"


class FileInput(TextInput):
    pass


class DatePickerInput(TextInput):
    kind = "date"
    mode: Literal["single", "range"] = "single"
    presets: Sequence[str] = ()


class Switch(TextInput):
    kind = "checkbox"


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
    ):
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


class RadioGroup(Select):
    kind = "radio"
    show_label = True
    option_descriptions: Mapping[str, str] = {}
    default: Any = None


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
    ):
        if variant is not _UNSET:
            options["variant"] = variant
        if drilldown is not _UNSET:
            options["drilldown"] = drilldown
        super().__init__(label, **options)


class Button(Component):
    when: Predicate | None = None
    message: str = ""
    fill: Mapping[str, Any] | tuple[str, str] | None = None
    clear: str | Sequence[str] | None = None
    variant: Variant = "filled"
    client: str | None = None
    onclick: Any = None
    selection = False
    form: type[ViewNode] | None = None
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
        selection: bool = _UNSET,
        form: type[ViewNode] | None = _UNSET,
        **options: Any,
    ):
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
                    ("selection", selection),
                    ("form", form),
                )
                if value is not _UNSET
            }
        )
        super().__init__(label, **options)


class Save(Button):
    type: Literal["button", "submit", "reset"] = "submit"
    destination: str = ""

    def __init__(self, label: str = "", *, destination: str = _UNSET, **options: Any):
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
    ):
        if not target and not action:
            raise ValueError("Link requires target or action")
        if target and action:
            raise ValueError("Link accepts either target or action, not both")
        super().__init__(**kw)
        self.target = target
        self.action = action
        if initial is not None:
            self.initial = initial


class Table(Component):
    fields: Sequence[str | Pivot | Col] = ()
    sortable: Sequence[str] = ()
    row_actions: Sequence[Any] = ()
    page_size = 25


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


def paths(component: Table):
    for key in component.fields:
        if isinstance(key, Pivot):
            yield key.field
            yield key.cell
            if key.order:
                yield key.order
        elif isinstance(key, str):
            yield key


class Number(Component):
    lazy = True
    drilldown = True


class Bar(Number):
    x: Any
    y: Aggregate | Mapping[str, Aggregate]
    order: str | None = None
    summary = False


class Inline(Component):
    dynamic = False
    headers: Sequence[str] = ()
    columns: str = ""
    readonly_fields: Sequence[str] = ()
    fields: Sequence[str]
    widgets: dict[str, Any] = {}

    def __init__(self, relation: str, **kw: Any):
        super().__init__(**kw)
        self.relation = relation


class Attachments(Component):
    visible_count: int | None = 2
    compact = False


class SegmentedControl(Select):
    kind = "radio"
    segmented = True
    option_colors: Mapping[str, str] = {}


class Textarea(TextInput):
    kind = "textarea"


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
    def __init__(self, *, class_: str = ""):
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
    ):
        super().__init__(class_=class_)
        self.gap: Gap = gap
        self.align: Align | None = align
        self.justify: Justify | None = justify


class Group(LayoutNode):
    def __init__(
        self,
        *,
        gap: Gap = "sm",
        align: Align | None = "center",
        justify: Justify | None = None,
        wrap: bool = True,
        class_: str = "",
    ):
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
    ):
        super().__init__(class_=class_)
        if cols is not None and cols < 1:
            raise ValueError("Grid cols must be at least 1")
        self.cols = cols
        self.gap: Gap = gap


class Card(LayoutNode):
    def __init__(
        self,
        *,
        title: str = "",
        subtitle: str = "",
        footer: LayoutLeaf | None = None,
        size: Literal["sm", "md", "lg"] | None = None,
        class_: str = "",
    ):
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


class TabPanel(LayoutNode):
    def __init__(
        self,
        title: str,
        *,
        value: str = "",
        icon: str = "",
        class_: str = "",
    ):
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
    ):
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
    def __init__(self, template_name: str, **context: Any):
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
