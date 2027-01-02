from __future__ import annotations

import calendar
import enum
import inspect
import json
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import func, select
from sqlalchemy import inspect as sa_inspect
from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, JSONResponse, Response

from . import ui
from .core import ValidationError, call
from .db import Choices
from .excel import export_csv, export_xlsx, generate_import_template, parse_xlsx_rows
from .fieldtypes import encode_pk, pk_columns, pk_condition
from .forms import ModelForm
from .i18n import gettext_noop
from .query import (
    Aggregate,
    Avg,
    Count,
    FilterError,
    Max,
    Min,
    Query,
    Search,
    Sum,
    coerce,
    decode_cursor,
    encode_cursor,
    field,
    field_label,
    keyset_condition,
    loaders,
    order_clause,
    path,
    where,
)
from .services import get_service
from .tasks import task
from .uploads import is_attachment
from .views import (
    CalendarEvent,
    CalendarView,
    CreateView,
    DeleteView,
    DetailView,
    GridPreference,
    ImportView,
    RouteSpec,
    Selection,
    UpdateView,
    field_names,
    uses_layout,
)

if TYPE_CHECKING:
    from .core import Context
    from .db import Model

__all__ = [
    "CLIENT_MESSAGES",
    "analytics_screen",
    "bulk",
    "calendar_move",
    "fields",
    "foreign_labels",
    "grid",
    "import_screen",
    "link",
    "month",
    "prepare_queryset",
    "related_route",
    "render",
    "row_action_endpoint",
    "screen",
    "value",
]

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

_AGG_MAP: dict[str, Any] = {
    "count": Count,
    "sum": Sum,
    "avg": Avg,
    "min": Min,
    "max": Max,
}


def value(obj: Any, dotted: str) -> Any:
    for key in dotted.split("."):
        if obj is None:
            return ""
        obj = getattr(obj, key, None)
    return "" if obj is None else getattr(obj, "value", obj)


async def foreign_labels(ctx: Context, references: list[tuple[Any, Any, Any, Any]]) -> None:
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


def fields(m: type[Model]) -> list[str]:
    return [c.key for c in sa_inspect(m).columns if not c.info.get("hidden")]


def related_route(ctx: Context, m: type[Model], action: str) -> RouteSpec | None:
    mode = ctx.spec.action
    prefix = ctx.spec.name.rsplit(".", 1)[0] if ctx.spec.name.endswith("." + mode) else None
    if prefix is not None:
        spec = ctx.reg.routes.get(f"{prefix}.{action}")
        if spec is None and action == "grid":
            spec = ctx.reg.routes.get(f"{prefix}.list")
    else:
        spec = ctx.reg.find(m, action)
    if spec and spec.action == action and getattr(spec.view, "model", None) is m:
        return spec
    return None


def link(ctx: Context, m: type[Model], action: str, pk: Any = None, **kw: Any) -> str | None:
    spec = ctx.reg.find(m, action)
    if not spec or not ctx.has_perm(spec.perm):
        return None
    return ctx.url(spec.name, **({"id": pk} if pk else {}), **kw)


async def render(ctx: Context, template: str, **data: Any) -> HTMLResponse:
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


def _normalize_summary(summary_cfg: Mapping[str, Any]) -> dict[str, Aggregate]:
    out: dict[str, Aggregate] = {}
    for col_name, spec in summary_cfg.items():
        if isinstance(spec, Aggregate):
            out[col_name] = spec
        elif isinstance(spec, str) and spec.lower() in _AGG_MAP:
            fn = _AGG_MAP[spec.lower()]
            out[col_name] = fn() if spec.lower() == "count" else fn(col_name)
    return out


def _normalize_group_summary(
    group_summary_cfg: Mapping[str, Any],
) -> list[tuple[str, str, Aggregate]]:
    specs: list[tuple[str, str, Aggregate]] = []
    for col_name, raw in group_summary_cfg.items():
        ops = [raw] if isinstance(raw, (str, Aggregate)) else list(cast("Sequence[Any]", raw))
        for op in ops:
            if isinstance(op, Aggregate):
                specs.append((f"{col_name}_{op.name}", op.name, op))
            elif isinstance(op, str) and op.lower() in _AGG_MAP:
                op_name = op.lower()
                fn = _AGG_MAP[op_name]
                agg = fn() if op_name == "count" else fn(col_name)
                specs.append((f"{col_name}_{op_name}", op_name, agg))
    return specs


@task(name="obox.bulk_action")
async def _run_bulk_action_task(
    *,
    view_name: str,
    action_name: str,
    ids: list[Any],
    user_id: int | None = None,
    form_values: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from .core import current

    ctx = current.get(None)
    if ctx is None:
        raise RuntimeError("Background bulk action requires active Obox Context")
    if user_id is not None and getattr(ctx.user, "id", None) != user_id:
        user = await ctx.db.get(ctx.reg.user_model, user_id)
        if user is None or not user.is_active:
            raise HTTPException(403)
        ctx.user = user
    spec = ctx.reg.routes.get(view_name)
    if spec is None or not ctx.has_perm(spec.perm):
        raise HTTPException(403)
    action = ctx.reg.actions.get(spec.view, {}).get(action_name)
    if action is None or not ctx.has_perm(action.perm):
        raise HTTPException(403)
    model = spec.view.model
    pk_col = pk_columns(model)[0]
    stmt = ctx.q(model).where(pk_col.in_(ids))
    fn = action.handler
    is_view_method = any(vars(cls).get(fn.__name__) is fn for cls in spec.view.__mro__)
    bound_handler = getattr(ctx.view_instance(spec.view), fn.__name__) if is_view_method else fn
    selection = Selection(ctx, model, stmt)
    if action.form is not None:
        vals = form_values or {}
        await call(bound_handler, selection, SimpleNamespace(cleaned_data=vals, **vals))
    else:
        await call(bound_handler, selection)
    return {"count": len(ids)}


@task(name="obox.import_rows")
async def _run_import_task(
    *,
    view_name: str,
    rows: list[dict[str, Any]],
    import_fields: list[str],
    user_id: int | None = None,
) -> dict[str, Any]:
    from .core import current

    ctx = current.get(None)
    if ctx is None:
        raise RuntimeError("Background import requires active Obox Context")
    if user_id is not None and getattr(ctx.user, "id", None) != user_id:
        user = await ctx.db.get(ctx.reg.user_model, user_id)
        if user is None or not user.is_active:
            raise HTTPException(403)
        ctx.user = user
    spec = ctx.reg.routes.get(view_name)
    if spec is None or not ctx.has_perm(spec.perm):
        raise HTTPException(403)
    v = cast("type[ImportView]", spec.view)
    m = v.model
    form_cls: type[ModelForm] = (
        v.form_class
        if v.form_class is not None and issubclass(v.form_class, ModelForm)
        else ModelForm.for_model(m, fields=import_fields)
    )
    service = get_service(m, ctx=ctx)
    raw_key = v.key
    key_fields = [raw_key] if isinstance(raw_key, str) else list(raw_key) if raw_key else []
    count = 0
    for row_data in rows:
        existing = None
        if key_fields and all(kf in row_data and row_data[kf] is not None for kf in key_fields):
            lookup_stmt = service.get_queryset(ctx)
            for kf in key_fields:
                lookup_stmt = lookup_stmt.where(getattr(m, kf) == row_data[kf])
            existing = await ctx.db.scalar(lookup_stmt)
        form = form_cls(row_data, instance=existing, ctx=ctx)
        if not await form.is_valid():
            raise HTTPException(422, str(form.errors or form.non_field_errors))
        if existing is not None:
            await service.update(existing, form.writable_data(), ctx=ctx)
        else:
            await service.create(form.writable_data(), ctx=ctx)
        count += 1
    return {"imported": count}


async def bulk(ctx: Context) -> Response:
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
            raw = json.loads(raw_ids) if raw_ids else []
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
                    k: await part(ctx, c, form_nodes, in_form=True, initial=initial, bases=bases)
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

    form_data: Any = None
    if form_cls is not None:
        from .forms import Field as FormField
        from .forms import Form as DeclarativeForm

        raw_clean = getattr(form_cls, "clean", None)
        has_bulk_clean = (
            raw_clean is not None
            and raw_clean is not DeclarativeForm.clean
            and len(inspect.signature(raw_clean).parameters) >= 3
        )
        has_declarative_fields = issubclass(form_cls, DeclarativeForm) and any(
            isinstance(v, FormField) for cls in form_cls.__mro__ for v in vars(cls).values()
        )
        if form_nodes or (has_bulk_clean and not has_declarative_fields):
            values: dict[str, Any] = {}
            for name, node in form_nodes.items():
                if node.parent is not None or not isinstance(node, ui.TextInput):
                    continue
                field_name = node.field_name or name
                lbl = node.label or name
                try:
                    val = read(ctx, node)
                except ValueError as exc:
                    raise ValidationError(
                        ctx.locale.gettext(
                            gettext_noop("{field} is invalid"),
                            field=ctx.locale.gettext(lbl),
                        ),
                        field=field_name,
                    ) from exc
                empty = (
                    val in (None, "", [])
                    or val is False
                    or (isinstance(val, str) and not val.strip())
                )
                if node.required and empty:
                    raise ValidationError(
                        ctx.locale.gettext(
                            gettext_noop("{field} is required"),
                            field=ctx.locale.gettext(lbl),
                        ),
                        field=field_name,
                    )
                if isinstance(val, str):
                    if node.maxlength is not None and len(val) > node.maxlength:
                        raise ValidationError(lbl, field=field_name)
                    val = val.strip()
                if isinstance(node, ui.Select) and not empty:
                    base_entry = bases.get(name)
                    base_model = base_entry[0] if base_entry is not None else None
                    base_stmt = base_entry[1] if base_entry is not None else None
                    payload = await data(
                        ctx, node, False, base=base_stmt, fallback_model=base_model
                    )
                    target_model = node.data or base_model
                    if isinstance(node, ui.TreeSelect):
                        allowed_vals = tree_values(payload.get("nodes", []))
                    else:
                        allowed_vals = {str(k) for k, _ in payload.get("options", [])}
                    if isinstance(node, ui.MultiSelect):
                        selected_items = cast("list[Any]", val) if isinstance(val, list) else []
                        if any(str(item) not in allowed_vals for item in selected_items):
                            raise ValidationError(
                                ctx.locale.gettext(
                                    gettext_noop("Invalid value for {field}"),
                                    field=ctx.locale.gettext(lbl),
                                ),
                                field=field_name,
                            )
                        if target_model is not None:
                            col = field(target_model, node.value)
                            val = [coerce(col, str(item), ctx) for item in selected_items]
                    else:
                        if str(val) not in allowed_vals:
                            raise ValidationError(
                                ctx.locale.gettext(
                                    gettext_noop("Invalid value for {field}"),
                                    field=ctx.locale.gettext(lbl),
                                ),
                                field=field_name,
                            )
                        if target_model is not None:
                            val = coerce(field(target_model, node.value), str(val), ctx)
                values[name] = val
            form_data = SimpleNamespace(cleaned_data=values, **values)
            if has_bulk_clean:
                clean_hook = cast("Any", ctx.view_instance(form_cls)).clean
                cleaned = await call(clean_hook, ctx, rows, form_data)
                if cleaned:
                    values.update(cleaned)
                    form_data = SimpleNamespace(cleaned_data=values, **values)
        elif issubclass(form_cls, DeclarativeForm):
            inst = form_cls(ctx.form, ctx=ctx)
            if not await inst.is_valid():
                first_field = next(iter(inst.errors), None)
                msg = (
                    inst.errors[first_field][0]
                    if first_field
                    else (inst.non_field_errors[0] if inst.non_field_errors else "Invalid form")
                )
                raise ValidationError(msg, field=first_field)
            form_data = inst

    if action.background_over is not None and len(rows) > action.background_over:
        raw_vals = getattr(form_data, "cleaned_data", None)
        task_rec = await _run_bulk_action_task.enqueue(
            view_name=ctx.spec.name,
            action_name=action.name,
            ids=[r.id for r in rows],
            user_id=getattr(ctx.user, "id", None),
            form_values=(
                dict(cast("Mapping[str, Any]", raw_vals)) if isinstance(raw_vals, Mapping) else None
            ),
        )
        ctx.toast(ctx.locale.gettext("Action queued in background."), color="info")
        return HTMLResponse("", 202, headers={"X-Obox-Task-Id": task_rec.task_id})

    fn = action.handler
    is_view_method = any(vars(cls).get(fn.__name__) is fn for cls in view.__mro__)
    bound_handler = getattr(ctx.view_instance(view), fn.__name__) if is_view_method else fn
    ctx.queryset = stmt
    selection = Selection(ctx, model, stmt)

    response = (
        await call(bound_handler, selection, form_data)
        if form_cls is not None
        else await call(bound_handler, selection)
    )
    if response is not None:
        return response
    ctx.emit("obox:saved", count=len(rows))
    return HTMLResponse("", 204)


async def row_action_endpoint(ctx: Context) -> Response:
    """Execute a @grid.row_action method on a single record (UC17.8)."""
    view = ctx.spec.view
    action_name = ctx.request.path_params["row_action"]
    pk_raw = ctx.request.path_params["id"]
    ract = ctx.reg.row_actions_map.get(view, {}).get(action_name)
    if ract is None:
        raise HTTPException(404)
    if not ctx.has_perm(ract.perm):
        raise HTTPException(403)
    model = view.model
    try:
        cond = pk_condition(model, pk_raw)
    except (ValueError, TypeError) as exc:
        raise HTTPException(404) from exc
    obj = await ctx.db.scalar(ctx.base_queryset.where(cond))
    if obj is None:
        raise HTTPException(404)
    bound = getattr(ctx.view_instance(view), ract.handler.__name__)
    sig_params = list(inspect.signature(bound).parameters)
    if ract.form is not None:
        from .forms import Form as DeclarativeForm

        form_inst: Any = None
        if issubclass(ract.form, DeclarativeForm):
            form_inst = ract.form(ctx.form, ctx=ctx)
            if not await form_inst.is_valid():
                raise HTTPException(422, str(form_inst.errors or form_inst.non_field_errors))
        res = (
            await call(bound, ctx, obj, form_inst)
            if len(sig_params) >= 3
            else await call(bound, obj, form_inst)
        )
    else:
        res = await call(bound, ctx, obj) if len(sig_params) >= 2 else await call(bound, obj)
    if isinstance(res, Response):
        return res
    ctx.emit("obox:saved", id=obj.id)
    return HTMLResponse("", 204)


async def grid(ctx: Context) -> Response:
    from .components import partial

    v = ctx.spec.view
    view_inst = ctx.view_instance(v)
    m = v.model
    p = ctx.params
    annotations_meta = ctx.reg.annotations_map.get(v, {})
    displays_meta = ctx.reg.displays_map.get(v, {})
    annotations_exprs = {k: ann.fn(view_inst) for k, ann in annotations_meta.items()}

    explicit = field_names(v)
    names = [
        k
        for k in (explicit if explicit is not None else fields(m))
        if not is_attachment(m, k) and (k != "id" or explicit is not None)
    ]
    sql_names = [k for k in names if k not in displays_meta]
    db_path_names = [k for k in sql_names if k not in annotations_exprs]
    allowed = set(v.filterable)

    try:
        conditions: list[Any] = [json.loads(p.get("where", "{}"))]
    except (ValueError, RecursionError) as exc:
        raise FilterError(gettext_noop("Invalid JSON in 'where'.")) from exc
    for k, x in p.items():
        if k.startswith("f.") and x:
            criterion: Any = x
            if ".." in x:
                lo, hi = x.split("..", 1)
                criterion = {"gte": lo, "lte": hi}
            conditions.append({k[2:]: criterion})
    filters = where(m, {"AND": conditions}, ctx, allowed, extra_columns=annotations_exprs)

    group_fields = list(
        dict.fromkeys([*sql_names, *allowed, *(k.removeprefix("-") for k in v.grouping)])
    )
    sortable_fields = list(dict.fromkeys([*sql_names, *allowed]))

    def ordering_param(key: str, choices: list[str]) -> list[str]:
        parts = p[key].split(",") if p.get(key) else []
        seen: set[str] = set()
        for part_item in parts:
            name = part_item.removeprefix("-")
            if name in seen or name not in choices:
                raise FilterError(
                    gettext_noop("Invalid or duplicate field '{field}' in '{param}'."),
                    field=name,
                    param=key,
                )
            seen.add(name)
        return parts

    grouping: list[str] = (
        ordering_param("group", group_fields) if "group" in p else list(v.grouping)
    )
    default_order: list[str] = list(await call(view_inst.get_ordering, ctx) or [])
    sorts: list[str] = (
        ordering_param("sort", sortable_fields) if "sort" in p else list(default_order)
    )
    pk_keys = [c.key for c in pk_columns(m)]
    order: list[str] = [
        *grouping,
        *sorts,
        *(k for k in pk_keys if k not in grouping and k not in sorts),
    ]
    accent_ins = bool(getattr(v, "accent_insensitive", False)) or p.get("accent_insensitive") == "1"
    search = (
        Search(v.search, p["q"], accent_insensitive=accent_ins) if v.search and p.get("q") else None
    )

    def statement(**kw: Any) -> Any:
        return (
            Query(m, search=search, annotations=annotations_exprs, **kw)
            .compile(ctx, base=ctx.base_queryset)
            .where(filters)
        )

    ctx.queryset = stmt = statement(order_by=order)
    if "component" in ctx.request.path_params:
        return await partial(ctx)
    if "action" in ctx.request.path_params:
        return await bulk(ctx)
    if "row_action" in ctx.request.path_params:
        return await row_action_endpoint(ctx)

    # Built-in Excel & CSV export (§17, §30)
    if export_fmt := p.get("_export"):
        export_stmt = stmt.options(*loaders(m, [*db_path_names, *v.load]))
        for ann_key, ann_expr in annotations_exprs.items():
            export_stmt = export_stmt.add_columns(ann_expr.label(ann_key))
        raw_export = list(await ctx.db.execute(export_stmt))
        export_headers = [
            ctx.locale.gettext(
                annotations_meta[k].label
                if k in annotations_meta
                else (displays_meta[k].label if k in displays_meta else field_label(m, k, v.labels))
            )
            for k in names
        ]
        ann_keys = list(annotations_exprs)
        export_rows: list[list[Any]] = []
        for row_tuple in raw_export:
            obj = row_tuple[0]
            ann_vals = dict(zip(ann_keys, row_tuple[1:], strict=True))
            cells_out: list[Any] = []
            for k in names:
                if k in annotations_exprs:
                    cells_out.append(ann_vals[k])
                elif k in displays_meta:
                    disp = displays_meta[k].fn(view_inst, obj)
                    cells_out.append(disp.label if isinstance(disp, ui.Component) else disp)
                else:
                    cells_out.append(value(obj, k))
            export_rows.append(cells_out)
        filename_base = m.__resource__
        if export_fmt == "csv":
            csv_text = export_csv(export_headers, export_rows, localizer=ctx.locale)
            return Response(
                csv_text.encode("utf-8-sig"),
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{filename_base}.csv"'},
            )
        xlsx_bytes = await export_xlsx(
            export_headers,
            export_rows,
            title=v.label or m.__label__ or m.__name__,
            localizer=ctx.locale,
        )
        return Response(
            xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename_base}.xlsx"'},
        )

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

    async def record_url(pk: Any, obj: Any | None = None) -> str | None:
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
        return link(ctx, m, "detail", pk)

    def _order_col(key: str) -> Any:
        bare = key.removeprefix("-")
        if bare in annotations_exprs:
            return annotations_exprs[bare]
        return path(m, bare)[1]

    if "_neighbors" in p:
        try:
            current_pk = int(p["_neighbors"])
        except ValueError as exc:
            raise HTTPException(422, gettext_noop("Invalid item")) from exc
        ordering_columns = [
            order_clause(_order_col(key), desc=key.startswith("-")) for key in order
        ]
        neighbors = (
            stmt.order_by(None)
            .with_only_columns(
                m.id,
                func.lag(m.id).over(order_by=ordering_columns),
                func.lead(m.id).over(order_by=ordering_columns),
            )
            .subquery()
        )
        row = (await ctx.db.execute(select(neighbors).where(neighbors.c.id == current_pk))).first()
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

    # Column summaries over ALL filtered records (UC17.4)
    summary_aggs = _normalize_summary(v.summary)
    total = (
        (await ctx.db.execute(statement(aggregates={"total_rows": Count(), **summary_aggs})))
        .mappings()
        .one()
    )
    ctx.total = total["total_rows"]

    # SQL group aggregates over the ENTIRE filtered group (UC17.5)
    group_summary_specs = _normalize_group_summary(v.group_summary)
    group_aggs_by_key: dict[tuple[Any, ...], dict[str, Any]] = {}
    if grouping:
        agg_dict: dict[str, Aggregate] = {
            "_count": Count(),
            **{k: agg for k, _, agg in group_summary_specs},
        }
        g_stmt = statement(
            group_by=[k.removeprefix("-") for k in grouping],
            aggregates=agg_dict,
        )
        for grow in await ctx.db.execute(g_stmt):
            gkey = tuple(grow[: len(grouping)])
            gvals = {k: grow[len(grouping) + idx] for idx, k in enumerate(agg_dict)}
            group_aggs_by_key[gkey] = gvals

    # Collapsed group lazy-load endpoint (§17 infinite scroll with grouping)
    if "_expand_group" in p and grouping:
        try:
            raw_target: Any = json.loads(p["_expand_group"])
        except ValueError as exc:
            raise FilterError(gettext_noop("Invalid group key.")) from exc
        if not isinstance(raw_target, list):
            raise FilterError(gettext_noop("Invalid group key."))
        target_vals = cast("list[Any]", raw_target)
        if len(target_vals) > len(grouping):
            raise FilterError(gettext_noop("Invalid group key."))
        expand_stmt = stmt
        for gcol_key, gval in zip(grouping, target_vals, strict=False):
            col_expr = _order_col(gcol_key)
            if gval is None:
                expand_stmt = expand_stmt.where(col_expr.is_(None))
            else:
                expand_stmt = expand_stmt.where(col_expr == coerce(col_expr, gval, ctx))
        expand_rows = list(
            await ctx.db.scalars(expand_stmt.options(*loaders(m, [*db_path_names, *v.load])))
        )
        return JSONResponse(
            {
                "rows": [
                    {"id": r.id, "cells": [value(r, k) for k in db_path_names]} for r in expand_rows
                ]
            }
        )

    # Windowed group keys + counts before LIMIT/keyset
    partitions: list[Any] = []
    for key in grouping:
        column = _order_col(key)
        partitions.append(column)
        stmt = stmt.add_columns(column, func.count().over(partition_by=partitions))

    # Add SQL annotation columns & row action condition flags
    ann_keys = list(annotations_exprs)
    for ann_key in ann_keys:
        stmt = stmt.add_columns(annotations_exprs[ann_key])

    actions_links = [
        a
        for a in v.row_actions
        if ctx.has_perm(getattr(a, "perm", None)) and ctx.has_perm(ctx.reg.routes[a.target].perm)
    ]
    for a in actions_links:
        stmt = stmt.add_columns(a.when.sql(m, ctx) if a.when else m.id)

    decorated_row_actions = [
        ra for ra in ctx.reg.row_actions_map.get(v, {}).values() if ctx.has_perm(ra.perm)
    ]

    # Keyset cursor OR offset pagination (§17)
    size = int(getattr(v, "paginate_by", 50))
    cursor_param = p.get("cursor", "")
    order_cols_exprs = [_order_col(key) for key in order]
    order_dirs = [key.startswith("-") for key in order]

    if cursor_param:
        raw_cursor = decode_cursor(cursor_param, len(order))
        typed_cursor = [
            coerce(col_expr, val, ctx) if val is not None and hasattr(col_expr, "type") else val
            for col_expr, val in zip(order_cols_exprs, raw_cursor, strict=True)
        ]
        page_stmt = stmt.where(keyset_condition(order_cols_exprs, order_dirs, typed_cursor))
        page = 1
        offset_base = 0
    else:
        try:
            page = max(1, int(p.get("page", 1)))
        except ValueError as exc:
            raise FilterError(gettext_noop("'page' must be an integer.")) from exc
        page_stmt = stmt.offset((page - 1) * size)
        offset_base = (page - 1) * size

    # Add raw order column values at the end for emitting next_cursor
    for col_expr in order_cols_exprs:
        page_stmt = page_stmt.add_columns(col_expr)

    # Track previous group key across infinite-scroll pages so group header renders ONCE (§17)
    previous: list[Any] = []
    if p.get("last_group"):
        try:
            parsed_last: Any = json.loads(p["last_group"])
            if isinstance(parsed_last, list):
                previous = list(cast("list[Any]", parsed_last))
        except ValueError:
            previous = []

    eager_loaders = list(loaders(m, [*db_path_names, *v.load]))
    pag_cls = getattr(v, "paginator_class", None)
    if pag_cls is not None:
        paginator = pag_cls(size)
        executed, has_more = await call(
            paginator.paginate,
            ctx,
            page_stmt.options(*eager_loaders),
            page=page,
            cursor=cursor_param or None,
        )
    else:
        executed = list(await ctx.db.execute(page_stmt.options(*eager_loaders).limit(size + 1)))
        has_more = len(executed) > size
        executed = executed[:size]

    async def row_action_allowed(action_link: ui.Link, obj: Any) -> bool:
        target_obj = ctx.view_instance(ctx.reg.routes[action_link.target].view)
        if isinstance(target_obj, UpdateView):
            return bool(await call(target_obj.can_update, ctx, obj))
        if isinstance(target_obj, DeleteView):
            return bool(await call(target_obj.can_delete, ctx, obj))
        if isinstance(target_obj, DetailView):
            return bool(await call(target_obj.can_read, ctx, obj))
        return True

    rows: list[Any] = []
    next_cursor: str | None = None
    last_group_keys: list[Any] = []
    n_group_cols = len(grouping) * 2
    n_ann = len(ann_keys)
    n_flags = len(actions_links)

    for row_tuple in executed:
        obj = row_tuple[0]
        rest = list(row_tuple[1:])
        g_slice = rest[:n_group_cols]
        del rest[:n_group_cols]
        keys = g_slice[0::2]
        counts = g_slice[1::2]
        ann_vals = dict(zip(ann_keys, rest[:n_ann], strict=True))
        del rest[:n_ann]
        flag_vals = rest[:n_flags]
        del rest[:n_flags]
        cursor_vals = rest[: len(order)]

        links = [
            (a.label, ctx.url(a.target, id=obj.id))
            for a, flag in zip(actions_links, flag_vals, strict=True)
            if flag and await row_action_allowed(a, obj)
        ]
        headers: list[tuple[Any, Any, dict[str, Any]]] = []
        for i in range(len(keys)):
            if previous[: i + 1] != keys[: i + 1]:
                gkey_tuple = tuple(keys[: i + 1])
                gstats = group_aggs_by_key.get(gkey_tuple, {}) if i == len(keys) - 1 else {}
                headers.append((keys[i], counts[i], gstats))
        previous = keys
        last_group_keys = keys

        rendered_cells: list[Any] = []
        for k in names:
            if k in annotations_exprs:
                rendered_cells.append(ann_vals[k])
            elif k in displays_meta:
                rendered_cells.append(displays_meta[k].fn(view_inst, obj))
            else:
                rendered_cells.append(value(obj, k))

        pk_id = encode_pk(obj)
        rows.append(
            (
                pk_id,
                headers,
                links,
                await record_url(pk_id, obj),
                rendered_cells,
            )
        )
        if has_more:
            next_cursor = encode_cursor(cursor_vals)

    # Batch load FK display labels for non-virtual columns (no N+1!)
    col_objs = [
        None if (k in annotations_exprs or k in displays_meta) else path(m, k)[1] for k in names
    ]
    await foreign_labels(
        ctx,
        [
            (column, cells, i, cells[i])
            for i, column in enumerate(col_objs)
            if column is not None and column.foreign_keys
            for *_, cells in rows
        ],
    )

    def change(**kw: Any) -> str:
        params = {key: val for key, val in {**p, **kw}.items() if val is not None}
        if "where" in params:
            params["where"] = conditions[0]
        return ctx.url(ctx.spec.name, **params)

    def sort_url(col_name: str) -> str:
        parts = p["sort"].split(",") if p.get("sort") else []
        index = next(
            (i for i, part_s in enumerate(parts) if part_s.removeprefix("-") == col_name), None
        )
        if index is None:
            parts.insert(0, col_name)
        elif parts[index] == col_name:
            parts[index] = "-" + col_name
        else:
            parts.pop(index)
        return change(sort=",".join(parts) or None, page=1, cursor=None, last_group=None)

    choice_labels: dict[str, dict[str, str]] = {}
    choice_colors: dict[str, dict[str, str]] = {}
    filter_choices: dict[str, dict[str, str]] = {}
    for k in group_fields:
        if k in annotations_exprs:
            continue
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
    import_spec = related_route(ctx, m, "import")
    import_url = (
        ctx.url(import_spec.name) if import_spec and ctx.has_perm(import_spec.perm) else None
    )

    grid_actions = [act for act in ctx.reg.actions.get(v, {}).values() if ctx.has_perm(act.perm)]

    # Load saved per-user grid preferences (UC17.15)
    saved_prefs: dict[str, Any] = {}
    if getattr(ctx.user, "id", None):
        pref_rec = await ctx.db.scalar(
            select(GridPreference).where(
                GridPreference.user_id == ctx.user.id,
                GridPreference.grid_name == ctx.spec.name,
            )
        )
        if pref_rec is not None:
            saved_prefs = pref_rec.prefs

    def _label_for(k: str) -> str:
        if k in annotations_meta:
            return ctx.locale.gettext(annotations_meta[k].label)
        if k in displays_meta:
            return ctx.locale.gettext(displays_meta[k].label)
        return ctx.locale.gettext(field_label(m, k, v.labels))

    def _kind_for(k: str) -> str:
        if k in annotations_exprs:
            return "Decimal"
        if k in displays_meta:
            return "display"
        return path(m, k)[1].type.python_type.__name__

    next_cursor_url = (
        change(
            cursor=next_cursor,
            last_group=json.dumps(last_group_keys, default=str) if last_group_keys else None,
            page=None,
        )
        if next_cursor
        else None
    )

    return await render(
        ctx,
        "grid.html",
        actions=grid_actions,
        decorated_row_actions=decorated_row_actions,
        groups=[k.removeprefix("-") for k in grouping],
        kinds={k: _kind_for(k) for k in names},
        choice_labels=choice_labels,
        choice_colors=choice_colors,
        config={
            "grid_name": ctx.spec.name,
            "fields": names,
            "labels": {k: _label_for(k) for k in dict.fromkeys([*names, *group_fields])},
            "messages": {message: ctx.locale.gettext(message) for message in CLIENT_MESSAGES},
            "filters": {
                k: (
                    "Decimal" if k in annotations_exprs else path(m, k)[1].type.python_type.__name__
                )
                for k in allowed
            },
            "choices": filter_choices,
            "group": grouping,
            "sort": sorts,
            "where": conditions,
            "row_height": saved_prefs.get("row_height", getattr(v, "row_height", "md")),
            "pinned": saved_prefs.get("pinned", list(getattr(v, "pinned_columns", []))),
            "prefs": saved_prefs,
        },
        rows=rows,
        names=names,
        display_cols=set(displays_meta),
        sort_url=sort_url,
        create=create_url,
        import_url=import_url,
        export_xlsx_url=change(_export="xlsx", page=None, cursor=None),
        export_csv_url=change(_export="csv", page=None, cursor=None),
        total=total,
        summary_keys=list(summary_aggs),
        page=page,
        offset_base=offset_base,
        size=size,
        has_more=has_more,
        next_cursor_url=next_cursor_url,
        change=change,
        modal=getattr(v, "modal", False),
    )


async def import_screen(ctx: Context) -> Response:
    """Excel `.xlsx` import page with template download, preview, and single-tx commit (§17)."""
    v = cast("type[ImportView]", ctx.spec.view)
    m = v.model
    # Require create or update perm in addition to import perm (§17)
    app_prefix = ctx.spec.name.rsplit(".", 1)[0]
    if not (ctx.has_perm(f"{app_prefix}.create") or ctx.has_perm(f"{app_prefix}.update")):
        raise HTTPException(403)

    mapper = sa_inspect(m)
    declared = field_names(v)
    if declared is not None:
        import_fields = [k for k in declared if k in mapper.columns and not is_attachment(m, k)]
    else:
        import_fields = [
            c.key
            for c in mapper.columns
            if c.key != "id" and not c.info.get("hidden") and not c.info.get("readonly")
        ]

    if ctx.request.method == "GET" and ctx.params.get("template") == "1":
        tpl_bytes = await generate_import_template(
            import_fields, title=v.label or m.__label__ or m.__name__
        )
        return Response(
            tpl_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f'attachment; filename="{m.__resource__}_template.xlsx"'
            },
        )

    form_cls: type[ModelForm] = (
        v.form_class
        if v.form_class is not None and issubclass(v.form_class, ModelForm)
        else cast(
            "type[ModelForm]",
            type(f"{m.__name__}ImportForm", (ModelForm,), {"model": m, "fields": import_fields}),
        )
    )

    preview_rows: list[dict[str, Any]] = []
    valid_payloads: list[dict[str, Any]] = []
    error_count = 0
    imported_count = 0
    confirmed = False

    if ctx.request.method == "POST":
        if ctx.params.get("confirm") == "1" or ctx.text("_confirm") == "1":
            staged_raw = (
                ctx.session.pop("_import_staging", None) if ctx.session is not None else None
            )
            if not staged_raw or not isinstance(staged_raw, list):
                raise HTTPException(422, gettext_noop("No staged import data found."))
            staged_list = cast("list[dict[str, Any]]", staged_raw)
            if len(staged_list) > v.async_threshold:
                task_rec = await _run_import_task.enqueue(
                    view_name=ctx.spec.name,
                    rows=staged_list,
                    import_fields=import_fields,
                    user_id=getattr(ctx.user, "id", None),
                )
                ctx.toast(ctx.locale.gettext("Import queued in background."), color="info")
                return HTMLResponse("", 202, headers={"X-Obox-Task-Id": task_rec.task_id})
            service = get_service(m, ctx=ctx)
            raw_key = v.key
            key_fields: list[str] = (
                [raw_key] if isinstance(raw_key, str) else list(raw_key) if raw_key else []
            )
            for row_data in staged_list:
                existing = None
                if key_fields and all(
                    kf in row_data and row_data[kf] is not None for kf in key_fields
                ):
                    lookup_stmt = service.get_queryset(ctx)
                    for kf in key_fields:
                        lookup_stmt = lookup_stmt.where(getattr(m, kf) == row_data[kf])
                    existing = await ctx.db.scalar(lookup_stmt)
                form = form_cls(row_data, instance=existing, ctx=ctx)
                if not await form.is_valid():
                    raise HTTPException(422, str(form.errors or form.non_field_errors))
                if existing is not None:
                    await service.update(existing, form.writable_data(), ctx=ctx)
                else:
                    await service.create(form.writable_data(), ctx=ctx)
                imported_count += 1
            confirmed = True
            ctx.add_message(
                "success",
                ctx.locale.gettext("Imported {count} records.", count=imported_count),
            )
            grid_url = link(ctx, m, "grid")
            if grid_url and not ctx.hx:
                return ctx.redirect(grid_url)
        else:
            upload = ctx.form.get("file")
            if upload is None or isinstance(upload, str):
                raise HTTPException(422, gettext_noop("Please select an .xlsx file to upload."))
            raw_bytes = await upload.read(v.max_file_size + 1)
            if len(raw_bytes) > v.max_file_size:
                raise HTTPException(422, gettext_noop("File exceeds maximum allowed size."))
            if not raw_bytes.startswith(b"PK\x03\x04"):
                raise HTTPException(422, gettext_noop("Invalid .xlsx file."))
            try:
                _, raw_rows = await parse_xlsx_rows(raw_bytes)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc

            for item in raw_rows:
                row_num = item.get("_row", 0)
                data_only = {k: item.get(k) for k in import_fields if k in item}
                form = form_cls(data_only, ctx=ctx)
                ok = await form.is_valid()
                if ok:
                    valid_payloads.append(data_only)
                else:
                    error_count += 1
                preview_rows.append(
                    {
                        "row": row_num,
                        "data": data_only,
                        "ok": ok,
                        "errors": form.errors,
                        "non_field_errors": form.non_field_errors,
                    }
                )
            if error_count == 0 and valid_payloads and ctx.session is not None:
                ctx.session["_import_staging"] = valid_payloads

    return await render(
        ctx,
        "import.html",
        import_fields=import_fields,
        preview_rows=preview_rows,
        error_count=error_count,
        valid_count=len(valid_payloads),
        imported_count=imported_count,
        confirmed=confirmed,
        template_url=ctx.url(ctx.spec.name, template="1"),
        confirm_url=ctx.url(ctx.spec.name, confirm="1"),
        grid_url=link(ctx, m, "grid"),
    )


async def calendar_move(ctx: Context) -> Response:
    """Handle drag-to-move and resize events on CalendarView with perm & validation (§21)."""
    v = cast("type[CalendarView]", ctx.spec.view)
    m = v.model
    update_spec = related_route(ctx, m, "update")
    perm = update_spec.perm if update_spec else f"{ctx.spec.name.rsplit('.', 1)[0]}.update"
    if not ctx.has_perm(perm):
        raise HTTPException(403)
    raw_id = ctx.text("id")
    raw_date = ctx.text("date")
    raw_end = ctx.text("end_date")
    try:
        pk = int(raw_id)
        new_date = ctx.locale.parse_date(raw_date)
    except ValueError as exc:
        raise HTTPException(422, gettext_noop("Invalid date or record ID.")) from exc

    service = get_service(m, ctx=ctx)
    obj = await service.get(pk, ctx=ctx)
    if obj is None:
        raise HTTPException(404)
    if (
        update_spec
        and issubclass(update_spec.view, UpdateView)
        and not await call(ctx.view_instance(update_spec.view).can_update, ctx, obj)
    ):
        raise HTTPException(403)

    payload: dict[str, Any] = {v.date_field: new_date}
    if v.end_field and raw_end:
        try:
            end_dt = ctx.locale.parse_date(raw_end)
        except ValueError as exc:
            raise HTTPException(422, gettext_noop("Invalid end date.")) from exc
        if end_dt < new_date:
            raise HTTPException(422, gettext_noop("End date cannot precede start date."))
        payload[v.end_field] = end_dt
    await service.update(obj, payload, ctx=ctx)
    ctx.emit("obox:saved", id=obj.id)
    return HTMLResponse("", 204)


async def month(ctx: Context) -> Response:
    """CalendarView: month, week, and 3-day views, multi-day events, and side panel (§21)."""
    from .components import partial

    v = cast("type[CalendarView]", ctx.spec.view)
    m = v.model
    cal_mode = ctx.params.get("view", getattr(v, "default_view", "month"))
    if cal_mode not in ("month", "week", "3day"):
        raise FilterError(gettext_noop("Calendar view must be 'month', 'week', or '3day'."))

    try:
        if "date" in ctx.params:
            anchor = date.fromisoformat(ctx.params["date"])
        elif "month" in ctx.params:
            anchor = date.fromisoformat(ctx.params["month"] + "-01")
        else:
            anchor = ctx.today()
    except ValueError as exc:
        if "month" in ctx.params:
            raise FilterError(gettext_noop("'month' must be in YYYY-MM format.")) from exc
        raise FilterError(gettext_noop("'date' must be in YYYY-MM-DD format.")) from exc

    if cal_mode == "month":
        first = anchor.replace(day=1)
        weeks = calendar.Calendar().monthdatescalendar(first.year, first.month)
        range_start, range_end = weeks[0][0], weeks[-1][-1]
        prev_params = {"view": cal_mode, "month": (first - timedelta(days=1)).strftime("%Y-%m")}
        next_params = {"view": cal_mode, "month": (first + timedelta(days=32)).strftime("%Y-%m")}
    elif cal_mode == "week":
        first = anchor - timedelta(days=anchor.weekday())
        days_list = [first + timedelta(days=i) for i in range(7)]
        weeks = [days_list]
        range_start, range_end = days_list[0], days_list[-1]
        prev_params = {"view": cal_mode, "date": (first - timedelta(days=7)).isoformat()}
        next_params = {"view": cal_mode, "date": (first + timedelta(days=7)).isoformat()}
    else:
        first = anchor
        days_list = [first + timedelta(days=i) for i in range(3)]
        weeks = [days_list]
        range_start, range_end = days_list[0], days_list[-1]
        prev_params = {"view": cal_mode, "date": (first - timedelta(days=3)).isoformat()}
        next_params = {"view": cal_mode, "date": (first + timedelta(days=3)).isoformat()}

    # Optional client filter DSL on calendar (§16.3, §21)
    allowed = set(v.filterable)
    if ctx.params.get("where"):
        try:
            cal_filter = json.loads(ctx.params["where"])
        except ValueError as exc:
            raise FilterError(gettext_noop("Invalid JSON in 'where'.")) from exc
        ctx.queryset = ctx.queryset.where(where(m, cal_filter, ctx, allowed))

    day_col = getattr(m, v.date_field)
    end_col = getattr(m, v.end_field) if v.end_field else None
    base_unfiltered = ctx.queryset
    if end_col is not None:
        range_cond = (day_col <= range_end) & (
            (end_col >= range_start) | (end_col.is_(None) & (day_col >= range_start))
        )
    else:
        range_cond = day_col.between(range_start, range_end)
    ctx.queryset = ctx.queryset.where(range_cond).order_by(day_col, m.id)

    if "component" in ctx.request.path_params:
        return await partial(ctx)

    cal_fields = field_names(v) or ()
    stmt = ctx.queryset.options(*loaders(m, cal_fields))
    cal_view = ctx.view_instance(v)
    format_event = cal_view.event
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
    can_move = update_spec is not None and update_view is not None

    events: dict[date, list[tuple[str | CalendarEvent, str | None, int]]] = {}
    timeline_events: list[dict[str, Any]] = []
    for obj in await ctx.db.scalars(stmt):
        ev = format_event(obj)
        if ev is None and v.color_field:
            title_txt = " · ".join(
                str(ctx.locale.format(value(obj, f))) for f in cal_fields
            ) or str(obj)
            ev = CalendarEvent(title=title_txt, color=str(value(obj, v.color_field) or "blue"))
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
            else link(ctx, m, "detail", obj.id)
        )
        start_d: date = getattr(obj, v.date_field)
        end_d: date = (
            getattr(obj, v.end_field) if (v.end_field and getattr(obj, v.end_field)) else start_d
        )
        display_ev: str | CalendarEvent = (
            ev or " · ".join(str(ctx.locale.format(value(obj, f))) for f in cal_fields) or str(obj)
        )
        timeline_events.append(
            {"id": obj.id, "start": start_d, "end": end_d, "event": display_ev, "url": event_url}
        )
        cur_d = max(start_d, range_start)
        stop_d = min(end_d, range_end)
        while cur_d <= stop_d:
            events.setdefault(cur_d, []).append((display_ev, event_url, obj.id))
            cur_d += timedelta(days=1)

    undated: list[dict[str, Any]] = []
    if getattr(v, "show_undated", True) and sa_inspect(m).columns[v.date_field].nullable:
        undated_stmt = (
            base_unfiltered.where(day_col.is_(None))
            .options(*loaders(m, cal_fields))
            .order_by(m.id)
            .limit(50)
        )
        undated.extend(
            {
                "id": obj.id,
                "title": " · ".join(str(ctx.locale.format(value(obj, f))) for f in cal_fields)
                or str(obj),
                "url": link(ctx, m, "detail", obj.id),
            }
            for obj in await ctx.db.scalars(undated_stmt)
        )

    def add(d: Any) -> list[tuple[str, str]]:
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

    move_url = ctx.request.url.path.rstrip("/") + "/_move" if can_move else None
    today_url = ctx.url(ctx.spec.name, view=cal_mode, date=ctx.today().isoformat())

    return await render(
        ctx,
        "calendar.html",
        cal_mode=cal_mode,
        weeks=weeks,
        events=events,
        timeline_events=timeline_events,
        undated=undated,
        add=add,
        prev=ctx.url(ctx.spec.name, **prev_params),
        next=ctx.url(ctx.spec.name, **next_params),
        today_url=today_url,
        view_urls={
            mode: ctx.url(ctx.spec.name, view=mode, date=anchor.isoformat())
            for mode in ("month", "week", "3day")
        },
        move_url=move_url,
        first=first,
    )


async def analytics_screen(ctx: Context) -> Response:
    """AnalyticsPage with shared filters, lazy widgets, and pivot export (§23)."""
    from .components import data, partial

    if "component" in ctx.request.path_params:
        return await partial(ctx)
    if pivot_name := ctx.params.get("_export_pivot"):
        nodes = ctx.reg.nodes.get(ctx.spec.view, {})
        comp = nodes.get(pivot_name)
        if not isinstance(comp, ui.PivotTable):
            raise HTTPException(404)
        payload = await data(ctx, comp, False)
        piv = payload.get("pivot", {})
        headers = [piv.get("row_dim") or "Row", *[str(c) for c in piv.get("col_keys", [])]]
        rows_out = [
            [r["key"], *[cell["value"] for cell in r["cells"]]] for r in piv.get("rows", [])
        ]
        fmt = ctx.params.get("format", "xlsx")
        if fmt == "csv":
            csv_text = export_csv(headers, rows_out, localizer=ctx.locale)
            return Response(
                csv_text.encode("utf-8-sig"),
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{pivot_name}.csv"'},
            )
        xlsx_bytes = await export_xlsx(headers, rows_out, title=pivot_name, localizer=ctx.locale)
        return Response(
            xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{pivot_name}.xlsx"'},
        )
    return await render(ctx, "page.html")


async def prepare_queryset(ctx: Context) -> None:
    view = ctx.spec.view
    view_inst = ctx.view_instance(view)
    await call(view_inst.setup, ctx)
    if hasattr(view, "model"):
        base = view.queryset if view.queryset is not None else ctx.q(view.model)
        extra_anns = {
            k: ann.fn(view_inst) for k, ann in ctx.reg.annotations_map.get(view, {}).items()
        }
        ctx.queryset = Query(view.model, where=view.filtering, annotations=extra_anns).compile(
            ctx, base=base
        )
    if hook := getattr(view_inst, "get_queryset", None):
        sig = inspect.signature(hook)
        if len(sig.parameters) >= 2:
            ctx.queryset = await call(hook, ctx, ctx.queryset)
        else:
            ctx.queryset = await call(hook, ctx)
    if hasattr(view, "model") and ctx.queryset is not None:
        ctx.queryset = ctx.apply_scope(ctx.queryset, view.model)
    ctx.base_queryset = ctx.queryset


async def screen(ctx: Context) -> Response:
    from .components import partial
    from .records import record

    view_inst = ctx.view_instance(ctx.spec.view)
    custom_dispatch = getattr(view_inst, "dispatch", None)
    if custom_dispatch is not None:
        return await call(custom_dispatch, ctx)

    await prepare_queryset(ctx)
    match ctx.spec.action:
        case "grid":
            return await grid(ctx)
        case "calendar":
            return await month(ctx)
        case "import":
            return await import_screen(ctx)
        case "analytics":
            return await analytics_screen(ctx)
        case "view":
            if "component" in ctx.request.path_params:
                return await partial(ctx)
            return await render(ctx, "page.html")
        case _:
            return await record(ctx)
