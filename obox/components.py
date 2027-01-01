from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from markupsafe import Markup, escape
from sqlalchemy import String, inspect, or_, update
from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, Response

from . import theme, ui
from .core import call
from .db import Choices, Model
from .i18n import gettext_noop
from .query import (
    Bucket,
    Count,
    Predicate,
    Query,
    coerce,
    compile_guard,
    field,
    loaders,
    path,
    where,
)
from .screens import fields, link, related_route, value
from .uploads import is_attachment
from .views import CreatePage, DeletePage, Page, View, field_names, uses_layout

if TYPE_CHECKING:
    from .core import Context
    from .ui import Component
    from .views import RouteSpec, ViewNode

__all__ = [
    "build_tree",
    "component",
    "data",
    "dependencies",
    "node_context",
    "part",
    "partial",
    "permitted",
    "read",
    "render_layout",
    "render_partials",
    "tree_values",
    "visible",
]

_UNSET: Any = object()


def dependencies(c: Component) -> list[str]:
    return [k if isinstance(k, str) else k.name for k in c.keys]


def permitted(ctx: Context, c: Component, nodes: dict[str, Component]) -> bool:
    if c.parent and not permitted(ctx, c.parent, nodes):
        return False
    return ctx.has_perm(c.permission()) and all(
        permitted(ctx, nodes[k], nodes) for k in dependencies(c)
    )


def read(ctx: Context, c: Component) -> Any:
    post = ctx.request.method == "POST"
    get = ctx.text if post else ctx.params.get
    name = getattr(c, "field_name", None) or c.name
    if isinstance(c, (ui.MultiSelect, ui.FileInput)):
        return (ctx.form if post else ctx.params).getlist(name)
    if isinstance(c, ui.DatePicker) and c.mode == "range":
        start, end = [get(name + "-" + key) for key in ("start", "end")]
        if not start or not end:
            return None
        if date.fromisoformat(start) > date.fromisoformat(end):
            raise ValueError("range")
        return SimpleNamespace(start=start, end=end)
    raw = get(name)
    if isinstance(c, ui.Radio) and not post and raw is None:
        return c.default
    if isinstance(c, ui.NumberInput) and raw:
        return float(raw)
    if isinstance(c, (ui.Switch, ui.Checkbox)):
        return raw in ("on", "true", "1")
    return raw


def next_period(start: date, unit: str) -> date:
    if unit == "year":
        return start.replace(year=start.year + 1)
    if unit == "month":
        return (start + timedelta(days=32)).replace(day=1)
    return start + timedelta(days=1)


def bucket(key: Any, x: Any) -> dict[str, Any]:
    if not isinstance(key, Bucket):
        return {key: x}
    start = date.fromisoformat(x + {"year": "-01-01", "month": "-01", "day": ""}[key.unit])
    return {key.field: {"gte": start, "lt": next_period(start, key.unit)}}


def date_labels(ctx: Context, model: Any, key: Bucket, condition: Any) -> list[str]:
    _, column = path(model, key.field)
    if column.type.python_type is not date:
        return []
    starts: list[date] = []
    ends: list[date] = []

    def collect(filters: Any) -> None:
        if isinstance(filters, Predicate):
            filters = filters.where
        if not filters:
            return
        for part_item in filters.get("AND", []):
            collect(part_item)
        bounds = filters.get(key.field)
        if isinstance(bounds, Mapping):
            for op, target in (("gte", starts), ("gt", starts), ("lt", ends), ("lte", ends)):
                if op in bounds:
                    day = coerce(column, bounds[op], ctx)
                    if isinstance(day, date):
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
        start = next_period(start, key.unit)
    return labels


def _attr_value(obj: Any, dotted: str) -> Any:
    for part_item in dotted.split("."):
        if obj is None:
            return None
        obj = getattr(obj, part_item)
    return obj


def _choice_text(raw: Any) -> str:
    if raw is None:
        return ""
    return str(getattr(raw, "label", raw))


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
            children = branches.get(prefix)
            if children is None:
                children = []
                branches[prefix] = children
                container.append({"label": part_item, "children": children})
            container = children
        container.append({"value": val, "label": text})
    return root


def tree_values(nodes: Sequence[Mapping[str, Any]]) -> set[str]:
    values: set[str] = set()
    for node in nodes:
        if children := node.get("children"):
            values.update(tree_values(children))
        elif "value" in node:
            values.add(str(node["value"]))
    return values


def link_spec(ctx: Context, c: ui.Link) -> RouteSpec | None:
    if c.target:
        return ctx.reg.routes.get(c.target)
    if c.action and hasattr(ctx.spec.view, "model"):
        return related_route(ctx, ctx.spec.view.model, c.action)
    return None


def _needs_id(path_str: str) -> bool:
    return "{id}" in path_str or "{id:" in path_str


def _effective_condition(ctx: Context, c: Component, raw_condition: Any) -> Any:
    """Combine component `where`, `query.where`, and reactive `filter_by(...)` bindings (§14)."""
    parts: list[Any] = []
    if c.query and c.query.where:
        parts.append(c.query.where)
    if raw_condition:
        parts.append(raw_condition)
    if c.filter_bindings:
        bound: dict[str, Any] = {}
        for col_name, src in c.filter_bindings.items():
            src_name = src.name if isinstance(src, ui.Component) else str(src)
            val = getattr(ctx.values, src_name, None)
            if val not in (None, "", []):
                bound[col_name] = {"in": val} if isinstance(val, list) else val
        if bound:
            parts.append(bound)
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    return {"AND": parts}


async def data(
    ctx: Context,
    c: Component,
    options: bool,
    *,
    base: Any = None,
    fallback_model: type[Model] | None = None,
) -> dict[str, Any]:
    if isinstance(c, ui.Link):
        dest = link_spec(ctx, c)
        if dest is None:
            return {}
        kw: dict[str, Any] = {}
        if _needs_id(dest.path):
            kw["id"] = ctx.obj.id
        return {"href": ctx.url(dest.name, **kw)}
    if isinstance(c, ui.NavLink):
        href = c.href or (ctx.url(c.target) if c.target and c.target in ctx.reg.routes else "#")
        return {"href": href}

    m = c.data or fallback_model
    raw_cond = await call(c.where, ctx, ctx.queryset) if callable(c.where) else c.where
    condition = _effective_condition(ctx, c, raw_cond)
    effective_base = base if base is not None else c.queryset

    if isinstance(c, ui.TreeSelect):
        if c.nodes:
            resolved: Sequence[Mapping[str, Any]] = (
                await call(c.nodes, ctx, ctx.queryset) if callable(c.nodes) else c.nodes
            ) or ()
            return {"nodes": list(resolved)}
        if not m:
            if isinstance(c.options, type):
                if issubclass(c.options, Choices):
                    opts = c.options.options()
                else:
                    opts = [(str(member.value), str(member.value)) for member in c.options]
            else:
                opts = (
                    list(c.options.items())
                    if isinstance(c.options, Mapping)
                    else [(x, x) for x in c.options]
                )
            return {"nodes": [{"value": str(k), "label": str(v)} for k, v in opts]}
        groups = c.group_columns()
        if c.text is None and c.value == "id":
            stmt = (
                Query(
                    m,
                    where=condition,
                    order_by=[*groups, "id"],
                    search=c.query.search if c.query else None,
                )
                .compile(ctx, base=effective_base)
                .options(*loaders(m, groups))
            )
            return {
                "nodes": build_tree(
                    [
                        (
                            tuple(_choice_text(_attr_value(row, g)) for g in groups),
                            str(row.id),
                            str(row),
                        )
                        for row in await ctx.db.scalars(stmt)
                    ]
                )
            }
        label_col = c.text or c.value
        cols = list(dict.fromkeys([*groups, label_col, c.value]))
        stmt = (
            Query(
                m,
                select=cols,
                where=condition,
                order_by=cols,
                search=c.query.search if c.query else None,
            )
            .compile(ctx, base=effective_base)
            .distinct()
        )
        tree_rows = (await ctx.db.execute(stmt)).mappings()
        return {
            "nodes": build_tree(
                [
                    (
                        tuple(_choice_text(row[g]) for g in groups),
                        str(row[c.value]),
                        _choice_text(row[label_col]),
                    )
                    for row in tree_rows
                ]
            )
        }
    if isinstance(c, ui.Select):
        if not m:
            if isinstance(c.options, type):
                if issubclass(c.options, Choices):
                    payload: dict[str, Any] = {"options": c.options.options()}
                    if isinstance(c, ui.SegmentedControl):
                        payload["option_colors"] = {**c.options.colors(), **c.option_colors}
                    return payload
                return {"options": [(str(member.value), str(member.value)) for member in c.options]}
            return {
                "options": list(c.options.items())
                if isinstance(c.options, Mapping)
                else [(x, x) for x in c.options]
            }
        if c.text is None and c.value == "id":
            stmt = Query(
                m,
                where=condition,
                order_by=["id"],
                search=c.query.search if c.query else None,
            ).compile(ctx, base=effective_base)
            if isinstance(c, ui.Autocomplete):
                term = ctx.params.get("q", ctx.params.get(c.field_name or c.name, "")).strip()
                if not options or len(term) < c.min_chars:
                    return {"options": []}
                if term:
                    search_col = next(
                        (k for k in ("name", "display_name", "title", "code") if k in fields(m)),
                        None,
                    )
                    if search_col:
                        stmt = stmt.where(field(m, search_col).icontains(term, autoescape=True))
                    elif term.isdecimal() and len(term) <= 10 and int(term) <= 2**31 - 1:
                        stmt = stmt.where(m.id == int(term))
                    else:
                        return {"options": []}
                stmt = stmt.limit(c.limit)
            return {"options": [(row.id, str(row)) for row in await ctx.db.scalars(stmt)]}
        cols = c.option_columns()
        stmt = (
            Query(
                m,
                select=cols,
                where=condition,
                order_by=cols,
                search=c.query.search if c.query else None,
            )
            .compile(ctx, base=effective_base)
            .distinct()
        )
        if isinstance(c, ui.Autocomplete):
            term = ctx.params.get("q", ctx.params.get(c.field_name or c.name, "")).strip()
            if not options or len(term) < c.min_chars:
                return {"options": []}
            if term:
                text_cols = [col for col in cols if isinstance(path(m, col)[1].type, String)]
                if text_cols:
                    stmt = stmt.where(
                        or_(
                            *(path(m, col)[1].icontains(term, autoescape=True) for col in text_cols)
                        )
                    )
            stmt = stmt.limit(c.limit)
        return {"options": [(r[0], _choice_text(r[-1])) for r in await ctx.db.execute(stmt)]}

    if m is None:
        handler = getattr(c, "render", None)
        return {"custom": await call(handler, ctx, ctx.queryset)} if handler else {}

    if isinstance(c, ui.DonutChart):
        agg = c.y or Count()
        stmt = Query(
            m,
            group_by=[c.x],
            aggregates={"y": agg},
            where=condition,
            order_by=[c.order] if c.order else [getattr(c.x, "field", c.x)],
        ).compile(ctx, base=effective_base)
        rows = list(await ctx.db.execute(stmt))
        palette = ("#4385f5", "#176757", "#d97706", "#7c3aed", "#e11d48", "#0891b2", "#65a30d")
        urls = [
            link(
                ctx, m, "grid", where={"AND": [condition or {}, agg.where or {}, bucket(c.x, r[0])]}
            )
            if c.drilldown
            else None
            for r in rows
        ]
        return {
            "chart_type": "doughnut",
            "points": {
                "labels": [
                    str(r[0]) if r[0] is not None else ctx.locale.gettext("(Empty)") for r in rows
                ],
                "datasets": [
                    {
                        "data": [float(r[1]) if r[1] is not None else 0 for r in rows],
                        "backgroundColor": [palette[i % len(palette)] for i in range(len(rows))],
                    }
                ],
                "urls": [urls],
            },
        }

    if isinstance(c, ui.PivotTable):
        row_dim = ctx.params.get(f"{c.name}_row") or (c.rows[0] if c.rows else "")
        col_dim = ctx.params.get(f"{c.name}_col") or (c.cols[0] if c.cols else "")
        measure_name = ctx.params.get(f"{c.name}_measure") or next(iter(c.measures), "count")
        agg = c.measures.get(measure_name, Count())
        group_cols = [d for d in (row_dim, col_dim) if d]
        stmt = Query(
            m,
            group_by=group_cols,
            aggregates={"val": agg},
            where=condition,
        ).compile(ctx, base=effective_base)
        raw_rows = list(await ctx.db.execute(stmt))
        row_keys: list[Any] = []
        col_keys: list[Any] = []
        matrix: dict[tuple[Any, Any], Any] = {}
        for r in raw_rows:
            rk = r[0] if len(group_cols) >= 1 else "Total"
            ck = r[1] if len(group_cols) >= 2 else measure_name
            val = r[-1]
            if rk not in row_keys:
                row_keys.append(rk)
            if ck not in col_keys:
                col_keys.append(ck)
            matrix[(rk, ck)] = val
        pivot_rows: list[dict[str, Any]] = []
        for rk in row_keys:
            pivot_cells: list[dict[str, Any]] = []
            for ck in col_keys:
                cell_val = matrix.get((rk, ck), 0)
                cell_filters: list[Any] = [condition or {}, agg.where or {}]
                if row_dim:
                    cell_filters.append({row_dim: rk})
                if col_dim:
                    cell_filters.append({col_dim: ck})
                drill_url = (
                    link(ctx, m, "grid", where={"AND": cell_filters}) if c.drilldown else None
                )
                pivot_cells.append({"value": cell_val, "url": drill_url})
            pivot_rows.append({"key": rk, "cells": pivot_cells})
        return {
            "pivot": {
                "row_dim": row_dim,
                "col_dim": col_dim,
                "measure": measure_name,
                "col_keys": col_keys,
                "rows": pivot_rows,
                "selectable_rows": list(c.selectable_rows or c.rows),
                "selectable_cols": list(c.selectable_cols or c.cols),
                "selectable_measures": list(c.selectable_measures or c.measures.keys()),
                "exportable": c.exportable,
            }
        }

    if isinstance(c, ui.BarChart):
        aggregates = dict(c.y) if isinstance(c.y, Mapping) else {"y": c.y or Count()}
        stmt = Query(
            m,
            group_by=[c.x],
            aggregates=aggregates,
            where=condition,
            order_by=[c.order] if c.order else [getattr(c.x, "field", c.x)],
        ).compile(ctx, base=effective_base)
        if c.query and c.query.aggs:
            stmt = c.query.compile(ctx).where(where(m, condition, ctx))
        labels = (
            date_labels(ctx, m, c.x, condition) if isinstance(c.x, Bucket) and not c.order else []
        )
        rows = list(await ctx.db.execute(stmt))
        if labels:
            indexed = {row[0]: row for row in rows}
            zeros = (0,) * len(aggregates)
            rows = [indexed.get(lbl, (lbl, *zeros)) for lbl in labels]

        def point_url(x: Any, val: Any, predicate: Any) -> str | None:
            if not c.drilldown or (labels and not val):
                return None
            filters = [condition or {}, predicate or {}, bucket(c.x, x)]
            return link(ctx, m, "grid", where={"AND": filters})

        if isinstance(c.y, Mapping):
            colors = ("#4385f5", "#176757", "#d97706", "#7c3aed")
            totals = (
                [
                    sum((float(row[index + 1] or 0) for row in rows), 0.0)
                    for index in range(len(aggregates))
                ]
                if c.summary
                else []
            )
            urls = [
                [point_url(row[0], row[index], aggregate.where) for row in rows]
                for index, aggregate in enumerate(aggregates.values(), 1)
            ]
            return {
                "points": {
                    "labels": [str(row[0]) for row in rows],
                    "datasets": [
                        {
                            "label": lbl,
                            "data": [row[index + 1] for row in rows],
                            "backgroundColor": colors[index % len(colors)],
                            "borderRadius": 4,
                            "maxBarThickness": 72,
                            **({"total": totals[index]} if c.summary else {}),
                        }
                        for index, lbl in enumerate(aggregates)
                    ],
                    "urls": urls,
                },
            }
        points: list[list[Any]] = []
        single_agg = next(iter(aggregates.values()))
        for x, y in rows:
            points.append([str(x), y, point_url(x, y, single_agg.where)])
        summary = (
            [{"label": "Count", "value": sum((float(row[1] or 0) for row in rows), 0.0)}]
            if c.summary
            else []
        )
        return {"points": points, "summary": summary}

    if isinstance(c, (ui.Stat, ui.Badge)):
        query = (
            c.query
            if c.query and c.query.aggs
            else Query(m, aggregates={"n": Count()}, search=c.query.search if c.query else None)
        )
        statement = query.compile(ctx, base=effective_base).where(where(m, condition, ctx))
        key = (m, repr(condition), id(c.query))
        if key not in ctx.memo:
            ctx.memo[key] = await ctx.db.scalar(statement)
        n = ctx.memo[key]
        return {
            "number": n,
            "url": link(ctx, m, "grid", where=condition or {}) if c.drilldown else None,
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
        table_fields = list(c.fields) if c.fields else [k for k in fields(m) if k != "id"]
        paths_list = [k for k in table_fields if isinstance(k, str)]
        for k in table_fields:
            if isinstance(k, ui.Pivot):
                paths_list.extend([k.field, k.cell, *([k.order] if k.order else [])])
        flags = [key for key in table_fields if isinstance(key, ui.Col)]
        sort = ctx.params.get(c.name + "_sort", "")
        if sort:
            sort_col = sort.removeprefix("-")
            if sort_col not in c.sortable:
                raise HTTPException(
                    400,
                    ctx.locale.gettext(
                        gettext_noop("Invalid or duplicate field '{field}' in '{param}'."),
                        field=sort_col,
                        param=c.name + "_sort",
                    ),
                )
            base_stmt = c.query.compile(ctx) if c.query else effective_base
            stmt = Query(m, order_by=[sort, "id"]).compile(ctx, base=base_stmt)
        else:
            stmt = (
                c.query.compile(ctx)
                if c.query
                else (effective_base if effective_base is not None else ctx.q(m))
            ).order_by(m.id)
        stmt = (
            stmt.where(where(m, condition, ctx))
            .options(*loaders(m, paths_list))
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
        for key in table_fields:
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
                for values_row, items in zip(cells, lookup, strict=True):
                    values_row.extend(items.get(n, "") for n in names)
            elif isinstance(key, ui.Col):
                headers.append(key.label)
                index = flags.index(key) + 1
                for values_row, record in zip(cells, records, strict=True):
                    values_row.append(key.labels[0 if record[index] else 1])
            else:
                headers.append(key)
                for values_row, record in zip(cells, records, strict=True):
                    values_row.append(value(record[0], key))
        result = [
            (link(ctx, m, "detail", row[0].id), values_row)
            for row, values_row in zip(records, cells, strict=True)
        ]
        sort_urls = {
            col: ctx.component_url(c.name, page=1, sort=f"-{col}" if sort == col else col)
            for col in c.sortable
        }
        return {
            "rows": result,
            "headers": headers,
            "page": page,
            "more": more,
            "sort": sort,
            "sort_urls": sort_urls,
        }
    if handler := getattr(c, "render", None):
        return {"custom": await call(handler, ctx, ctx.queryset)}
    return {}


async def render_partials(
    ctx: Context,
    updates: Sequence[ui.PartialUpdate | Component],
    nodes: dict[str, Component],
) -> HTMLResponse:
    """Render multiple updates as htmx 4 `<hx-partial>` elements in one response (§14.7)."""
    chunks: list[str] = []
    for item in updates:
        if isinstance(item, ui.PartialUpdate):
            target_name = item.target.name if isinstance(item.target, ui.Component) else item.target
            if item.html:
                inner = item.html
            elif target_name in nodes:
                inner = await part(ctx, nodes[target_name], nodes)
            else:
                continue
            target_sel = target_name if target_name.startswith("#") else f"#c-{target_name}"
            chunks.append(
                f'<hx-partial hx-target="{escape(target_sel)}" hx-swap="{escape(item.swap)}">'
                f"{inner}</hx-partial>"
            )
        else:
            inner = await part(ctx, item, nodes)
            chunks.append(
                f'<hx-partial hx-target="#c-{escape(item.name)}" hx-swap="outerHTML">'
                f"{inner}</hx-partial>"
            )
    return HTMLResponse("".join(chunks))


def _editable_form_fields(view: type[View]) -> tuple[set[str], dict[str, set[str]]]:
    model = view.model
    columns = inspect(model).columns
    declared = field_names(view)
    names = declared if declared is not None else fields(model)
    readonly = set(view.readonly_fields)
    editable = {
        k
        for k in names
        if k != "id"
        and k not in readonly
        and not is_attachment(model, k)
        and (col := columns.get(k)) is not None
        and not col.primary_key
        and not col.info.get("readonly")
    }
    inlines: dict[str, set[str]] = {}
    for inline in view.inlines:
        rel = getattr(model, inline.relation).property
        child = rel.mapper.class_
        child_cols = inspect(child).columns
        child_ro = set(inline.readonly_fields)
        inlines[inline.relation] = {
            k
            for k in inline.fields
            if k not in child_ro
            and not is_attachment(child, k)
            and (col := child_cols.get(k)) is not None
            and not col.primary_key
            and not col.info.get("readonly")
        }
    return editable, inlines


def _clear_params(ctx: Context, c: ui.Button) -> list[str]:
    if not c.clear:
        return []
    keys = [c.clear] if isinstance(c.clear, str) else list(c.clear)
    view_filters = set(ctx.spec.view.filters) | set(ctx.spec.view.filterable)
    return [f"f.{k}" if k in view_filters and not k.startswith("f.") else k for k in keys]


async def component(
    ctx: Context,
    c: Component,
    nodes: dict[str, Component],
    partial: bool,
    options: bool = False,
    *,
    in_form: bool = False,
    initial: Mapping[str, Any] | None = None,
    bases: Mapping[str, tuple[type[Model], Any]] | None = None,
) -> Markup | Response:
    post = ctx.request.method == "POST"
    if (
        post
        and partial
        and (not isinstance(c, ui.Button) or isinstance(c, ui.Save) or not c.onclick)
    ):
        raise HTTPException(405)
    keys = dependencies(c)
    buttons = [k for k in keys if isinstance(nodes[k], ui.Button)]
    inputs = [k for k in keys if k not in buttons]
    values = SimpleNamespace(**{k: read(ctx, nodes[k]) for k in inputs})
    missing = [
        k
        for k in inputs
        if nodes[k].required
        and (getattr(values, k) in (None, "", []) or getattr(values, k) is False)
    ]
    waiting = bool(missing or (buttons and not partial)) and not isinstance(c, ui.Button)
    if missing and (buttons or post) and partial:
        html = ctx.render("errors.html", missing=missing)
        return HTMLResponse(html, 422, headers={"HX-Reswap": "none"})
    ctx.values = values
    if post and partial and isinstance(c, ui.Button):
        record_obj = (
            ctx.obj
            if isinstance(ctx.obj, Model) and getattr(ctx.obj, "id", None) is not None
            else None
        )
        if record_obj is not None:
            m = type(record_obj)
            pk = record_obj.id
            guard = update(m).where(m.id == pk, ctx.scope(m)).values(id=pk)
            if c.when:
                guard = guard.where(c.when.sql(m, ctx))
            result = await ctx.db.scalar(
                guard.returning(m.id).execution_options(synchronize_session=False)
            )
            if result is None:
                raise HTTPException(409)
        response = await call(c.onclick, ctx, ctx.queryset)
        if isinstance(response, list) and all(
            isinstance(item, (ui.PartialUpdate, ui.Component))
            for item in cast("list[Any]", response)
        ):
            return await render_partials(ctx, cast("list[Any]", response), nodes)
        if isinstance(response, ui.PartialUpdate):
            return await render_partials(ctx, [response], nodes)
        if isinstance(response, dict):
            await ctx.db.rollback()
            ctx.events.clear()
            return HTMLResponse("", headers={"HX-Trigger": json.dumps({"obox:patch": response})})
        if isinstance(response, Response):
            return response
        if record_obj is not None:
            await ctx.db.flush()
            if any(
                name.endswith((".created", ".updated", ".deleted")) for name, _ in ctx.events
            ) and not any(name == "obox:saved" for name, _ in ctx.events):
                ctx.emit(
                    "obox:saved",
                    id=record_obj.id,
                    redirect=link(ctx, type(record_obj), "grid")
                    or ctx.request.url.path.split("/_c/")[0],
                )
        return HTMLResponse("", 204)

    triggers = ["obox:refresh"]
    if c.lazy and not partial and not buttons:
        triggers.append("load")
    if c.refresh_every:
        triggers.append(f"every {c.refresh_every}s [!document.hidden]")
    triggers.extend("click from:#c-" + k for k in buttons)
    if not buttons:
        triggers.extend("obox:change-" + k + " from:body" for k in inputs)
    lazy = c.lazy and not partial
    base_model, base_stmt = bases.get(c.name, (None, None)) if bases else (None, None)
    params = (
        {}
        if waiting or lazy
        else await data(ctx, c, options, base=base_stmt, fallback_model=base_model)
    )
    if (
        isinstance(c, ui.Save)
        and c.when is not None
        and ctx.obj is not None
        and hasattr(ctx.spec.view, "model")
    ):
        editable, inlines = _editable_form_fields(ctx.spec.view)
        when_rule, initial_ok = await compile_guard(
            ctx, ctx.spec.view.model, ctx.obj, c.when, editable, inlines
        )
        when_message = ctx.locale.gettext(c.message or gettext_noop("Condition not met"))
        params["when_rule"] = when_rule
        params["when_disabled"] = not initial_ok
        params["when_message"] = when_message
        if not initial_ok and when_message not in ctx.guard_alerts:
            ctx.guard_alerts.append(when_message)
    elif isinstance(c, ui.Button):
        if c.clear:
            params["clear_params"] = _clear_params(ctx, c)
        if c.client_actions:
            params["client_actions"] = [act.to_dict() for act in c.client_actions]
    slots: dict[str, str] = {}
    if not (waiting or lazy or options):
        for key in c.slots:
            slots[key] = await part(ctx, nodes[f"{c.name}--{key}"], nodes)
    field_key = getattr(c, "field_name", None) or c.name
    initial_val: Any = _UNSET
    if initial is not None:
        if field_key in initial:
            initial_val = initial[field_key]
        elif c.name in initial:
            initial_val = initial[c.name]
    default_show_label = (
        True if in_form or isinstance(c, ui.MultiSelect) else getattr(c, "show_label", False)
    )
    show_label = bool(vars(c).get("show_label", default_show_label))
    kind_name = next(cls.__name__ for cls in type(c).__mro__ if cls.__module__ == ui.__name__)
    return Markup(  # noqa: S704 - autoescaped Jinja component
        ctx.render(
            "component.html",
            c=c,
            queryset=ctx.queryset,
            kind=kind_name,
            slots=SimpleNamespace(**slots) if slots else None,
            values=values,
            nested=c.parent is not None or (isinstance(c, ui.Button) and ctx.obj is not None),
            waiting=waiting,
            lazy=lazy,
            triggers=", ".join(triggers),
            include=",".join("#c-" + k for k in inputs),
            options_only=options,
            show_label=show_label,
            has_initial=initial_val is not _UNSET,
            initial_value=None if initial_val is _UNSET else initial_val,
            **params,
        )
    )


async def visible(
    ctx: Context, c: Component, nodes: dict[str, Component], *, check_when: bool = True
) -> bool:
    if not permitted(ctx, c, nodes):
        return False
    if isinstance(c, ui.Button):
        if isinstance(c, ui.Link):
            dest = link_spec(ctx, c)
            if dest is None or not ctx.has_perm(dest.perm):
                return False
            if c.action == "delete":
                if ctx.spec.action != "update" or ctx.obj is None:
                    return False
                if issubclass(dest.view, DeletePage) and not await call(
                    ctx.view_instance(dest.view).can_delete, ctx, ctx.obj
                ):
                    return False
            elif (
                c.action == "create"
                and issubclass(dest.view, CreatePage)
                and not await call(ctx.view_instance(dest.view).can_create, ctx)
            ):
                return False
            if _needs_id(dest.path) and (ctx.obj is None or not getattr(ctx.obj, "id", None)):
                return False
        elif isinstance(c, ui.Save):
            if ctx.readonly or ctx.spec.action not in ("create", "update"):
                return False
            if c.destination in ("create", "update"):
                if ctx.spec.perm is None or not hasattr(ctx.spec.view, "model"):
                    return False
                dest = related_route(ctx, ctx.spec.view.model, c.destination)
                if dest is None or not ctx.has_perm(dest.perm):
                    return False
                if (
                    c.destination == "create"
                    and issubclass(dest.view, CreatePage)
                    and not await call(ctx.view_instance(dest.view).can_create, ctx)
                ):
                    return False
            elif c.destination == "next":
                if ctx.spec.action != "update" or not hasattr(ctx.spec.view, "model"):
                    return False
                dest = related_route(ctx, ctx.spec.view.model, "grid")
                if dest is None or not ctx.has_perm(dest.perm):
                    return False
        elif c.fill and ctx.readonly:
            return False
        elif c.type == "submit":
            if ctx.spec.action == "delete" and not ctx.can_delete:
                return False
            if ctx.spec.action == "update" and ctx.readonly:
                return False
        if check_when and c.when and not isinstance(c, ui.Save):
            return (
                ctx.obj is not None
                and ctx.obj.id is not None
                and await c.when.check(ctx, ctx.spec.view.model, ctx.obj.id)
            )
    return True


async def part(
    ctx: Context,
    c: Component,
    nodes: dict[str, Component],
    *,
    in_form: bool = False,
    initial: Mapping[str, Any] | None = None,
    bases: Mapping[str, tuple[type[Model], Any]] | None = None,
) -> str:
    if not await visible(ctx, c, nodes):
        if c.denied == "placeholder":
            return ctx.locale.gettext(gettext_noop("You do not have permission"))
        return ""
    result = await component(ctx, c, nodes, False, in_form=in_form, initial=initial, bases=bases)
    if isinstance(result, Response):
        raise TypeError("Unexpected response during initial render")
    return result


def _slug(value_str: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value_str.lower()).strip("-") or "tab"


def _render_node(
    node: ui.LayoutNode | Component | Markup | str,
    ctx: Context,
    parts: dict[str, str],
    extra: dict[str, Any],
    counter: list[int],
    *,
    field_renderer: Any = None,
) -> Markup:
    if isinstance(node, ui.Component):
        return Markup(parts.get(node.name, ""))  # noqa: S704 - already autoescaped component HTML
    if isinstance(node, ui.Partial):
        return Markup(  # noqa: S704 - autoescaped Jinja template
            ctx.render(node.template_name, c=SimpleNamespace(**parts), **extra, **node.context)
        )
    if isinstance(node, ui.Divider):
        if node.label:
            return Markup('<div class="hr-text {}">{}</div>').format(
                node.class_, ctx.locale.gettext(node.label)
            )
        return Markup('<hr class="{}">').format(node.class_)
    if isinstance(node, ui.Stack):
        cls = theme.join_classes(
            "obox-layout",
            "obox-stack",
            "d-flex",
            "flex-column",
            theme.gap_class(node.gap),
            theme.align_class(node.align),
            theme.justify_class(node.justify),
            node.class_,
        )
        inner = Markup("").join(
            _render_node(ch, ctx, parts, extra, counter, field_renderer=field_renderer)
            for ch in node.children
        )
        return Markup('<div class="{}">{}</div>').format(cls, inner) if inner else Markup("")
    if isinstance(node, ui.Flex):
        cls = theme.join_classes(
            "obox-layout",
            "obox-flex",
            "d-flex",
            "flex-column" if node.direction == "column" else "flex-row",
            "flex-wrap" if node.wrap else "flex-nowrap",
            theme.gap_class(node.gap),
            theme.align_class(node.align),
            theme.justify_class(node.justify),
            node.class_,
        )
        inner = Markup("").join(
            _render_node(ch, ctx, parts, extra, counter, field_renderer=field_renderer)
            for ch in node.children
        )
        return Markup('<div class="{}">{}</div>').format(cls, inner) if inner else Markup("")
    if isinstance(node, ui.Group):
        cls = theme.join_classes(
            "obox-layout",
            "obox-group",
            "d-flex",
            "flex-wrap" if node.wrap else "flex-nowrap",
            theme.gap_class(node.gap),
            theme.align_class(node.align),
            theme.justify_class(node.justify),
            node.class_,
        )
        inner = Markup("").join(
            _render_node(ch, ctx, parts, extra, counter, field_renderer=field_renderer)
            for ch in node.children
        )
        return Markup('<div class="{}">{}</div>').format(cls, inner) if inner else Markup("")
    if isinstance(node, ui.Splitter):
        cls = theme.join_classes(
            "obox-layout",
            "obox-splitter",
            "d-flex",
            "flex-column" if node.orientation == "vertical" else "flex-row",
            "gap-3",
            node.class_,
        )
        panes: list[Markup] = []
        for idx, ch in enumerate(node.children):
            rendered = _render_node(ch, ctx, parts, extra, counter, field_renderer=field_renderer)
            if rendered:
                flex_val = str(node.sizes[idx]) if idx < len(node.sizes) else "1"
                panes.append(
                    Markup('<div class="obox-pane" style="flex:{}">{}</div>').format(
                        flex_val, rendered
                    )
                )
        return (
            Markup('<div class="{}">{}</div>').format(cls, Markup("").join(panes))
            if panes
            else Markup("")
        )
    if isinstance(node, ui.Grid):
        cls = theme.join_classes(
            "obox-layout",
            "obox-grid",
            "row",
            "row-cols-1" if node.cols is not None else "",
            f"row-cols-md-{node.cols}" if node.cols is not None else "",
            theme.grid_gap_class(node.gap),
            node.class_,
        )
        col_cls = "col" if node.cols is not None else "col-md"
        cols: list[Markup] = []
        for ch in node.children:
            rendered = _render_node(ch, ctx, parts, extra, counter, field_renderer=field_renderer)
            if rendered:
                cols.append(Markup('<div class="{}">{}</div>').format(col_cls, rendered))
        return (
            Markup('<div class="{}">{}</div>').format(cls, Markup("").join(cols))
            if cols
            else Markup("")
        )
    if isinstance(node, ui.Modal):
        title_id = f"{node.id}-title"
        body = Markup("").join(
            _render_node(ch, ctx, parts, extra, counter, field_renderer=field_renderer)
            for ch in node.children
        )
        return Markup(
            '<dialog id="{}" class="obox-modal modal-{}" closedby="{}" aria-labelledby="{}">'
            '<div class="card border-0 m-0">'
            '<div class="card-header d-flex justify-content-between">'
            '<h1 id="{}" class="h3 m-0">{}</h1>'
            '<button type="button" class="btn-close" command="close" '
            'commandfor="{}" aria-label="{}"></button>'
            '</div><div class="card-body">{}</div></div></dialog>'
        ).format(
            node.id,
            node.size,
            node.closedby,
            title_id,
            title_id,
            ctx.locale.gettext(node.title),
            node.id,
            ctx.locale.gettext("Close"),
            body,
        )
    if isinstance(node, ui.Drawer):
        title_id = f"{node.id}-title"
        body = Markup("").join(
            _render_node(ch, ctx, parts, extra, counter, field_renderer=field_renderer)
            for ch in node.children
        )
        return Markup(
            '<dialog id="{}" class="obox-drawer obox-drawer-{}" popover="auto" '
            'aria-labelledby="{}">'
            '<div class="card border-0 h-100">'
            '<div class="card-header d-flex justify-content-between">'
            '<h2 id="{}" class="h4 m-0">{}</h2>'
            '<button type="button" class="btn-close" popovertarget="{}" '
            'popovertargetaction="hide" aria-label="{}"></button>'
            '</div><div class="card-body overflow-auto">{}</div></div></dialog>'
        ).format(
            node.id,
            node.position,
            title_id,
            title_id,
            ctx.locale.gettext(node.title),
            node.id,
            ctx.locale.gettext("Close"),
            body,
        )
    if isinstance(node, ui.Card):
        cls = theme.join_classes(
            "obox-layout",
            "card",
            f"card-{node.size}" if node.size in ("sm", "lg") else "",
            node.class_,
        )
        sections: list[Markup] = []
        if node.title or node.subtitle:
            header_parts: list[Markup] = []
            if node.title:
                header_parts.append(
                    Markup('<h3 class="card-title">{}</h3>').format(ctx.locale.gettext(node.title))
                )
            if node.subtitle:
                header_parts.append(
                    Markup('<div class="card-subtitle">{}</div>').format(
                        ctx.locale.gettext(node.subtitle)
                    )
                )
            sections.append(
                Markup('<div class="card-header"><div>{}</div></div>').format(
                    Markup("").join(header_parts)
                )
            )
        body = Markup("").join(
            _render_node(ch, ctx, parts, extra, counter, field_renderer=field_renderer)
            for ch in node.children
        )
        sections.append(Markup('<div class="card-body">{}</div>').format(body))
        if node.footer is not None:
            footer_html = _render_node(
                node.footer, ctx, parts, extra, counter, field_renderer=field_renderer
            )
            if footer_html:
                sections.append(Markup('<div class="card-footer">{}</div>').format(footer_html))
        return Markup('<div class="{}">{}</div>').format(cls, Markup("").join(sections))
    if isinstance(node, ui.Tabs):
        counter[0] += 1
        prefix = f"tabs-{counter[0]}"
        cls = theme.join_classes("obox-layout", "obox-tabs", node.class_)
        nav_cls = f"nav nav-{node.variant}"
        active_val = node.default or (node.panels[0].value if node.panels else "")
        nav_items: list[Markup] = []
        panes_html: list[Markup] = []
        for idx, panel in enumerate(node.panels):
            pane_id = f"{prefix}-{idx}-{_slug(panel.value)}"
            active = panel.value == active_val
            icon_html = (
                Markup('<i class="{}" aria-hidden="true"></i> ').format(
                    theme.icon_class(panel.icon)
                )
                if panel.icon
                else Markup("")
            )
            nav_items.append(
                Markup(
                    '<li class="nav-item" role="presentation">'
                    '<button type="button" class="nav-link{}" data-bs-toggle="tab" '
                    'data-bs-target="#{}" role="tab" aria-selected="{}">{}{}</button></li>'
                ).format(
                    " active" if active else "",
                    pane_id,
                    "true" if active else "false",
                    icon_html,
                    ctx.locale.gettext(panel.title),
                )
            )
            pane_body = Markup("").join(
                _render_node(ch, ctx, parts, extra, counter, field_renderer=field_renderer)
                for ch in panel.children
            )
            pane_cls = theme.join_classes(
                "tab-pane",
                "active show" if active else "",
                panel.class_,
            )
            panes_html.append(
                Markup('<div class="{}" id="{}" role="tabpanel">{}</div>').format(
                    pane_cls, pane_id, pane_body
                )
            )
        return Markup(
            '<div class="{}"><ul class="{}" role="tablist">{}</ul>'
            '<div class="tab-content pt-3">{}</div></div>'
        ).format(cls, nav_cls, Markup("").join(nav_items), Markup("").join(panes_html))
    if isinstance(node, ui.LayoutNode):
        inner = Markup("").join(
            _render_node(ch, ctx, parts, extra, counter, field_renderer=field_renderer)
            for ch in node.children
        )
        return Markup('<div class="{}">{}</div>').format(
            theme.join_classes("obox-layout", node.class_), inner
        )
    if not isinstance(node, Markup) and field_renderer is not None:
        rendered = field_renderer(node)
        if rendered is not None:
            return Markup(rendered)  # noqa: S704 - autoescaped form field
    return escape(node)


async def render_layout(
    ctx: Context,
    owner: type[ViewNode],
    nodes: dict[str, Component],
    *,
    extra_context: dict[str, Any] | None = None,
    in_form: bool = False,
    initial: Mapping[str, Any] | None = None,
    bases: Mapping[str, tuple[type[Model], Any]] | None = None,
) -> tuple[Markup, dict[str, str]]:
    tree = await call(ctx.view_instance(owner).layout, ctx)
    if tree is None:
        return Markup(""), {}
    if not isinstance(tree, (ui.LayoutNode, ui.Component, Markup, str)):
        raise TypeError(f"{owner.__name__}.layout() must return a LayoutNode, Component, or None")
    leaves = (
        [tree]
        if isinstance(tree, ui.Component)
        else (list(tree.iter_components()) if isinstance(tree, ui.LayoutNode) else [])
    )
    active = dict(nodes)
    needed: list[str] = []
    for comp in leaves:
        name = getattr(comp, "name", None)
        if not name:
            raise ValueError(
                f"{owner.__name__}: leaf components inside layout() "
                "must be declared as class attributes"
            )
        if active.get(name) is not comp:
            if comp.ephemeral or (name in active and comp.origin is active[name]):
                active[name] = comp
            else:
                raise ValueError(
                    f"{owner.__name__}: leaf components inside layout() "
                    "must be declared as class attributes"
                )
        if name not in needed:
            needed.append(name)
    has_partial = isinstance(tree, ui.LayoutNode) and tree.has_partial()
    to_render = [k for k, c in active.items() if c.parent is None] if has_partial else needed
    parts = {
        k: await part(ctx, active[k], active, in_form=in_form, initial=initial, bases=bases)
        for k in to_render
    }
    html = _render_node(tree, ctx, parts, extra_context or {}, [0])
    return html, parts


async def node_context(ctx: Context) -> dict[str, Any]:
    view = ctx.spec.view
    nodes = ctx.reg.nodes[view]
    extra: dict[str, Any] = {}
    view_inst = ctx.view_instance(view)
    extra.update(await call(view_inst.get_context_data, ctx) or {})
    for node in (view, view.toolbar, view.bottom_toolbar):
        if node and (hook := getattr(ctx.view_instance(node), "context", None)):
            extra.update(await call(hook, ctx, ctx.queryset) or {})
    toolbar_keys: set[str] = set(ui.graph(view.toolbar)) if view.toolbar else set()
    bottom_keys: set[str] = set(ui.graph(view.bottom_toolbar)) if view.bottom_toolbar else set()
    parts: dict[str, str] = {}
    laid_out: set[str] = set()
    if issubclass(view, Page) and view.action in ("view", "analytics") and uses_layout(view):
        layout_html, layout_parts = await render_layout(ctx, view, nodes, extra_context=extra)
        extra["layout_html"] = layout_html
        parts.update(layout_parts)
        laid_out |= set(nodes) - toolbar_keys - bottom_keys
    if view.toolbar and uses_layout(view.toolbar):
        toolbar_html, toolbar_parts = await render_layout(
            ctx, view.toolbar, nodes, extra_context=extra
        )
        extra["toolbar_html"] = toolbar_html
        parts.update(toolbar_parts)
        laid_out |= toolbar_keys
    if view.bottom_toolbar and uses_layout(view.bottom_toolbar):
        bottom_html, bottom_parts = await render_layout(
            ctx, view.bottom_toolbar, nodes, extra_context=extra
        )
        extra["bottom_toolbar_html"] = bottom_html
        parts.update(bottom_parts)
        laid_out |= bottom_keys
    for k, c in nodes.items():
        if c.parent is None and k not in laid_out and k not in parts:
            parts[k] = await part(ctx, c, nodes)
    controls = parts.copy()
    if ctx.spec.action in ("detail", "update"):
        for name, step, title, glyph in [
            ("prev_record", -1, gettext_noop("Previous record"), "ti-chevron-left"),
            ("next_record", 1, gettext_noop("Next record"), "ti-chevron-right"),
            ("close", 0, gettext_noop("Close"), "ti-x"),
        ]:
            if name not in controls:
                controls[name] = Markup(  # noqa: S704 - autoescaped Jinja component
                    ctx.render("record_button.html", step=step, title=title, glyph=glyph)
                )
    owned = toolbar_keys | bottom_keys
    return {
        "c": SimpleNamespace(**controls),
        "parts": [html for k, html in parts.items() if html and k not in owned],
        "toolbar_parts": [html for k, html in parts.items() if html and k in toolbar_keys],
        "bottom_parts": [html for k, html in parts.items() if html and k in bottom_keys],
        "guard_alerts": list(dict.fromkeys(ctx.guard_alerts)),
        "queryset": ctx.queryset,
        **extra,
    }


async def partial(ctx: Context) -> Response:
    nodes = ctx.reg.nodes[ctx.spec.view]
    name = ctx.request.path_params["component"]
    c = nodes.get(name)
    options = ctx.request.url.path.endswith("/options")
    if not c or (options and not isinstance(c, ui.Autocomplete)):
        raise HTTPException(404)
    if not permitted(ctx, c, nodes):
        raise HTTPException(403)
    post_action = (
        ctx.request.method == "POST"
        and isinstance(c, ui.Button)
        and not isinstance(c, ui.Save)
        and bool(c.onclick)
    )
    if not await visible(ctx, c, nodes, check_when=not post_action):
        raise HTTPException(403)
    result = await component(ctx, c, nodes, True, options)
    return result if isinstance(result, Response) else HTMLResponse(result)
