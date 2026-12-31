from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from .core import Context
    from .db import Model
    from .views import RouteSpec
import calendar
import enum
import json
from datetime import date, timedelta
from types import SimpleNamespace

from fastapi import HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import func, inspect, select

from . import ui
from .core import call
from .db import Choices
from .i18n import gettext_noop
from .query import (
    Count,
    FilterError,
    Query,
    Search,
    coerce,
    field,
    field_label,
    loaders,
    path,
    where,
)
from .uploads import is_attachment
from .views import (
    CalendarEvent,
    CalendarView,
    CreateView,
    DeleteView,
    DetailView,
    UpdateView,
    field_names,
    uses_layout,
)

CLIENT_MESSAGES = [
    gettext_noop("Drag to reorder or use ↑ ↓"),
    gettext_noop("Find a field"),
    gettext_noop("Show all"),
    gettext_noop("Hide all"),
    gettext_noop("Remove"),
    gettext_noop("Field"),
    gettext_noop("Order"),
    gettext_noop("Ascending"),
    gettext_noop("Descending"),
    gettext_noop("Add sort field"),
    gettext_noop("Add group field"),
    gettext_noop("No fields found"),
    gettext_noop("No filter conditions are applied"),
    gettext_noop("Close"),
    gettext_noop("In this view, show records"),
    gettext_noop("All of the following are true…"),
    gettext_noop("Any of the following are true…"),
    gettext_noop("Where"),
    gettext_noop("and"),
    gettext_noop("or"),
    gettext_noop("is"),
    gettext_noop("is not"),
    gettext_noop("Find a field to filter by"),
    gettext_noop("exact date"),
    gettext_noop("Enter a date"),
    gettext_noop("Today"),
    gettext_noop("Yesterday"),
    gettext_noop("Tomorrow"),
    gettext_noop("Pick date"),
    gettext_noop("Combine"),
    gettext_noop("Compare"),
    gettext_noop("Contains"),
    gettext_noop("Starts with"),
    gettext_noop("Ends with"),
    gettext_noop("Empty"),
    gettext_noop("Has value"),
    gettext_noop("Is null"),
    gettext_noop("Is not null"),
    gettext_noop("Yes"),
    gettext_noop("No"),
    gettext_noop("Value"),
    gettext_noop("Add condition"),
    gettext_noop("Add condition group"),
    gettext_noop("Loading…"),
    gettext_noop("Load failed"),
    gettext_noop("Retry"),
    gettext_noop("Find in grid…"),
    gettext_noop("Searching…"),
    gettext_noop("Search incomplete"),
    gettext_noop("Previous result"),
    gettext_noop("Next result"),
    gettext_noop("Invalid date."),
    gettext_noop("Invalid date and time."),
    gettext_noop("Value…"),
    gettext_noop("Open calendar"),
    gettext_noop("Calendar"),
]


def value(obj: Any, path: str):
    for key in path.split("."):
        if obj is None:
            return ""
        obj = getattr(obj, key)
    return "" if obj is None else getattr(obj, "value", obj)


async def foreign_labels(ctx: Context, references: list[tuple[Any, Any, Any, Any]]):
    batches: dict[type[Model], list[tuple[Any, Any, int]]] = {}
    for column, container, key, pk in references:
        if column.foreign_keys and pk:
            target = ctx.database.models[next(iter(column.foreign_keys)).column.table.name]
            if isinstance(pk, str) and (not pk.isdecimal() or len(pk) > 10 or int(pk) > 2**31 - 1):
                continue
            batches.setdefault(target, []).append((container, key, int(pk)))
    for target, items in batches.items():
        ids = {pk for _, _, pk in items}
        labels = {
            row.id: str(row)
            for row in await ctx.db.scalars(ctx.q(target).where(target.id.in_(ids)))
        }
        for container, key, pk in items:
            container[key] = labels.get(pk, "")


def fields(m: type[Model]):
    return [c.key for c in inspect(m).columns if not c.info.get("hidden")]


def related_route(ctx: Context, m: type[Model], action: str) -> RouteSpec | None:
    mode = ctx.spec.action
    prefix = ctx.spec.name.rsplit(".", 1)[0] if ctx.spec.name.endswith("." + mode) else None
    spec = (
        ctx.reg.routes.get(f"{prefix}.{action}")
        if prefix is not None
        else ctx.reg.find(m, action)
    )
    if spec and spec.action == action and getattr(spec.view, "model", None) is m:
        return spec
    return None


def link(ctx: Context, m: type[Model], action: str, pk: int | None = None, **kw: Any):
    spec = ctx.reg.find(m, action)
    if not spec or not ctx.has_perm(spec.perm):
        return None
    return ctx.url(spec.name, **({"id": pk} if pk else {}), **kw)


async def render(ctx: Context, template: str, **data: Any):
    from .components import node_context

    data.update(await node_context(ctx))
    spec = ctx.spec
    v = spec.view
    tabs, sidebar = ctx.page_navigation()
    return HTMLResponse(
        ctx.render(
            v.template_name or template,
            spec=spec,
            view=v,
            tabs=tabs,
            sidebar=sidebar,
            fragment=ctx.fragment,
            value=value,
            **data,
        )
    )


async def bulk(ctx: Context):
    from .components import data, part, read, render_layout, tree_values

    view = ctx.spec.view
    action_name = ctx.request.path_params["action"]
    action = ctx.reg.actions.get(view, {}).get(action_name)
    if action is None:
        raise HTTPException(404)
    if not ctx.has_perm(action.perm):
        raise HTTPException(403)

    model = view.model
    form_cls = action.form
    needs_modal = form_cls is not None or action.confirm is not None
    available = ctx.base_queryset
    apply = ctx.text("_apply") == "1"
    if apply and not needs_modal:
        raise HTTPException(422, gettext_noop("Invalid item"))

    raw: list[Any]
    raw_ids = ""
    across = False
    if apply and action.selection_field is not None:
        raw = ctx.form.getlist(action.selection_field)
    else:
        across = ctx.text("_all") == "1"
        raw_ids = ctx.text("_ids")
        try:
            raw = json.loads(raw_ids)
        except (ValueError, RecursionError) as exc:
            raise HTTPException(422, gettext_noop("Invalid item")) from exc
    if type(raw) is not list:
        raise HTTPException(422, gettext_noop("Invalid item"))
    try:
        ids = {int(str(x)) for x in raw}
    except ValueError as exc:
        raise HTTPException(422, gettext_noop("Invalid item")) from exc
    source = available if (apply and action.selection_field is not None) else ctx.queryset
    stmt = source.where(~model.id.in_(ids) if across else model.id.in_(ids))
    selected = {row.id: row for row in await ctx.db.scalars(stmt.order_by(model.id))}
    if not selected or (not across and ids != selected.keys()):
        raise HTTPException(422, gettext_noop("Invalid item"))
    rows = list(selected.values())

    form_nodes: dict[str, ui.Component] = (
        (ctx.reg.nodes[form_cls] if form_cls in ctx.reg.nodes else ui.graph(form_cls))
        if form_cls is not None
        else {}
    )
    bases: dict[str, tuple[type[Model], Any]] = {}
    if action.selection_field is not None:
        sel_node = form_nodes[action.selection_field]
        if sel_node.data is None or sel_node.data is model:
            bases[action.selection_field] = (model, available)

    if needs_modal and not apply:
        selection_label = view.label or model.__label__ or model.__name__
        extra: dict[str, Any] = {
            "selection_label": selection_label,
            "submit_label": action.submit_label,
        }
        initial: dict[str, Any] = (
            {action.selection_field: [str(row.id) for row in rows]}
            if action.selection_field is not None
            else {}
        )
        form_parts: dict[str, str] = {}
        if form_cls is not None:
            if hook := getattr(ctx.view_instance(form_cls), "context", None):
                extra.update(await call(hook, ctx, rows, available) or {})
            if uses_layout(form_cls):
                form_html, form_parts = await render_layout(
                    ctx,
                    form_cls,
                    form_nodes,
                    extra_context=extra,
                    in_form=True,
                    initial=initial,
                    bases=bases,
                )
                extra["form_html"] = form_html
            else:
                form_parts = {
                    k: await part(
                        ctx, c, form_nodes, in_form=True, initial=initial, bases=bases
                    )
                    for k, c in form_nodes.items()
                    if c.parent is None
                }
        template = (
            action.template_name
            or (form_cls.template_name if form_cls is not None else None)
            or "bulk.html"
        )
        return HTMLResponse(
            ctx.render(
                template,
                action=action,
                rows=rows,
                raw_ids=raw_ids,
                across=across,
                c=SimpleNamespace(**form_parts),
                parts=[html for html in form_parts.values() if html],
                **extra,
            )
        )

    values: dict[str, Any] = {}
    if form_cls is not None:
        for name, node in form_nodes.items():
            if node.parent is not None or not isinstance(node, ui.TextInput):
                continue
            field_name = node.field_name or name
            label = node.label or name
            try:
                val = read(ctx, node)
            except ValueError as exc:
                raise HTTPException(
                    422,
                    {
                        "field": field_name,
                        "message": ctx.locale.gettext(
                            gettext_noop("{field} is invalid"),
                            field=ctx.locale.gettext(label),
                        ),
                    },
                ) from exc
            empty = (
                val in (None, "", [])
                or val is False
                or (isinstance(val, str) and not val.strip())
            )
            if node.required and empty:
                raise HTTPException(
                    422,
                    {
                        "field": field_name,
                        "message": ctx.locale.gettext(
                            gettext_noop("{field} is required"),
                            field=ctx.locale.gettext(label),
                        ),
                    },
                )
            if isinstance(val, str):
                if node.maxlength is not None and len(val) > node.maxlength:
                    raise HTTPException(422, {"field": field_name, "message": label})
                val = val.strip()
            if isinstance(node, ui.Select) and not empty:
                base_entry = bases.get(name)
                base_model: type[Model] | None = base_entry[0] if base_entry is not None else None
                base_stmt: Any = base_entry[1] if base_entry is not None else None
                payload = await data(
                    ctx, node, False, base=base_stmt, fallback_model=base_model
                )
                target_model = node.data or base_model
                if isinstance(node, ui.TreeSelect):
                    allowed = tree_values(payload.get("nodes", []))
                else:
                    allowed = {str(k) for k, _ in payload.get("options", [])}
                if isinstance(node, ui.MultiSelect):
                    selected_items = cast("list[Any]", val) if isinstance(val, list) else []
                    if any(str(item) not in allowed for item in selected_items):
                        raise HTTPException(
                            422,
                            {
                                "field": field_name,
                                "message": ctx.locale.gettext(
                                    gettext_noop("Invalid value for {field}"),
                                    field=ctx.locale.gettext(label),
                                ),
                            },
                        )
                    if target_model is not None:
                        col = field(target_model, node.value)
                        val = [coerce(col, str(item), ctx) for item in selected_items]
                else:
                    if str(val) not in allowed:
                        raise HTTPException(
                            422,
                            {
                                "field": field_name,
                                "message": ctx.locale.gettext(
                                    gettext_noop("Invalid value for {field}"),
                                    field=ctx.locale.gettext(label),
                                ),
                            },
                        )
                    if target_model is not None:
                        val = coerce(field(target_model, node.value), str(val), ctx)
            values[name] = val
        form_data = SimpleNamespace(**values)
        if clean_hook := getattr(ctx.view_instance(form_cls), "clean", None):
            cleaned = await call(clean_hook, ctx, rows, form_data)
            if cleaned:
                values.update(cleaned)
                form_data = SimpleNamespace(**values)
    else:
        form_data = None

    fn = action.handler
    is_view_method = any(vars(cls).get(fn.__name__) is fn for cls in view.__mro__)
    bound_handler = getattr(ctx.view_instance(view), fn.__name__) if is_view_method else fn
    ctx.queryset = stmt
    response = (
        await call(bound_handler, ctx, stmt, form_data)
        if form_cls is not None
        else await call(bound_handler, ctx, stmt)
    )
    if response is not None:
        return response
    ctx.emit("obox:saved", count=len(rows))
    return HTMLResponse("", 204)


async def grid(ctx: Context):
    from .components import partial

    v = ctx.spec.view
    m = v.model
    p = ctx.params
    explicit = field_names(v)
    names = [
        k
        for k in (explicit if explicit is not None else fields(m))
        if not is_attachment(m, k) and (k != "id" or explicit is not None)
    ]
    allowed = set(v.filters)
    try:
        conditions = [json.loads(p.get("where", "{}"))]
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, gettext_noop("Invalid JSON in 'where'.")) from exc
    for k, x in p.items():
        if k.startswith("f.") and x:
            criterion = x
            if ".." in x:
                lo, hi = x.split("..", 1)
                criterion = {"gte": lo, "lte": hi}
            conditions.append({k[2:]: criterion})
    try:
        filters = where(m, {"AND": conditions}, ctx, allowed)
    except FilterError as exc:
        raise HTTPException(422, ctx.locale.gettext(exc.message, **exc.values)) from exc
    group_fields = list(
        dict.fromkeys([*names, *v.filters, *(k.removeprefix("-") for k in v.grouping)])
    )

    def ordering(key: str, choices: list[str]):
        parts = p[key].split(",") if p.get(key) else []
        seen: set[str] = set()
        for part in parts:
            name = part.removeprefix("-")
            if name in seen or name not in choices:
                raise HTTPException(
                    422,
                    ctx.locale.gettext(
                        gettext_noop("Invalid or duplicate field '{field}' in '{param}'."),
                        field=name,
                        param=key,
                    ),
                )
            seen.add(name)
        return parts

    grouping = ordering("group", group_fields) if "group" in p else list(v.grouping)
    sorts = ordering("sort", list(names)) if "sort" in p else list(v.ordering)
    order = [*grouping, *sorts, "id"]
    search = Search(v.search, p["q"]) if v.search and p.get("q") else None

    def statement(**kw: Any):
        return Query(m, search=search, **kw).compile(ctx, base=ctx.base_queryset).where(filters)

    ctx.queryset = stmt = statement(order_by=order)
    if "component" in ctx.request.path_params:
        return await partial(ctx)
    if "action" in ctx.request.path_params:
        return await bulk(ctx)
    update_spec = related_route(ctx, m, "update")
    update_view = (
        update_spec.view
        if update_spec
        and issubclass(update_spec.view, UpdateView)
        and ctx.has_perm(update_spec.perm)
        else None
    )
    delete_spec = related_route(ctx, m, "delete")
    delete_view = (
        delete_spec.view
        if delete_spec
        and issubclass(delete_spec.view, DeleteView)
        and ctx.has_perm(delete_spec.perm)
        else None
    )
    has_custom_check = (
        update_view is not None and update_view.can_update is not UpdateView.can_update
    ) or (delete_view is not None and delete_view.can_delete is not DeleteView.can_delete)

    async def record_url(pk: int, obj: Any | None = None):
        if (
            update_spec is not None
            and update_view is not None
            and (
                obj is None
                or await call(ctx.view_instance(update_view).can_update, ctx, obj)
                or (
                    delete_view is not None
                    and await call(ctx.view_instance(delete_view).can_delete, ctx, obj)
                )
            )
        ):
            return ctx.url(update_spec.name, id=pk)
        return link(ctx, m, "read", pk)

    if "_neighbors" in p:
        try:
            current = int(p["_neighbors"])
        except ValueError as exc:
            raise HTTPException(422, gettext_noop("Invalid item")) from exc
        columns = [path(m, key.removeprefix("-"))[1] for key in order]
        ordering_columns = [
            col.desc() if key.startswith("-") else col
            for key, col in zip(order, columns, strict=True)
        ]
        # Apply the id filter outside the window so it sees the entire filtered grid.
        neighbors = (
            stmt.order_by(None)
            .with_only_columns(
                m.id,
                func.lag(m.id).over(order_by=ordering_columns),
                func.lead(m.id).over(order_by=ordering_columns),
            )
            .subquery()
        )
        row = (await ctx.db.execute(select(neighbors).where(neighbors.c.id == current))).first()
        neighbor_ids = [pk for pk in (row[1], row[2]) if pk is not None] if row else []
        neighbor_objs: dict[int, Any] = {}
        if neighbor_ids and has_custom_check:
            neighbor_objs = {
                item.id: item
                for item in await ctx.db.scalars(ctx.q(m).where(m.id.in_(neighbor_ids)))
            }
        return JSONResponse(
            [
                await record_url(pk, neighbor_objs.get(pk)) if pk is not None else None
                for pk in ((row[1], row[2]) if row else (None, None))
            ]
        )
    total = (
        (await ctx.db.execute(statement(aggregates={"total_rows": Count(), **v.summary})))
        .mappings()
        .one()
    )
    ctx.total = total["total_rows"]
    # Group keys are already joined by order_by. Count before LIMIT/OFFSET.
    partitions: list[Any] = []
    for key in grouping:
        column = path(m, key.removeprefix("-"))[1]
        partitions.append(column)
        stmt = stmt.add_columns(column, func.count().over(partition_by=partitions))
    actions = [
        a
        for a in v.row_actions
        if ctx.has_perm(getattr(a, "perm", None)) and ctx.has_perm(ctx.reg.routes[a.target].perm)
    ]
    for a in actions:
        stmt = stmt.add_columns(a.when.sql(m, ctx) if a.when else m.id)
    try:
        page = max(1, int(p.get("page", 1)))
    except ValueError as exc:
        raise HTTPException(422, gettext_noop("'page' must be an integer.")) from exc
    size = getattr(v, "page_size", 25)
    rows: list[Any] = []
    previous: list[Any] = []

    async def row_action_allowed(action: ui.Link, obj: Any) -> bool:
        target_obj = ctx.view_instance(ctx.reg.routes[action.target].view)
        if isinstance(target_obj, UpdateView):
            return bool(await call(target_obj.can_update, ctx, obj))
        if isinstance(target_obj, DeleteView):
            return bool(await call(target_obj.can_delete, ctx, obj))
        if isinstance(target_obj, DetailView):
            return bool(await call(target_obj.can_read, ctx, obj))
        return True

    for obj, *flags in await ctx.db.execute(
        stmt.options(*loaders(m, names)).limit(size).offset((page - 1) * size)
    ):
        keys = flags[: len(grouping) * 2 : 2]
        counts = flags[1 : len(grouping) * 2 : 2]
        del flags[: len(grouping) * 2]
        links = [
            (a.label, ctx.url(a.target, id=obj.id))
            for a, flag in zip(actions, flags, strict=True)
            if flag and await row_action_allowed(a, obj)
        ]
        headers = [
            (keys[i], counts[i]) for i in range(len(keys)) if previous[: i + 1] != keys[: i + 1]
        ]
        previous = keys
        rows.append(
            (
                obj.id,
                headers,
                links,
                await record_url(obj.id, obj),
                [value(obj, k) for k in names],
            )
        )

    columns = [path(m, k)[1] for k in names]
    await foreign_labels(
        ctx,
        [
            (column, cells, i, cells[i])
            for i, column in enumerate(columns)
            if column.foreign_keys
            for *_, cells in rows
        ],
    )

    def change(**kw: Any):
        params = {key: value for key, value in {**p, **kw}.items() if value is not None}
        if "where" in params:
            params["where"] = conditions[0]
        return ctx.url(ctx.spec.name, **params)

    def sort_url(field: str):
        parts = p["sort"].split(",") if p.get("sort") else []
        index = next((i for i, part in enumerate(parts) if part.removeprefix("-") == field), None)
        if index is None:
            parts.insert(0, field)
        elif parts[index] == field:
            parts[index] = "-" + field
        else:
            parts.pop(index)
        return change(sort=",".join(parts) or None, page=1)

    choice_labels: dict[str, dict[str, str]] = {}
    choice_colors: dict[str, dict[str, str]] = {}
    filter_choices: dict[str, dict[str, str]] = {}
    for k in group_fields:
        col_typ = path(m, k)[1].type.python_type
        if isinstance(col_typ, type) and issubclass(col_typ, Choices):
            choice_labels[k] = {
                member.value: ctx.locale.gettext(member.label) for member in col_typ
            }
            if colors := col_typ.colors():
                choice_colors[k] = dict(colors)
            if k in allowed:
                filter_choices[k] = choice_labels[k]
        elif k in allowed and isinstance(col_typ, type) and issubclass(col_typ, enum.Enum):
            filter_choices[k] = {str(member.value): str(member.value) for member in col_typ}

    create_spec = related_route(ctx, m, "create")
    create_url = (
        ctx.url(create_spec.name)
        if create_spec
        and ctx.has_perm(create_spec.perm)
        and (
            not issubclass(create_spec.view, CreateView)
            or await call(ctx.view_instance(create_spec.view).can_create, ctx)
        )
        else None
    )

    grid_actions = [
        act for act in ctx.reg.actions.get(v, {}).values() if ctx.has_perm(act.perm)
    ]

    return await render(
        ctx,
        "grid.html",
        actions=grid_actions,
        groups=[k.removeprefix("-") for k in grouping],
        kinds={k: path(m, k)[1].type.python_type.__name__ for k in names},
        choice_labels=choice_labels,
        choice_colors=choice_colors,
        config={
            "fields": names,
            "labels": {
                k: ctx.locale.gettext(field_label(m, k, v.labels))
                for k in group_fields
            },
            "messages": {message: ctx.locale.gettext(message) for message in CLIENT_MESSAGES},
            "filters": {k: path(m, k)[1].type.python_type.__name__ for k in v.filters},
            "choices": filter_choices,
            "group": grouping,
            "sort": sorts,
            "where": conditions,
        },
        rows=rows,
        names=names,
        sort_url=sort_url,
        create=create_url,
        total=total,
        page=page,
        size=size,
        change=change,
        modal=getattr(v, "modal", False),
    )


async def month(ctx: Context):
    from .components import partial

    v = ctx.spec.view
    m = v.model
    try:
        first = date.fromisoformat(ctx.params.get("month", ctx.today().strftime("%Y-%m")) + "-01")
    except ValueError as exc:
        raise HTTPException(422, gettext_noop("'month' must use YYYY-MM format.")) from exc
    weeks = calendar.Calendar().monthdatescalendar(first.year, first.month)
    day = getattr(m, v.date_field)
    ctx.queryset = ctx.queryset.where(day.between(weeks[0][0], weeks[-1][-1])).order_by(day)
    if "component" in ctx.request.path_params:
        return await partial(ctx)
    cal_fields = field_names(v) or ()
    stmt = ctx.queryset.options(*loaders(m, cal_fields))
    cal_view = ctx.view_instance(v)
    format_event = cal_view.event if isinstance(cal_view, CalendarView) else None
    update_spec = related_route(ctx, m, "update")
    update_view = (
        update_spec.view
        if update_spec
        and issubclass(update_spec.view, UpdateView)
        and ctx.has_perm(update_spec.perm)
        else None
    )
    delete_spec = related_route(ctx, m, "delete")
    delete_view = (
        delete_spec.view
        if delete_spec
        and issubclass(delete_spec.view, DeleteView)
        and ctx.has_perm(delete_spec.perm)
        else None
    )
    events: dict[date, list[tuple[str | CalendarEvent, str | None]]] = {}
    for obj in await ctx.db.scalars(stmt):
        event = format_event(obj) if format_event else None
        event_url = (
            ctx.url(update_spec.name, id=obj.id)
            if update_spec is not None
            and update_view is not None
            and (
                await call(ctx.view_instance(update_view).can_update, ctx, obj)
                or (
                    delete_view is not None
                    and await call(ctx.view_instance(delete_view).can_delete, ctx, obj)
                )
            )
            else link(ctx, m, "read", obj.id)
        )
        events.setdefault(getattr(obj, v.date_field), []).append(
            (
                event or " · ".join(str(ctx.locale.format(value(obj, f))) for f in cal_fields),
                event_url,
            )
        )

    def add(d: Any):
        return [
            (
                a.label,
                ctx.url(
                    a.target, **{"initial." + k: x.format(date=d) for k, x in a.initial.items()}
                ),
            )
            for a in v.day_actions
            if ctx.has_perm(ctx.reg.routes[a.target].perm)
        ]

    def nav(n: int):
        return ctx.url(ctx.spec.name, month=(first + timedelta(days=n)).strftime("%Y-%m"))

    return await render(
        ctx,
        "calendar.html",
        weeks=weeks,
        events=events,
        add=add,
        prev=nav(-1),
        next=nav(32),
        first=first,
    )


async def prepare_queryset(ctx: Context):
    view = ctx.spec.view
    if hasattr(view, "model"):
        ctx.queryset = Query(view.model, where=view.where).compile(ctx)
    if hook := getattr(ctx.view_instance(view), "get_queryset", None):
        ctx.queryset = await call(hook, ctx, ctx.queryset)
    ctx.base_queryset = ctx.queryset


async def screen(ctx: Context):
    from .components import partial
    from .records import record

    await prepare_queryset(ctx)
    match ctx.spec.action:
        case "list":
            return await grid(ctx)
        case "calendar":
            return await month(ctx)
        case "view":
            if "component" in ctx.request.path_params:
                return await partial(ctx)
            return await render(ctx, "page.html")
        case _:
            return await record(ctx)
