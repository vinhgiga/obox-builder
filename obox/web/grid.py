from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from fastapi.encoders import jsonable_encoder
from starlette.responses import HTMLResponse

from obox.apps.registry import Route
from obox.core.callbacks import invoke
from obox.core.errors import RequestError
from obox.db.types import field_name
from obox.query.fields import Fields
from obox.query.operators import ORDERED_TYPES
from obox.query.state import Json, is_array, is_object, parse_query
from obox.resource.meta import Resource
from obox.resource.service import Records
from obox.schema.registry import field_type_for
from obox.web.context import Context

from .http import body
from .render import Renderer


@dataclass(slots=True)
class Group:
    value: Any
    children: dict[str, Group] = field(default_factory=lambda: dict[str, Group]())
    metrics: list[tuple[str, Any]] = field(default_factory=list[tuple[str, Any]])
    query: str = ""


def links(
    renderer: Renderer, route: Route, ctx: Context, item_id: Any = "{item_id}"
) -> dict[str, str]:
    return {
        candidate.action: ctx.url(candidate.path.replace("{item_id}", str(item_id)))
        for candidate in renderer.registry.routes
        if candidate.page is route.page
        and candidate.method == "GET"
        and candidate.surface == "html"
        and (candidate.public or ctx.allows(candidate.permission))
    }


def field_option(resource: Resource, name: str, key: str) -> Json:
    column = resource.columns.get(name)
    kind = column.python_type if column else None
    return {
        "name": key,
        "label": resource.config.labels.get(name, name.replace("_", " ").title()),
        "kind": "boolean"
        if kind is bool
        else ("number" if kind in ORDERED_TYPES and kind not in (date, datetime) else "text"),
    }


def field_options(fields: Fields, resource: Resource, operation: str) -> list[Json]:
    options: list[Json] = []
    for name in sorted(resource.allowed[operation]):
        segments = name.split(".")
        target = resource
        aliases: list[str] = []
        try:
            for segment in segments[:-1]:
                aliases.append(target.public_name(segment))
                target = fields.target(target, segment, name)
            field = segments[-1]
            label = target.public_name(field)
            if field in target.relations:
                if operation != "filter":
                    continue
                relation = target.relations[field].relation
                related = fields.target(target, field, name)
                options.extend(
                    {
                        **field_option(related, child, related.public_name(child)),
                        "label": f"{label} · {child.replace('_', ' ').title()}",
                        "relation": ".".join([*aliases, label]),
                        "many": bool(relation and relation.uselist),
                    }
                    for child in sorted(related.allowed["filter"])
                    if child in related.columns
                )
            elif not fields.public or field in target.aliases:
                option = field_option(target, field, ".".join([*aliases, label]))
                if aliases:
                    option["label"] = " · ".join([*aliases, option["label"]])
                options.append(option)
        except RequestError as error:
            if error.status != 403:
                raise
    return options


def display_value(value: Any) -> Any:
    if is_array(value):
        return ", ".join(str(display_value(item)) for item in value)
    if is_object(value):
        for key in ("label", "name", "text", "id"):
            if key in value:
                return value[key]
        return json.dumps(value, ensure_ascii=False)
    return value


def dump(data: object) -> str:
    return json.dumps(jsonable_encoder(data), ensure_ascii=False, separators=(",", ":"))


def group_tree(
    rows: list[Json], dimensions: list[str], base: Json, *, leaf_rows: bool
) -> list[Group]:
    if not dimensions:
        return []
    root: dict[str, Group] = {}
    for row in rows:
        scope = root
        path: list[Json] = []
        node: Group | None = None
        for key in dimensions:
            value = row[key]
            path.append({key: value})
            node = scope.setdefault(dump(value), Group(value))
            scope = node.children
        if node is None:
            continue
        node.metrics = [
            (f"{name[1:]} · {key}", metric)
            for name, values in row.items()
            if name in ("_min", "_max", "_avg", "_sum", "_count")
            for key, metric in values.items()
        ]
        query = {key: value for key, value in base.items() if key in {"where", "search"}}
        query["where"] = {"AND": [query.get("where", {}), *path]}
        query["take"] = 100
        node.query = dump(query) if leaf_rows else ""
    return list(root.values())


async def grid_route(
    route: Route, ctx: Context, renderer: Renderer, records: Records
) -> HTMLResponse:
    page = route.page
    assert page is not None
    resource = page.resource
    grid = page.grids[route.grid]
    declared = page.slots[route.grid]
    selected = [field_name(name) for name in grid.fields] or list(resource.aliases)
    left, right = set(map(field_name, grid.pin_left)), set(map(field_name, grid.pin_right))
    cols: list[Json] = []
    for name in selected:
        metadata = resource.columns.get(name)
        spec = (
            field_type_for(metadata.column.type)
            if metadata and metadata.column is not None
            else None
        )
        cols.append(
            {
                "name": resource.public_name(name),
                "label": (
                    declared[name].label
                    if name in declared and declared[name].label
                    else resource.config.labels.get(name, name.replace("_", " ").title())
                ),
                "pin": "left" if name in left else "right" if name in right else "",
                "template": spec.cell if spec is not None else "",
            }
        )
    partial = ""
    overrides: Json = {}
    if ctx.request.method == "GET":
        raw: Json = {"take": 100}
        if grid.group:
            raw = {"by": [resource.public_name(field_name(name)) for name in grid.group]}
        if grid.sort and "by" not in raw:
            raw["orderBy"] = [
                {
                    resource.public_name(field_name(name).removeprefix("-")): "desc"
                    if field_name(name).startswith("-")
                    else "asc"
                }
                for name in grid.sort
            ]
    elif "application/json" in ctx.request.headers.get("content-type", ""):
        raw = await body(ctx.request, query=True)
    else:
        form = await ctx.request.form()
        from obox.query.state import invalid

        try:
            value = str(form.get("q", "{}"))
            if len(value.encode()) > 100_000:
                raise invalid("Query body exceeds 100 KB", "$")
            raw = json.loads(value)
            override_value = str(form.get("totals", "{}"))
            if len(override_value) > 2000:
                raise invalid("Invalid summary controls", "$")
            metrics: object = json.loads(override_value)
            if not is_object(metrics) or metrics.keys() - {
                "_max",
                "_min",
                "_avg",
                "_sum",
                "_count",
            }:
                raise invalid("Invalid summary controls", "$")
            overrides = metrics
        except (ValueError, RecursionError) as error:
            raise invalid("Malformed JSON body", "$") from error
        partial = str(form.get("partial", ""))

    query = parse_query(raw)
    summary: Json = {}
    for name, metric in grid.summaries.items():
        metric = "avg" if metric == "average" else metric
        summary.setdefault(f"_{metric}", {})[resource.public_name(name)] = True
    summary.update(overrides)
    if raw.get("by"):
        raw = {**summary, **raw}
    elif query.by is None:
        rels = {resource.public_name(name): True for name in selected if name in resource.relations}
        raw = {**raw, **({"include": {**rels, **(query.include or {})}} if rels else {})}
    query = parse_query(raw)
    result, items, more = await records.query(query, grid=True)
    rows = result["data"]
    query_path = ctx.url(route.path if route.method == "POST" else f"{route.path}:query")
    next_query = ""
    if more:
        next_state = {**raw, "skip": query.skip + query.take, "take": query.take}
        if query.by and not query.order_by:
            next_state["orderBy"] = [
                {key if isinstance(key, str) else key["field"]: "asc"} for key in query.by
            ]
        next_query = dump(next_state)
    html_links = links(renderer, route, ctx)
    if query.by is None:
        grid_obj = grid()
        for row, item in zip(rows, items, strict=True):
            for name in selected:
                spec = declared.get(name)
                if spec and not spec.sql and spec.function:
                    row[resource.public_name(name)] = await invoke(
                        spec.function, grid_obj, item, ctx
                    )
            row["_id"] = getattr(item, resource.pk.name)
    totals: Json = {}
    if summary and partial != "rows":
        total_state = parse_query(
            {
                "by": [],
                **summary,
                **{key: raw[key] for key in ("where", "search") if key in raw},
            }
        )
        total_result, _, _ = await records.query(total_state, grid=True)
        totals = total_result["data"][0] if total_result["data"] else {}
    args: dict[str, Any] = {
        "rows": rows,
        "columns": cols,
        "next_query": next_query,
        "query_path": query_path,
        "actions": html_links,
        "display_value": display_value,
        "totals": totals,
        "ctx": ctx,
        "group_nodes": group_tree(
            rows,
            [key if isinstance(key, str) else key["field"] for key in query.by],
            raw,
            leaf_rows=all(isinstance(key, str) for key in query.by),
        )
        if query.by
        else [],
        "grouped": query.by is not None,
    }
    if route.method == "POST":
        template = "obox/rows.html" if partial == "rows" else "obox/results.html"
        return HTMLResponse(await renderer.fragment(template, **args))
    return await renderer.page(
        ctx,
        grid.template,
        (route.grid or page.name).replace("_", " ").title(),
        **{key: value for key, value in args.items() if key != "ctx"},
        filters=field_options(records.fields, resource, "filter"),
        search=field_options(records.fields, resource, "search"),
        sorts=field_options(records.fields, resource, "sort"),
        groups=field_options(records.fields, resource, "group"),
        initial=dump(raw),
    )
