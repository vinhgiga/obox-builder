from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from obox.views import AppPage

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.sql.elements import ColumnElement

    from obox.views import ModelView

ANALYTICS_APP = "obox.contrib.analytics"


@dataclass(frozen=True, slots=True)
class Count:
    pass


@dataclass(frozen=True, slots=True)
class Sum:
    field: str


type Metric = Count | Sum
type Scalar = str | int | float | bool | None


@dataclass(frozen=True, slots=True)
class Months:
    """A rolling window of calendar months, including the current month."""

    field: str
    count: int = 12


@dataclass(frozen=True, slots=True, kw_only=True)
class Panel:
    """A panel uses resource filters or an application-defined SQL predicate."""

    title: str = ""
    source: type[ModelView[Any]] | None = None
    where: dict[str, Scalar] | Callable[[], ColumnElement[bool]] = field(
        default_factory=dict[str, Scalar]
    )
    currency: str | None = None


@dataclass(frozen=True, slots=True)
class Number(Panel):
    value: Metric


@dataclass(frozen=True, slots=True, kw_only=True)
class Bar(Panel):
    x: str | Months
    y: Metric
    series: str | None = None
    stacked: bool = False
    order: Literal["x", "-y"] = "x"
    drill: bool = True
    colors: dict[str, str] = field(default_factory=dict[str, str])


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


class Dashboard(AppPage):
    provider = ANALYTICS_APP
    name: ClassVar[str] = ""
    title: ClassVar[str] = ""
    description: ClassVar[str] = ""
    source: ClassVar[type[ModelView[Any]] | None] = None
    layout: ClassVar[list[str | tuple[str, ...]]] = []
