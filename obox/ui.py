from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import copy
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .db import Model
    from .forms import BulkForm
    from .views import ViewNode

from .db import label
from .query import Aggregate, Predicate, Query


class Component:
    parent: Component | None = None
    template_name: str | None = None
    size = "md"
    radius = "sm"
    color = "primary"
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
    denied = "hide"

    def __init__(self, label: str = "", **options: Any):
        self.label = label
        source = options.get("data")
        if isinstance(source, Query):
            self.query = source
            options["data"] = source.model
        vars(self).update(options)
        self.slots = {k: v for k, v in options.items() if isinstance(v, Component)}

    def __set_name__(self, owner: type, name: str):
        self.name = name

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
    placeholder = ""
    description = ""
    show_label = False

    def value_from_data(self, data: Mapping[str, Any], name: str) -> Any:
        return data.get(name)


class NumberInput(TextInput):
    kind = "number"


class FileInput(TextInput):
    pass


class DatePickerInput(TextInput):
    kind = "date"
    mode = "single"
    presets: Sequence[str] = ()


class Switch(TextInput):
    kind = "checkbox"


class Select(TextInput):
    kind = "select"
    value = "id"
    options: Sequence[Any] | Mapping[str, str] = ()

    def option_columns(self) -> list[str]:
        label = getattr(self, "option_label", self.label)
        return list(dict.fromkeys([self.value, label or self.value]))


class RadioGroup(Select):
    kind = "radio"
    show_label = True
    option_label = ""
    option_descriptions: Mapping[str, str] = {}
    default: Any = None


class MultiSelect(Select):
    kind = "multiple"

    def value_from_data(self, data: Mapping[str, Any], name: str) -> Any:
        if getlist := getattr(data, "getlist", None):
            return getlist(name)
        return data.get(name, [])


class Autocomplete(Select):
    min_chars = 2
    limit = 20


class Icon(Component):
    pass


class Badge(Component):
    variant = "light"
    drilldown = False


class Button(Component):
    when: Predicate | None = None
    fill: tuple[str, str] | None = None
    variant = "filled"
    client = None
    onclick: Any = None
    selection = False
    form: type[BulkForm] | None = None
    type = "button"


class Save(Button):
    type = "submit"
    destination: str = ""


class Link(Button):
    initial: dict[str, str] = {}

    def __init__(self, target: str, **kw: Any):
        super().__init__(**kw)
        self.target = target


class Table(Component):
    fields: Sequence[str | Pivot | Col] = ()
    row_actions = ()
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


class PivotTable(Table):
    pass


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
    order = None
    summary = False


class Card(Component):
    content = ""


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
