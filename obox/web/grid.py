from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from fastapi.encoders import jsonable_encoder
from starlette.responses import HTMLResponse

from obox.apps.registry import Route
from obox.core.callbacks import invoke
from obox.core.errors import RequestError, forbidden, unauthorized
from obox.core.i18n import gettext_noop
from obox.db.types import field_name
from obox.query.compiler import NUMERIC, kind_of
from obox.query.fields import Fields
from obox.query.operators import ORDERED_TYPES
from obox.query.state import Json, invalid, is_array, is_object, parse_query
from obox.resource.meta import Resource
from obox.resource.service import Records
from obox.schema.choices import choice_options
from obox.schema.registry import field_type_for
from obox.web.context import Context
from obox.web.i18n import Localizer

from .http import body
from .render import Renderer

CLIENT_MESSAGES = [
    gettext_noop("Could not load records."),
    gettext_noop("Could not load records. Try again."),
    gettext_noop("A → Z"),
    gettext_noop("Z → A"),
    gettext_noop("Low → high"),
    gettext_noop("High → low"),
    gettext_noop("Oldest → newest"),
    gettext_noop("Newest → oldest"),
    gettext_noop("Ascending"),
    gettext_noop("Descending"),
    gettext_noop("Add subgroup"),
    gettext_noop("Add group field"),
    gettext_noop("Is on"),
    gettext_noop("Is not on"),
    gettext_noop("Before"),
    gettext_noop("On or before"),
    gettext_noop("After"),
    gettext_noop("On or after"),
    gettext_noop("Where"),
    gettext_noop("and"),
    gettext_noop("or"),
    gettext_noop("Sort within groups by"),
    gettext_noop("Sort by"),
    gettext_noop("Search unavailable"),
    gettext_noop("Finding…"),
    gettext_noop("Match unavailable"),
]
METRIC_LABELS = {
    "_count": gettext_noop("Count"),
    "_min": gettext_noop("Min"),
    "_max": gettext_noop("Max"),
    "_avg": gettext_noop("Avg"),
    "_sum": gettext_noop("Sum"),
}


@dataclass(slots=True)
class Group:
    label: str
    value: Any
    value_type: type[object] | None = None
    children: dict[str, Group] = field(default_factory=lambda: dict[str, Group]())
    metrics: list[tuple[str, Any]] = field(default_factory=list[tuple[str, Any]])
    query: str = ""
    path: str = ""
    count: int | None = None
    row_offset: int = 0


def action_routes(renderer: Renderer, route: Route, ctx: Context) -> dict[str, Route]:
    routes: dict[str, Route] = {}
    for candidate in renderer.registry.routes:
        if (
            candidate.page is route.page
            and candidate.method == "GET"
            and candidate.surface == "html"
            and (candidate.public or ctx.allows(candidate.permission))
            and (not candidate.grid or candidate.action not in routes)
        ):
            routes[candidate.action] = candidate
    return routes


def action_links(
    ctx: Context, routes: dict[str, Route], item_id: str | None = None
) -> dict[str, str]:
    links: dict[str, str] = {}
    for action, route in routes.items():
        if "{item_id}" not in route.path:
            links[action] = ctx.url_for(route)
        elif item_id is not None:
            links[action] = ctx.url_for(route, item_id=item_id)
        else:
            # Custom templates can still use the item ID placeholder in actions.
            links[action] = ctx.url_for(route, item_id="{item_id}").replace(
                "%7Bitem_id%7D", "{item_id}"
            )
    return links


def field_label(resource: Resource, name: str) -> str:
    return resource.config.labels.get(name, name.replace("_", " ").title())


def field_kind(resource: Resource, name: str) -> Any:
    column = resource.columns.get(name)
    return (
        column.python_type
        if column
        else (kind_of(resource.computed[name]) if name in resource.computed else None)
    )


def field_option(resource: Resource, name: str, key: str) -> Json:
    kind = field_kind(resource, name)
    return {
        "name": key,
        "label": field_label(resource, name),
        "kind": "attachment"
        if name in resource.attachments
        else {
            None: "other",
            bool: "boolean",
            str: "text",
            date: "date",
            datetime: "datetime",
        }.get(kind, "number" if kind in ORDERED_TYPES else "other"),
    }


def field_options(fields: Fields, resource: Resource, operation: str) -> list[Json]:
    options: list[Json] = []
    for name in sorted(resource.allowed[operation]):
        segments = name.split(".")
        target = resource
        aliases: list[str] = []
        labels: list[str] = []
        try:
            for segment in segments[:-1]:
                aliases.append(target.public_name(segment))
                labels.append(field_label(target, segment))
                target = fields.target(target, segment, name)
            field = segments[-1]
            alias = target.public_name(field)
            if field in target.relations:
                if operation != "filter" or aliases:
                    continue
                relation = target.relations[field].relation
                related = fields.target(target, field, name)
                options.extend(
                    {
                        **field_option(related, child, related.public_name(child)),
                        "label": f"{field_label(target, field)} · {field_label(related, child)}",
                        "relation": alias,
                        "many": bool(relation and relation.uselist),
                    }
                    for child in sorted(related.allowed["filter"])
                    if child in related.columns
                )
            elif not fields.public or field in target.aliases:
                option = field_option(target, field, ".".join([*aliases, alias]))
                option["label"] = " · ".join([*labels, option["label"]])
                options.append(option)
        except RequestError as error:
            if error.status != 403:
                raise
    return options


def display_value(value: Any, choices: dict[str, str] | None = None) -> Any:
    if choices and isinstance(value, str):
        return choices.get(value, value)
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
    rows: list[Json],
    offsets: list[int],
    dimensions: dict[str, type[object] | None],
    labels: dict[str, str],
    query: str,
    locale: Localizer,
) -> list[Group]:
    root: dict[str, Group] = {}
    for row, row_offset in zip(rows, offsets, strict=True):
        scope = root
        path: Json = {}
        node: Group | None = None
        for key, value_type in dimensions.items():
            value = row[key]
            path[key] = str(value) if isinstance(value, Decimal) else value
            node = scope.setdefault(dump(path[key]), Group(labels.get(key, key), value, value_type))
            scope = node.children
        if node is None:
            continue
        node.count = row.get("_count", {}).get("_all")
        node.row_offset = row_offset
        node.metrics = [
            (
                f"{locale.gettext(METRIC_LABELS[name])} · "
                f"{locale.gettext(labels.get(str(key), str(key)))}",
                metric,
            )
            for name, values in row.items()
            if name in METRIC_LABELS
            for key, metric in values.items()
            if (name, key) != ("_count", "_all")
        ]
        if query:
            node.query = query
            node.path = dump(path)
    return list(root.values())


async def grid_route(
    route: Route, ctx: Context, renderer: Renderer, records: Records
) -> HTMLResponse:
    page = route.page
    assert page is not None
    resource = page.resource
    grid = page.grids[route.grid]
    drill = ctx.request.query_params.get("where")
    drill_where: Json | None = None
    if drill is not None:
        if ctx.user is None:
            raise unauthorized()
        if not ctx.allows(route.permission):
            raise forbidden()
        try:
            if len(drill.encode()) > 100_000:
                raise ValueError
            drill_where = parse_query({"where": json.loads(drill)}).where
        except (ValueError, RecursionError) as error:
            raise invalid("Invalid drill-down filter", "where") from error
    base_where = grid.where or drill_where
    if grid.where and drill_where:
        base_where = {"AND": [grid.where, drill_where]}

    declared = page.slots[route.grid]
    selected = [field_name(name) for name in grid.fields] or list(resource.aliases)
    pinned = set(map(field_name, grid.pin_left))
    cols: list[Json] = []
    for name in selected:
        metadata = resource.columns.get(name)
        schema_field = resource.schemas["read"].model_fields.get(name)
        value_type = field_kind(resource, name)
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
                    else field_label(resource, name)
                ),
                "pin": "left" if name in pinned else "",
                "template": spec.cell if spec is not None else "",
                "numeric": value_type in NUMERIC,
                "value_type": value_type,
                "choices": choice_options(schema_field.annotation)[0] if schema_field else {},
            }
        )
    partial = ""
    overrides: Json = {}
    group_path: Json = {}
    row_offset = 0
    row_sort = [
        {
            resource.public_name(field_name(name).removeprefix("-")): "desc"
            if field_name(name).startswith("-")
            else "asc"
        }
        for name in grid.sort
    ]
    if ctx.request.method == "GET":
        raw: Json = {"take": 100, "orderBy": row_sort}
        if grid.group and drill_where is None:
            dimensions = [resource.public_name(field_name(name)) for name in grid.group]
            raw = {"by": dimensions, "orderBy": [{name: "asc"} for name in dimensions]}
    elif "application/json" in ctx.request.headers.get("content-type", ""):
        raw = await body(ctx.request, query=True)
    else:
        form = await ctx.request.form()
        partial = str(form.get("partial", ""))
        try:
            value = str(form.get("q", "{}"))
            if len(value.encode()) > 100_000:
                raise invalid("Query body exceeds 100 KB", "$")
            raw = json.loads(value)
            override_value = str(form.get("totals", "{}"))
            if len(override_value) > 2000:
                raise invalid("Invalid summary controls", "$")
            metrics: object = json.loads(override_value)
            if not is_object(metrics) or any(
                name not in {"_max", "_min", "_avg", "_sum", "_count"} or not is_object(targets)
                for name, targets in metrics.items()
            ):
                raise invalid("Invalid summary controls", "$")
            overrides = metrics
            if "row_sort" in form:
                sort_value = str(form["row_sort"])
                if len(sort_value) > 10_000:
                    raise invalid("Invalid row sort", "row_sort")
                row_sort = parse_query({"orderBy": json.loads(sort_value)}).order_by
            if "group_path" in form:
                path_value = str(form["group_path"])
                if partial not in {"rows", "group-window"} or len(path_value.encode()) > 100_000:
                    raise invalid("Invalid group path", "group_path")
                path: object = json.loads(path_value)
                if not is_object(path) or not 1 <= len(path) <= 3:
                    raise invalid("Invalid group path", "group_path")
                group_path = path
                offset = str(form.get("row_offset", "0"))
                if not offset.isascii() or not offset.isdecimal() or len(offset) > 19:
                    raise invalid("Invalid row offset", "row_offset")
                row_offset = int(offset)
        except (ValueError, RecursionError) as error:
            raise invalid("Malformed JSON body", "$") from error

    query = parse_query(raw)
    summary: Json = {}
    for name, metric in grid.summaries.items():
        metric = "avg" if metric == "average" else metric
        summary.setdefault(f"_{metric}", {})[resource.public_name(name)] = True
    summary.update(overrides)
    if raw.get("by"):
        raw = {**summary, **raw}
        counts: object = raw.get("_count", {})
        if is_object(counts):
            raw["_count"] = {"_all": True, **counts}
    elif query.by is None:
        rels = {resource.public_name(name): True for name in selected if name in resource.relations}
        raw = {**raw, **({"include": {**rels, **(query.include or {})}} if rels else {})}
    query = parse_query(raw)
    if query.by is not None and group_path:
        raise invalid("Group paths require a record query", "group_path")
    result, items, more = await records.query(
        query, grid=True, group_path=group_path, base_where=base_where
    )
    rows = result["data"]
    query_route = (
        route
        if route.method == "POST"
        else next(
            item
            for item in renderer.registry.routes
            if item.page is page
            and item.surface == "html"
            and item.method == "POST"
            and item.action == "list"
            and item.grid == route.grid
        )
    )
    query_path = ctx.url_for(query_route)
    if drill is not None and ctx.request.query_params.get("dashboard_modal") != "1":
        query_path += "?" + urlencode({"where": drill})
    previous_query = (
        dump({**raw, "skip": max(0, query.skip - query.take), "take": query.take})
        if query.skip and (partial != "rows")
        else ""
    )
    next_query = ""
    if more:
        next_state = {**raw, "skip": query.skip + query.take, "take": query.take}
        if query.by and not query.order_by:
            next_state["orderBy"] = [
                {key if isinstance(key, str) else key["field"]: "asc"} for key in query.by
            ]
        next_query = dump(next_state)
    available_actions = action_routes(renderer, route, ctx)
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
    record_count = 0
    rows_only = partial in {"rows", "group-window"}
    if not rows_only:
        total_state = parse_query(
            {
                "by": [],
                **summary,
                "_count": {**summary.get("_count", {}), "_all": True},
                **{key: raw[key] for key in ("where", "search") if key in raw},
            }
        )
        total_result, _, _ = await records.query(total_state, grid=True, base_where=base_where)
        if total_result["data"]:
            totals = total_result["data"][0]
            record_count = totals["_count"].pop("_all")
            if not totals["_count"]:
                del totals["_count"]
    groups = (
        field_options(records.fields, resource, "group")
        if query.by or route.method == "GET"
        else []
    )
    group_query = {
        **{key: raw[key] for key in ("where", "search") if key in raw},
        "orderBy": row_sort,
        "take": 100,
    }
    args: dict[str, Any] = {
        "rows": rows,
        "columns": cols,
        "previous_query": previous_query,
        "next_query": next_query,
        "query_path": query_path,
        "actions": action_links(ctx, available_actions),
        "row_routes": available_actions,
        "display_value": display_value,
        "totals": totals,
        "metric_labels": METRIC_LABELS,
        "record_count": record_count,
        "row_offset": row_offset,
        "row_start": row_offset + query.skip,
        "group_nodes": group_tree(
            rows,
            result["meta"]["row_offsets"],
            {
                (key if isinstance(key, str) else key["field"]): (
                    None if isinstance(key, str) else date
                )
                for key in query.by
            },
            {option["name"]: option["label"] for option in groups},
            dump(group_query) if all(isinstance(key, str) for key in query.by) else "",
            ctx.locale,
        )
        if query.by
        else [],
        "grouped": query.by is not None,
        "group_path": dump(group_path) if group_path else "",
        "group_window": partial == "group-window",
        "row_sort": dump(row_sort),
        "summary_controls": dump(overrides),
        "view_query": dump(raw),
    }
    if route.method == "POST":
        template = "obox/rows.html" if rows_only else "obox/results.html"
        return renderer.html(await renderer.fragment(template, ctx=ctx, **args), ctx.locale)
    return await renderer.page(
        ctx,
        grid.template,
        ctx.locale.gettext(grid.title or (route.grid or page.name).replace("_", " ").title()),
        route=route,
        **args,
        filters=field_options(records.fields, resource, "filter"),
        search=field_options(records.fields, resource, "search"),
        sorts=field_options(records.fields, resource, "sort"),
        groups=groups,
        initial=dump({**raw, **({"where": drill_where} if drill_where is not None else {})}),
        clear_drill=ctx.url_for(route) if drill_where is not None else "",
        messages={message: ctx.locale.gettext(message) for message in CLIENT_MESSAGES},
        group_labels=[
            ctx.locale.gettext("Group"),
            *(
                ctx.locale.ngettext("Grouped by {count} field", "Grouped by {count} fields", count)
                for count in range(1, 4)
            ),
        ],
    )
