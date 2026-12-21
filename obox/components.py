from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import Context
    from .ui import Component
from datetime import date, timedelta
from types import SimpleNamespace

from fastapi import HTTPException
from fastapi.responses import HTMLResponse
from markupsafe import Markup

from . import ui
from .core import call
from .i18n import gettext_noop
from .query import Bucket, Count, Query, field, loaders, where
from .screens import link, render, value


def dependencies(c: Component):
    return [k if isinstance(k, str) else k.name for k in c.keys]


def permitted(ctx: Context, c: Component, nodes: dict[str, Component]) -> bool:
    return ctx.has_perm(c.permission()) and all(
        permitted(ctx, nodes[k], nodes) for k in dependencies(c)
    )


def read(ctx: Context, c: Component):
    p = ctx.params
    if isinstance(c, ui.MultiSelect):
        return p.getlist(c.name)
    if isinstance(c, ui.DatePickerInput) and c.mode == "range":
        start, end = [p.get(c.name + "-" + key) for key in ("start", "end")]
        if not start or not end:
            return None
        if date.fromisoformat(start) > date.fromisoformat(end):
            raise ValueError("range")
        return SimpleNamespace(start=start, end=end)
    raw = p.get(c.name)
    if isinstance(c, ui.NumberInput) and raw:
        return float(raw)
    if isinstance(c, ui.Switch):
        return raw == "on"
    return raw


def bucket(key: Any, x: Any):
    if not isinstance(key, Bucket):
        return {key: x}
    start = date.fromisoformat(x + {"year": "-01-01", "month": "-01", "day": ""}[key.unit])
    end = start + timedelta(days=1)
    if key.unit == "month":
        end = (start + timedelta(days=32)).replace(day=1)
    if key.unit == "year":
        end = start.replace(year=start.year + 1)
    return {key.field: {"gte": start, "lt": end}}


async def data(
    ctx: Context, c: Component, params: SimpleNamespace, options: bool
) -> dict[str, Any]:
    m = c.data
    condition = await call(c.where, ctx, params) if callable(c.where) else c.where
    if c.query and c.query.where:
        condition = {"AND": [c.query.where, condition]}
    if isinstance(c, ui.Select):
        if not m:
            return {"options": [(x, x) for x in c.options]}
        cols = list(dict.fromkeys([c.value, c.label or c.value]))
        stmt = (
            Query(
                m,
                select=cols,
                where=condition,
                order_by=cols,
                search=c.query.search if c.query else None,
            )
            .compile(ctx)
            .distinct()
        )
        if isinstance(c, ui.Autocomplete):
            term = ctx.params.get("q", ctx.params.get(c.name, ""))
            if not options or len(term) < c.min_chars:
                return {"options": []}
            stmt = stmt.where(field(m, cols[-1]).icontains(term, autoescape=True)).limit(c.limit)
        return {"options": [(r[0], r[-1]) for r in await ctx.db.execute(stmt)]}
    if m is None:
        handler = getattr(c, "render", None)
        return {"custom": await call(handler, ctx, params)} if handler else {}
    if isinstance(c, ui.Bar):
        aggregates = dict(c.y) if isinstance(c.y, Mapping) else {"y": c.y}
        stmt = Query(
            m,
            group_by=[c.x],
            aggregates=aggregates,
            where=condition,
            order_by=[c.order] if c.order else [getattr(c.x, "field", c.x)],
        ).compile(ctx)
        if c.query and c.query.aggs:
            stmt = c.query.compile(ctx).where(where(m, condition, ctx))
        rows = list(await ctx.db.execute(stmt))
        if isinstance(c.y, Mapping):
            colors = ("#4385f5", "#176757", "#d97706", "#7c3aed")
            urls = [
                [
                    link(
                        ctx,
                        m,
                        "list",
                        where={
                            "AND": [
                                condition or {},
                                aggregate.where or {},
                                bucket(c.x, row[0]),
                            ]
                        },
                    )
                    if c.drilldown
                    else None
                    for row in rows
                ]
                for aggregate in aggregates.values()
            ]
            return {
                "points": {
                    "labels": [str(row[0]) for row in rows],
                    "datasets": [
                        {
                            "label": label,
                            "data": [row[index + 1] for row in rows],
                            "backgroundColor": colors[index % len(colors)],
                            "borderRadius": 4,
                            "maxBarThickness": 72,
                        }
                        for index, label in enumerate(aggregates)
                    ],
                    "urls": urls,
                }
            }
        points: list[list[Any]] = []
        for x, y in rows:
            url = (
                link(ctx, m, "list", where={"AND": [condition or {}, bucket(c.x, x)]})
                if c.drilldown
                else None
            )
            points.append([str(x), y, url])
        return {"points": points}
    if isinstance(c, ui.Number):
        query = (
            c.query
            if c.query and c.query.aggs
            else Query(m, aggregates={"n": Count()}, search=c.query.search if c.query else None)
        )
        statement = query.compile(ctx).where(where(m, condition, ctx))
        key = (m, repr(condition), id(c.query))
        if key not in ctx.memo:
            ctx.memo[key] = await ctx.db.scalar(statement)
        n = ctx.memo[key]
        return {
            "number": n,
            "url": link(ctx, m, "list", where=condition or {}) if c.drilldown else None,
        }
    if isinstance(c, ui.Table):
        page = max(1, int(ctx.params.get(c.name + "_page", 1)))
        offset = (page - 1) * c.page_size
        if c.query and (c.query.fields or c.query.aggs):
            stmt = (
                c.query.compile(ctx)
                .where(where(m, condition, ctx))
                .limit(c.page_size + 1)
                .offset(offset)
            )
            data_rows = await ctx.db.execute(stmt)
            names_selected = list(data_rows.keys())
            records_selected = list(data_rows)
            return {
                "headers": names_selected,
                "rows": [(None, list(row)) for row in records_selected[: c.page_size]],
                "page": page,
                "more": len(records_selected) > c.page_size,
            }
        paths = list(ui.paths(c))
        flags = [key for key in c.fields if isinstance(key, ui.Col)]
        stmt = (
            (c.query.compile(ctx) if c.query else ctx.q(m))
            .where(where(m, condition, ctx))
            .options(*loaders(m, paths))
            .order_by(m.id)
            .offset((page - 1) * c.page_size)
            .limit(c.page_size + 1)
        )
        for col in flags:
            stmt = stmt.add_columns(col.predicate.sql(m, ctx))
        records = list(await ctx.db.execute(stmt))
        more = len(records) > c.page_size
        records = records[: c.page_size]
        headers: list[str] = []
        cells: list[list[Any]] = [[] for _ in records]
        for key in c.fields:
            if isinstance(key, ui.Pivot):
                rel, attr = key.field.split(".", 1)
                order = (key.order or key.field).split(".", 1)[1]
                cell = key.cell.split(".", 1)[1]
                order_by_name: dict[str, Any] = {}
                lookup: list[dict[str, Any]] = []
                for obj, *_ in records:
                    row: dict[str, Any] = {}
                    for child in getattr(obj, rel):
                        title = value(child, attr)
                        order_by_name[title] = value(child, order)
                        row[title] = value(child, cell)
                    lookup.append(row)
                names = sorted(order_by_name, key=order_by_name.__getitem__)
                headers.extend(names)
                for values, items in zip(cells, lookup, strict=True):
                    values.extend(items.get(n, "") for n in names)
            elif isinstance(key, ui.Col):
                headers.append(key.label)
                index = flags.index(key) + 1
                for values, record in zip(cells, records, strict=True):
                    values.append(key.labels[0 if record[index] else 1])
            else:
                headers.append(key)
                for values, record in zip(cells, records, strict=True):
                    values.append(value(record[0], key))
        result = [
            (link(ctx, m, "read", row[0].id), values)
            for row, values in zip(records, cells, strict=True)
        ]
        return {"rows": result, "headers": headers, "page": page, "more": more}
    if handler := getattr(c, "render", None):
        return {"custom": await call(handler, ctx, params)}
    return {}


async def component(
    ctx: Context, c: Component, nodes: dict[str, Component], partial: bool, options: bool = False
):
    keys = dependencies(c)
    buttons = [k for k in keys if isinstance(nodes[k], ui.Button)]
    inputs = [k for k in keys if k not in buttons]
    values = SimpleNamespace(**{k: read(ctx, nodes[k]) for k in inputs})
    missing = [k for k in inputs if nodes[k].required and not getattr(values, k)]
    waiting = bool(missing or (buttons and not partial))
    if missing and buttons and partial:
        html = ctx.render("errors.html", missing=missing)
        return HTMLResponse(html, 422, headers={"HX-Reswap": "none"})
    triggers = ["obox:refresh"]
    if c.lazy and not partial and not buttons:
        triggers.append("load")
    if c.refresh_every:
        triggers.append(f"every {c.refresh_every}s [!document.hidden]")
    triggers.extend("click from:#c-" + k for k in buttons)
    if not buttons:
        triggers.extend("obox:change-" + k + " from:body" for k in inputs)
    params = {} if waiting or (c.lazy and not partial) else await data(ctx, c, values, options)
    return Markup(  # noqa: S704 - autoescaped Jinja component
        ctx.render(
            "component.html",
            c=c,
            kind=type(c).__name__,
            waiting=waiting,
            lazy=c.lazy and not partial,
            triggers=", ".join(triggers),
            include=",".join("#c-" + k for k in inputs),
            options_only=options,
            **params,
        )
    )


async def page(ctx: Context):
    nodes = ctx.reg.nodes[ctx.spec.view]
    name = ctx.request.path_params.get("component")
    if name:
        c = nodes.get(name)
        options = ctx.request.url.path.endswith("/options")
        if not c or (options and not isinstance(c, ui.Autocomplete)):
            raise HTTPException(404)
        if not permitted(ctx, c, nodes):
            raise HTTPException(403)
        result = await component(ctx, c, nodes, True, options)
        return result if isinstance(result, HTMLResponse) else HTMLResponse(result)
    parts = {}
    for k, c in nodes.items():
        parts[k] = (
            await component(ctx, c, nodes, False)
            if permitted(ctx, c, nodes)
            else (
                ctx.locale.gettext(gettext_noop("You do not have permission"))
                if c.denied == "placeholder"
                else ""
            )
        )
    extra: dict[str, Any] = await call(getattr(ctx.spec.view, "context", None), ctx) or {}
    return render(ctx, "page.html", c=parts, **extra)
