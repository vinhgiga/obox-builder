from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, cast

from obox.apps.routes import Route
from obox.contrib.analytics.views import Bar, Count, Dashboard, Donut, Months, Number, Pivot, Sum
from obox.core.errors import RequestError
from obox.core.names import IDENTIFIER, snake_case
from obox.query.compiler import NUMERIC
from obox.query.operators import value_as

if TYPE_CHECKING:
    from obox.apps.routes import InstalledApp, ModelPage
    from obox.contrib.analytics.views import DashboardPanel
    from obox.query.state import Json
    from obox.resource.meta import Resource

PANEL_PATH = "/panel/{panel}"


@dataclass(frozen=True, slots=True)
class DashboardSlot:
    panel: DashboardPanel
    resource: Resource
    by: tuple[str, ...]
    metric: tuple[str, str]
    where: Json
    grid: Route | None


@dataclass(frozen=True, slots=True)
class DashboardPage:
    path: str
    title: str
    description: str
    layout: list[tuple[str, ...]]
    panels: dict[str, DashboardSlot]


def dashboard_routes(
    app: InstalledApp, view: object, pages: list[ModelPage], routes: list[Route]
) -> list[Route]:
    if not isinstance(view, type) or not issubclass(view, Dashboard):
        raise ValueError(f"{app.label}: pages requires Dashboard subclasses")
    name = view.name or snake_case(view.__name__.removesuffix("Dashboard"))
    key = f"{app.label}.{name}"
    if not IDENTIFIER.fullmatch(name) or any(
        page.app is app and page.name == name for page in pages
    ):
        raise ValueError(f"Invalid or duplicate dashboard {key}")
    attributes = {k: v for base in reversed(view.__mro__) for k, v in vars(base).items()}
    panels = {
        k: bind_dashboard_panel(app, view, v, f"{key}.{k}", pages, routes)
        for k, v in attributes.items()
        if isinstance(v, (Number, Bar, Donut, Pivot))
    }
    layout: list[tuple[str, ...]] = []
    for row in cast("list[object]", view.layout):
        if isinstance(row, str):
            layout.append((row,))
        elif (
            isinstance(row, tuple)
            and row
            and all(isinstance(item, str) for item in cast("tuple[object, ...]", row))
        ):
            layout.append(cast("tuple[str, ...]", row))
        else:
            raise ValueError(f"{key}: layout requires panel names or tuples of panel names")
    names = [panel for row in layout for panel in row]
    if (
        not names
        or len(names) != len(panels)
        or set(names) != panels.keys()
        or any(not IDENTIFIER.fullmatch(k) for k in panels)
    ):
        raise ValueError(f"{key}: layout must contain each named panel exactly once")
    path = app.page_path(name)
    page = DashboardPage(
        path,
        view.title or name.replace("_", " ").title(),
        view.description,
        layout,
        panels,
    )
    return [
        Route("GET", path + suffix, "html", action, f"{key}.view", app=app, dashboard=page)
        for suffix, action in [("", "dashboard"), (PANEL_PATH, "dashboard_panel")]
    ]


def bind_dashboard_panel(
    app: InstalledApp,
    view: type[Dashboard],
    panel: DashboardPanel,
    key: str,
    pages: list[ModelPage],
    routes: list[Route],
) -> DashboardSlot:
    source = panel.source or view.source
    page = next((page for page in pages if page.view is source), None)
    if page is None or (page.app is not app and page.app.name not in app.config.depends_on):
        raise ValueError(f"{key}: source must be a registered ModelView in the app or depends_on")
    resource = page.resource
    months = panel.x if isinstance(panel, Bar) and isinstance(panel.x, Months) else None
    fields: tuple[str, ...] = ()
    if isinstance(panel, Bar):
        if panel.order not in ("x", "-y") or (panel.stacked and panel.series is None):
            raise ValueError(f"{key}: invalid bar order or missing series for stacked bars")
        x = panel.x.field if isinstance(panel.x, Months) else panel.x
        fields = (x,) if panel.series is None else (x, panel.series)
        if months is not None and not 1 <= months.count <= 100:
            raise ValueError(f"{key}: month count must be between 1 and 100")
    elif isinstance(panel, Donut):
        fields = (panel.by,)
    elif isinstance(panel, Pivot):
        fields = (panel.rows,) if panel.columns is None else (panel.rows, panel.columns)
    if len(set(fields)) != len(fields):
        raise ValueError(f"{key}: group fields must be distinct")

    grid = None
    if (
        not isinstance(panel, Number)
        and panel.drill
        and page.grids
        and months is None
        and not callable(panel.where)
    ):
        target = "" if "" in page.grids else next(iter(page.grids))
        grid = next(
            route
            for route in routes
            if route.page is page
            and route.grid == target
            and route.method == "GET"
            and route.surface == "html"
            and route.action == "list"
        )

    def check(name: str, operation: str, kinds: set[type[Any]] | None = None) -> Any:
        column = resource.columns.get(name)
        if (
            column is None
            or name not in resource.aliases
            or name in resource.hidden
            or name not in resource.allowed[operation]
            or (
                kinds is not None
                and column.python_type not in kinds
                and not (
                    str in kinds
                    and isinstance(column.python_type, type)
                    and issubclass(column.python_type, str)
                )
            )
        ):
            raise ValueError(f"{key}: {name!r} is not a supported {operation} field")
        return column.python_type

    for name in fields:
        check(
            name,
            "group",
            {date} if months is not None and name == months.field else {str, int, bool},
        )
        if grid is not None:
            check(name, "filter")
    metric = cast(object, panel.y if isinstance(panel, Bar) else panel.value)
    if isinstance(metric, Sum):
        check(metric.field, "group", NUMERIC)
        aggregate = ("_sum", resource.public_name(metric.field))
    elif isinstance(metric, Count):
        aggregate = ("_count", "_all")
    else:
        raise ValueError(f"{key}: metric must be Count or Sum")
    if panel.currency is not None and not re.fullmatch(r"[A-Z]{3}", panel.currency):
        raise ValueError(f"{key}: currency must be a three-letter uppercase code")
    where: Json = {}
    for name, value in ({} if callable(panel.where) else panel.where).items():
        kind = check(name, "filter")
        try:
            value_as(value, kind, name, strict=True)
        except RequestError as error:
            raise ValueError(f"{key}: invalid filter value for {name!r}") from error
        where[resource.public_name(name)] = {"equals": value}
    return DashboardSlot(
        panel, resource, tuple(map(resource.public_name, fields)), aggregate, where, grid
    )
