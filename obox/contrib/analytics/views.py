from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Literal

if TYPE_CHECKING:
    from obox.views import ModelView


@dataclass(frozen=True, slots=True)
class Count:
    pass


@dataclass(frozen=True, slots=True)
class Sum:
    field: str


type Metric = Count | Sum
type Scalar = str | int | float | bool | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Panel:
    title: str = ""
    source: type[ModelView[Any]] | None = None
    where: dict[str, Scalar] = field(default_factory=dict[str, Scalar])
    currency: str | None = None


@dataclass(frozen=True, slots=True)
class Number(Panel):
    value: Metric


@dataclass(frozen=True, slots=True, kw_only=True)
class Bar(Panel):
    x: str
    y: Metric
    series: str | None = None
    stacked: bool = False
    order: Literal["x", "-y"] = "x"
    drill: bool = True


@dataclass(frozen=True, slots=True, kw_only=True)
class Donut(Panel):
    by: str
    value: Metric
    drill: bool = True


@dataclass(frozen=True, slots=True, kw_only=True)
class Pivot(Panel):
    rows: str
    value: Metric
    columns: str | None = None
    totals: bool = True
    drill: bool = True


type DashboardPanel = Number | Bar | Donut | Pivot


class Dashboard:
    name: ClassVar[str] = ""
    title: ClassVar[str] = ""
    source: ClassVar[type[ModelView[Any]] | None] = None
    layout: ClassVar[list[str | tuple[str, ...]]] = []
