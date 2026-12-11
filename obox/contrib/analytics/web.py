import asyncio
import math
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial
from typing import Any
from urllib.parse import urlencode

from babel.numbers import format_currency
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from starlette.responses import HTMLResponse

from obox.apps.registry import Registry
from obox.apps.routes import Route
from obox.contrib.analytics.registry import DashboardPage, DashboardSlot
from obox.contrib.analytics.views import Bar, Donut, Months, Number, Pivot
from obox.core.errors import RequestError, not_found
from obox.core.i18n import gettext_noop
from obox.core.names import url_slug
from obox.query.compiler import Compiler
from obox.query.fields import Fields
from obox.query.state import parse_query
from obox.web.context import Context
from obox.web.grid import dump, field_label
from obox.web.render import Renderer, label

LANES = 4
PANEL_TIMEOUT = 10
TIMEOUT_MESSAGE = gettext_noop("The panel took too long to load.")
GROUP_LIMIT = gettext_noop("Too many groups. Narrow the panel's source data.")
ALL_RECORDS = gettext_noop("All records")


@dataclass(frozen=True, slots=True)
class Cell:
    text: object
    href: str = ""


def total(values: list[Any]) -> Any:
    present = [value for value in values if value is not None]
    return sum(present) if present else None


async def panel_rows(
    slot: DashboardSlot, ctx: Context, registry: Registry, limit: int, months: list[date]
) -> list[tuple[Any, ...]]:
    fields = Fields(ctx, partial(registry.resolve_relation, ctx=ctx, surface="html"))
    dialect = ctx.session.get_bind().dialect.name
    compiler = Compiler(fields, slot.resource, dialect, depth=3)
    operator, name = slot.metric
    by = [{"field": slot.by[0], "interval": "month"}, *slot.by[1:]] if months else list(slot.by)
    state = parse_query({"by": by, "where": slot.where, operator: {name: True}})
    try:
        async with asyncio.timeout(PANEL_TIMEOUT):
            if dialect == "postgresql":
                await ctx.session.execute(
                    text(f"SET LOCAL statement_timeout = {PANEL_TIMEOUT * 1000}")
                )
            conditions = await compiler.conditions_for(state)
            if callable(slot.panel.where):
                conditions.append(slot.panel.where())
            if months:
                panel = slot.panel
                assert isinstance(panel, Bar)
                assert isinstance(panel.x, Months)
                field = slot.resource.columns[panel.x.field].attribute
                conditions.extend((field >= months[0], field < months[-1]))
            statement, _ = await compiler.group(state, conditions)
            result = await ctx.session.execute(statement.limit(limit + 1))
            return [tuple(row) for row in result]
    except TimeoutError as error:
        raise RequestError(504, "DASHBOARD_TIMEOUT", TIMEOUT_MESSAGE) from error
    except DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) == "57014":
            raise RequestError(504, "DASHBOARD_TIMEOUT", TIMEOUT_MESSAGE) from error
        raise


async def dashboard_route(
    route: Route, ctx: Context, renderer: Renderer, registry: Registry
) -> HTMLResponse:
    dashboard = route.dashboard
    assert isinstance(dashboard, DashboardPage)
    if route.action == "dashboard":
        panel_route = next(
            item
            for item in registry.routes
            if item.dashboard is dashboard and item.action == "dashboard_panel"
        )
        return await renderer.page(
            ctx,
            "obox_analytics/dashboard.html",
            ctx.locale.gettext(dashboard.title),
            route=route,
            dashboard=dashboard,
            description=dashboard.description,
            panel_urls={
                name: ctx.url_for(panel_route, panel=url_slug(name)) for name in dashboard.panels
            },
            lanes=LANES,
            client_timeout=(PANEL_TIMEOUT + 2) * 1000,
            label=label,
        )

    name = ctx.request.path_params["panel"]
    slot = dashboard.panels.get(name.replace("-", "_"))
    if "_" in name or slot is None:
        raise not_found()
    panel = slot.panel
    title = ctx.locale.gettext(panel.title or label(name))
    limit = 1000 if isinstance(panel, Pivot) else 12 if isinstance(panel, Donut) else 100
    months: list[date] = []
    if isinstance(panel, Bar) and isinstance(panel.x, Months):
        today = datetime.now(ctx.locale.timezone).date()
        current = 12 * (today.year - 1) + today.month - 1
        months = [
            date(index // 12 + 1, index % 12 + 1, 1)
            for index in range(max(0, current + 1 - panel.x.count), current + 2)
        ]
    result = await panel_rows(slot, ctx, registry, limit, months)
    args: dict[str, Any] = {"title": title, "panel": panel}

    def format_value(value: Any) -> object:
        if value is None:
            return "—"
        if panel.currency:
            return format_currency(value, panel.currency, locale=ctx.locale.locale)
        return ctx.locale.format(value)

    if isinstance(panel, Number):
        args["number"] = format_value(result[0][0])
    elif len(result) > limit:
        args["notice"] = GROUP_LIMIT
    elif not result and (not months or len(slot.by) > 1):
        args["notice"] = gettext_noop("No data.")
    else:
        cells = {(row[0], row[1] if len(slot.by) == 2 else None): row[-1] for row in result}
        if months:
            cells = {
                (date.fromisoformat(x) if isinstance(x, str) else x, y): value
                for (x, y), value in cells.items()
            }
        xs = months[:-1] if months else list(dict.fromkeys(x for x, _ in cells))
        ys = (
            sorted({y for _, y in cells}, key=lambda y: (y is None, y))
            if len(slot.by) > 1
            else [None]
        )
        missing = 0 if months and slot.metric[0] == "_count" else None
        if isinstance(panel, Pivot) and (len(xs) > 50 or len(ys) > 20):
            args["notice"] = GROUP_LIMIT
        else:
            grid = slot.grid if slot.grid and ctx.allows(slot.grid.permission) else None
            assert slot.by
            first_alias = slot.by[0]
            first = next(
                key for key, alias in slot.resource.aliases.items() if alias == first_alias
            )
            metric_label = ctx.locale.gettext("Count" if slot.metric[0] == "_count" else "Sum")

            def group_label(value: Any) -> object:
                return ctx.locale.gettext("(Empty)") if value is None else ctx.locale.format(value)

            def cell(x: Any, y: Any) -> Cell:
                value = cells.get((x, y), missing)
                href = ""
                if grid is not None and (x, y) in cells:
                    group = dict(zip(slot.by, (x, y)[: len(slot.by)], strict=True))
                    where = {"AND": [slot.where, group]} if slot.where else group
                    href = ctx.url_for(grid) + "?" + urlencode({"where": dump(where)})
                return Cell(format_value(value), href)

            if isinstance(panel, Bar) and panel.order == "-y":
                sums = {x: total([cells.get((x, y)) for y in ys]) for x in xs}

                def rank(x: Any) -> tuple[bool, Any]:
                    value = sums[x]
                    if value is None or not math.isfinite(value):
                        return True, 0
                    return False, -value

                xs.sort(key=rank)
            labels = [f"{x:%m/%Y}" if months else group_label(x) for x in xs]
            args.update(
                heading=ctx.locale.gettext(field_label(slot.resource, first)),
                columns=[group_label(y) for y in ys] if len(slot.by) == 2 else [metric_label],
                rows=[
                    (caption, [cell(x, y) for y in ys])
                    for x, caption in zip(xs, labels, strict=True)
                ],
            )
            if isinstance(panel, (Bar, Donut)) and grid is not None:
                def drill_url(group: dict[str, Any]) -> str:
                    where = (
                        {"AND": [slot.where, group]}
                        if slot.where and group
                        else slot.where or group
                    )
                    return ctx.url_for(grid) + "?" + urlencode(
                        {"where": dump(where), "dashboard_modal": "1"}
                    )

                args["tabs"] = [
                    *(
                        {"label": caption, "url": drill_url({first_alias: x})}
                        for x, caption in zip(xs, labels, strict=True)
                    ),
                    {"label": ctx.locale.gettext(ALL_RECORDS), "url": drill_url({})},
                ]
            if isinstance(panel, Pivot) and panel.totals:
                args["grand_total"] = format_value(total(list(cells.values())))
                if panel.columns is not None:
                    args["row_totals"] = [
                        format_value(total([cells.get((x, y)) for y in ys])) for x in xs
                    ]
                    args["column_totals"] = [
                        format_value(total([cells.get((x, y)) for x in xs])) for y in ys
                    ]
            if isinstance(panel, (Bar, Donut)):
                values = [
                    [
                        float(value) if (value := cells.get((x, y), missing)) is not None else None
                        for x in xs
                    ]
                    for y in ys
                ]
                numbers = [value for series in values for value in series if value is not None]
                if any(not math.isfinite(value) for value in numbers):
                    args["chart_notice"] = gettext_noop("The chart contains a non-finite value.")
                elif isinstance(panel, Donut) and any(value < 0 for value in numbers):
                    args["chart_notice"] = gettext_noop("Donut charts require non-negative values.")
                elif not numbers or (isinstance(panel, Donut) and not any(numbers)):
                    args["chart_notice"] = gettext_noop("No data.")
                else:
                    args["chart"] = {
                        "type": "doughnut" if isinstance(panel, Donut) else "bar",
                        "labels": labels,
                        "stacked": isinstance(panel, Bar) and panel.stacked,
                        "datasets": [
                            {
                                "label": caption,
                                "data": series,
                                "backgroundColor": panel.colors.get(str(y))
                                if isinstance(panel, Bar)
                                else None,
                            }
                            for caption, series, y in zip(args["columns"], values, ys, strict=True)
                        ],
                    }
    html = await renderer.fragment("obox_analytics/dashboard_panel.html", ctx=ctx, **args)
    return renderer.html(html, ctx.locale)


async def dashboard_error(
    route: Route, ctx: Context, renderer: Renderer, status: int
) -> HTMLResponse:
    dashboard = route.dashboard
    assert isinstance(dashboard, DashboardPage)
    name = ctx.request.path_params["panel"]
    slot = dashboard.panels.get(name.replace("-", "_"))
    title = (slot.panel.title if slot else "") or label(name)
    html = await renderer.fragment(
        "obox_analytics/dashboard_error.html",
        ctx=ctx,
        title=title,
        request_id=ctx.request.state.obox_request_id,
        message={
            403: "You do not have permission for this action",
            404: gettext_noop("Panel not found."),
            504: TIMEOUT_MESSAGE,
        }.get(status, gettext_noop("Could not load the panel.")),
        retry=status not in (403, 404),
    )
    response = renderer.html(html, ctx.locale, status=status)
    response.headers["X-Obox-Panel-Error"] = "1"
    return response
