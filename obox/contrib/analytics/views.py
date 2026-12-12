from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from obox.views import BaseView

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.sql.elements import ColumnElement

    from obox.apps.registry import Registry
    from obox.apps.routes import InstalledApp, Route
    from obox.views import ModelView

ANALYTICS_APP = "analytics"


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


class Dashboard(BaseView):
    title: ClassVar[str] = ""
    description: ClassVar[str] = ""
    source: ClassVar[type[ModelView[Any]] | None] = None
    layout: ClassVar[list[str | tuple[str, ...]]] = []

    @classmethod
    def bind_routes(cls, registry: Registry, app: InstalledApp) -> list[Route]:
        from obox.contrib.analytics.registry import dashboard_routes

        if not any(installed.name == ANALYTICS_APP for installed in registry.apps):
            raise ValueError(f"{app.name}: routes requires {ANALYTICS_APP} in Settings.apps")
        return dashboard_routes(app, cls, registry.pages)
