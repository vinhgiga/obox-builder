from __future__ import annotations

import calendar
import enum
import inspect
import json
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from functools import partial as fn_partial
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, JSONResponse, Response

from obox.core.pipeline import LOGIN, Endpoint, StaticRoutable
from obox.core.plugins import RouteSpec
from obox.data.codecs import pk_columns, pk_condition
from obox.data.filters import (
    Aggregate,
    Avg,
    Count,
    Max,
    Min,
    Query,
    Sum,
    coerce,
    field,
    field_label,
    loaders,
    path,
    where,
)
from obox.data.listing import ListPlan, ListState, Selection, decode_page_rows
from obox.data.model import Choices, is_attachment
from obox.data.service import get_service
from obox.forms.form import Field as FormField
from obox.forms.form import Form as DeclarativeForm
from obox.forms.form import ModelForm
from obox.infra.excel import export_csv, export_xlsx, generate_import_template, parse_xlsx_rows
from obox.infra.i18n import gettext_noop
from obox.infra.runtime import FilterError, ValidationError, call, current
from obox.ui import widgets as ui
from obox.ui.render import data, part, partial, read, render_layout
from obox.ui.widgets import tree_values, uses_layout
from obox.views.base import (
    CalendarEvent,
    CalendarView,
    CreateView,
    DeleteView,
    DetailView,
    GridPreference,
    ImportView,
    UpdateView,
    field_names,
    foreign_labels,
    link,
    related_route,
    render,
    value,
)
from obox.views.record import record

if TYPE_CHECKING:
    from obox.core.context import Context
    from obox.data.model import Model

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

_AGG_MAP: dict[str, Any] = {"count": Count, "sum": Sum, "avg": Avg, "min": Min, "max": Max}


def _to_agg(col_name: str, spec: Any) -> tuple[str, Aggregate] | None:
    if isinstance(spec, Aggregate):
        return spec.name, spec
    if isinstance(spec, str) and (op := spec.lower()) in _AGG_MAP:
        fn = _AGG_MAP[op]
        return op, (fn() if op == "count" else fn(col_name))
    return None


def _normalize_summary(cfg: Mapping[str, Any]) -> dict[str, Aggregate]:
    return {col: res[1] for col, spec in cfg.items() if (res := _to_agg(col, spec)) is not None}


def _normalize_group_summary(cfg: Mapping[str, Any]) -> list[tuple[str, str, Aggregate]]:
    return [
        (f"{col}_{res[0]}", res[0], res[1])
        for col, raw in cfg.items()
        for op in ([raw] if isinstance(raw, (str, Aggregate)) else cast("Sequence[Any]", raw))
        if (res := _to_agg(col, op)) is not None
    ]


def _bind_handler(ctx: Context, view: type[Any], fn: Any) -> Any:
    is_method = any(vars(cls).get(fn.__name__) is fn for cls in view.__mro__)
    return getattr(ctx.view_instance(view), fn.__name__) if is_method else fn


def _raise_form_error(inst: Any) -> None:
    first_f = next(iter(inst.errors), None)
    msg = (
        inst.errors[first_f][0]
        if first_f
        else (inst.non_field_errors[0] if inst.non_field_errors else "Invalid form")
    )
    raise ValidationError(msg, field=first_f)


async def _validate_declarative_form(
    ctx: Context, form_cls: type[Any], *, selection: Any = None
) -> Any:
    inst = form_cls(ctx.form, ctx=ctx)
    if selection is not None:
        inst.selection = selection
    if not await inst.is_valid():
        _raise_form_error(inst)
    return inst


async def _export_response(
    ctx: Context, fmt: str, headers: list[str], rows: list[list[Any]], filename: str, title: str
) -> Response:
    if fmt == "csv":
        return Response(
            export_csv(headers, rows, localizer=ctx.locale).encode("utf-8-sig"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'},
        )
    return Response(
        await export_xlsx(headers, rows, title=title, localizer=ctx.locale),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}.xlsx"'},
    )


def _record_link_helper(
    ctx: Context, m: type[Model]
) -> tuple[RouteSpec | None, type[UpdateView] | None, type[DeleteView] | None, bool]:
    def _allowed_view[T: Any](
        action: str, base: type[T]
    ) -> tuple[RouteSpec | None, type[T] | None]:
        spec = related_route(ctx, m, action)
        if spec is not None and issubclass(spec.view, base) and ctx.has_perm(spec.perm):
            return spec, spec.view
        return spec, None

    update_spec, update_view = _allowed_view("update", UpdateView)
    _, delete_view = _allowed_view("delete", DeleteView)
    has_custom = (
        update_view is not None and update_view.can_update is not UpdateView.can_update
    ) or (delete_view is not None and delete_view.can_delete is not DeleteView.can_delete)
    return update_spec, update_view, delete_view, has_custom


async def _resolve_record_url(
    ctx: Context,
    m: type[Model],
    pk: Any,
    obj: Any | None,
    update_spec: RouteSpec | None,
    update_view: type[UpdateView] | None,
    delete_view: type[DeleteView] | None,
) -> str | None:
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


async def _resolve_task_spec(view_name: str, user_id: int | None) -> tuple[Context, RouteSpec]:
    ctx = current.get(None)
    if ctx is None:
        raise RuntimeError("Background task requires active Obox Context")
    if user_id is not None and getattr(ctx.user, "id", None) != user_id:
        user = await ctx.db.get(ctx.reg.user_model, user_id)
        if user is None or not user.is_active:
            raise HTTPException(403)
        ctx.user = user
    spec = ctx.reg.routes.get(view_name)
    if spec is None or not ctx.has_perm(spec.perm):
        raise HTTPException(403)
    return ctx, spec


async def _upsert_import_rows(
    ctx: Context, v: type[ImportView], rows: list[dict[str, Any]], import_fields: list[str]
) -> int:
    m = v.model
    form_cls: type[ModelForm] = (
        v.form_class
        if v.form_class and issubclass(v.form_class, ModelForm)
        else ModelForm.for_model(m, fields=import_fields)
    )
    service = get_service(m, ctx=ctx)
    key_fields = [v.key] if isinstance(v.key, str) else list(v.key) if v.key else []
    for row_data in rows:
        existing = None
        if key_fields and all(row_data.get(kf) is not None for kf in key_fields):
            lookup = service.get_queryset(ctx)
            for kf in key_fields:
                lookup = lookup.where(getattr(m, kf) == row_data[kf])
            existing = await ctx.db.scalar(lookup)
        form = form_cls(row_data, instance=existing, ctx=ctx)
        if not await form.is_valid():
            raise HTTPException(422, str(form.errors or form.non_field_errors))
        if existing is not None:
            await service.update(existing, form.writable_data(), ctx=ctx)
        else:
            await service.create(form.writable_data(), ctx=ctx)
    return len(rows)


async def run_bulk_action_task(
    *,
    view_name: str,
    action_name: str,
    ids: list[Any],
    user_id: int | None = None,
    form_values: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ctx, spec = await _resolve_task_spec(view_name, user_id)
    action = ctx.reg.actions.get(spec.view, {}).get(action_name)
    if action is None or not ctx.has_perm(action.perm):
        raise HTTPException(403)
    model = spec.view.model
    stmt = ctx.q(model).where(pk_columns(model)[0].in_(ids))
    bound = _bind_handler(ctx, spec.view, action.handler)
    sel = Selection(ctx, model, stmt)
    if action.form is not None:
        fd = SimpleNamespace(cleaned_data=form_values or {}, **(form_values or {}))
        await call(bound, sel, fd)
    else:
        await call(bound, sel)
    return {"processed": len(ids)}


async def run_import_rows_task(
    *,
    view_name: str,
    rows: list[dict[str, Any]],
    import_fields: list[str],
    user_id: int | None = None,
) -> dict[str, Any]:
    ctx, spec = await _resolve_task_spec(view_name, user_id)
    return {
        "imported": await _upsert_import_rows(
            ctx, cast("type[ImportView]", spec.view), rows, import_fields
        )
    }


async def _validate_node_form(
    ctx: Context, form_nodes: dict[str, ui.Component], bases: dict[str, tuple[type[Model], Any]]
) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for name, node in form_nodes.items():
        if node.parent is not None or not isinstance(node, ui.TextInput):
            continue
        field_name, lbl = node.field_name or name, node.label or name
        try:
            val = read(ctx, node)
        except ValueError as exc:
            raise ValidationError(
                ctx.locale.gettext(
                    gettext_noop("{field} is invalid"), field=ctx.locale.gettext(lbl)
                ),
                field=field_name,
            ) from exc
        empty = val in (None, "", []) or val is False or (isinstance(val, str) and not val.strip())
        if node.required and empty:
            raise ValidationError(
                ctx.locale.gettext(
                    gettext_noop("{field} is required"), field=ctx.locale.gettext(lbl)
                ),
                field=field_name,
            )
        if isinstance(val, str):
            if node.maxlength is not None and len(val) > node.maxlength:
                raise ValidationError(lbl, field=field_name)
            val = val.strip()
        if isinstance(node, ui.Select) and not empty:
            base_model, base_stmt = bases.get(name, (None, None))
            payload = await data(ctx, node, False, base=base_stmt, fallback_model=base_model)
            target_model = node.data or base_model
            allowed_vals = (
                tree_values(payload.get("nodes", []))
                if isinstance(node, ui.TreeSelect)
                else {str(k) for k, _ in payload.get("options", [])}
            )
            is_multi = isinstance(node, ui.MultiSelect)
            items = cast("list[Any]", val) if (is_multi and isinstance(val, list)) else [val]
            if any(str(item) not in allowed_vals for item in items):
                raise ValidationError(
                    ctx.locale.gettext(
                        gettext_noop("Invalid value for {field}"), field=ctx.locale.gettext(lbl)
                    ),
                    field=field_name,
                )
            if target_model is not None:
                coerced = [
                    coerce(field(target_model, node.value), str(item), ctx) for item in items
                ]
                val = coerced if is_multi else coerced[0]
        values[name] = val
    return values


def _parse_bulk_selection_ids(
    ctx: Context, action: Any, *, apply: bool
) -> tuple[set[int], str, bool]:
    raw: Any
    if apply and action.selection_field is not None:
        raw, raw_ids, across = ctx.form.getlist(action.selection_field), "", False
    else:
        across, raw_ids = ctx.text("_all") == "1", ctx.text("_ids")
        try:
            raw = json.loads(raw_ids) if raw_ids else []
        except (ValueError, RecursionError) as exc:
            raise HTTPException(422, gettext_noop("Invalid item")) from exc
    if type(raw) is not list:
        raise HTTPException(422, gettext_noop("Invalid item"))
    try:
        return {int(str(x)) for x in cast("list[Any]", raw)}, raw_ids, across
    except ValueError as exc:
        raise HTTPException(422, gettext_noop("Invalid item")) from exc


async def _render_bulk_modal(
    ctx: Context,
    view: type[Any],
    action: Any,
    rows: list[Any],
    raw_ids: str,
    across: bool,
    form_nodes: dict[str, ui.Component],
    bases: dict[str, tuple[type[Model], Any]],
) -> Response:
    model, form_cls = view.model, action.form
    extra: dict[str, Any] = {
        "selection_label": view.label or model.__label__ or model.__name__,
        "submit_label": action.submit_label,
    }
    initial = (
        {action.selection_field: [str(r.id) for r in rows]}
        if action.selection_field is not None
        else {}
    )
    form_parts: dict[str, str] = {}
    if form_cls is not None:
        if hook := getattr(ctx.view_instance(form_cls), "context", None):
            extra.update(await call(hook, ctx, rows, ctx.base_queryset) or {})
        if uses_layout(form_cls):
            extra["form_html"], form_parts = await render_layout(
                ctx,
                form_cls,
                form_nodes,
                extra_context=extra,
                in_form=True,
                initial=initial,
                bases=bases,
            )
        else:
            form_parts = {
                k: await part(ctx, c, form_nodes, in_form=True, initial=initial, bases=bases)
                for k, c in form_nodes.items()
                if c.parent is None
            }
    tpl = action.template_name or (form_cls.template_name if form_cls else None) or "bulk.html"
    return HTMLResponse(
        ctx.render(
            tpl,
            action=action,
            rows=rows,
            raw_ids=raw_ids,
            across=across,
            c=SimpleNamespace(**form_parts),
            parts=[h for h in form_parts.values() if h],
            **extra,
        )
    )


async def _resolve_bulk_form(
    ctx: Context,
    form_cls: type[Any],
    form_nodes: dict[str, ui.Component],
    bases: dict[str, tuple[type[Model], Any]],
    rows: list[Any],
    selection: Selection,
) -> Any:
    raw_clean = getattr(form_cls, "clean", None)
    clean_params = (
        len(inspect.signature(raw_clean).parameters)
        if (raw_clean and raw_clean is not DeclarativeForm.clean)
        else 0
    )
    has_decl = issubclass(form_cls, DeclarativeForm) and any(
        isinstance(v, FormField) for cls in form_cls.__mro__ for v in vars(cls).values()
    )
    if form_nodes or (clean_params >= 3 and not has_decl):
        values = await _validate_node_form(ctx, form_nodes, bases)
        form_data = SimpleNamespace(cleaned_data=values, **values)
        if clean_params >= 3:
            if cleaned := await call(
                ctx.view_instance(cast("Any", form_cls)).clean, ctx, rows, form_data
            ):
                values.update(cast("Mapping[str, Any]", cleaned))
                form_data = SimpleNamespace(cleaned_data=values, **values)
        elif clean_params >= 1:
            inst: Any = ctx.view_instance(cast("Any", form_cls))
            inst.selection = selection
            inst.cleaned_data = values
            if (cleaned := await call(inst.clean)) and isinstance(cleaned, dict):
                values.update(cast("dict[str, Any]", cleaned))
                form_data = SimpleNamespace(cleaned_data=values, **values)
        return form_data
    if issubclass(form_cls, DeclarativeForm):
        return await _validate_declarative_form(ctx, form_cls, selection=selection)
    return None


async def bulk(ctx: Context) -> Response:
    view = ctx.spec.view
    action = ctx.reg.actions.get(view, {}).get(ctx.request.path_params["action"])
    if action is None:
        raise HTTPException(404)
    if not ctx.has_perm(action.perm):
        raise HTTPException(403)
    model, form_cls = view.model, action.form
    needs_modal, apply = (
        (form_cls is not None or action.confirm is not None),
        ctx.text("_apply") == "1",
    )
    if apply and not needs_modal:
        raise HTTPException(422, gettext_noop("Invalid item"))
    ids, raw_ids, across = _parse_bulk_selection_ids(ctx, action, apply=apply)
    source = ctx.base_queryset if (apply and action.selection_field is not None) else ctx.queryset
    stmt = source.where(~model.id.in_(ids) if across else model.id.in_(ids))
    selected = {row.id: row for row in await ctx.db.scalars(stmt.order_by(model.id))}
    if not selected or (not across and ids != selected.keys()):
        raise HTTPException(422, gettext_noop("Invalid item"))
    rows = list(selected.values())
    form_nodes: dict[str, ui.Component] = (
        (ctx.reg.nodes[form_cls] if form_cls in ctx.reg.nodes else ui.graph(form_cls))
        if form_cls
        else {}
    )
    bases: dict[str, tuple[type[Model], Any]] = {}
    if action.selection_field is not None:
        sel_node = form_nodes[action.selection_field]
        if sel_node.data is None or sel_node.data is model:
            bases[action.selection_field] = (model, ctx.base_queryset)
    if needs_modal and not apply:
        return await _render_bulk_modal(ctx, view, action, rows, raw_ids, across, form_nodes, bases)
    ctx.queryset = stmt
    selection = Selection(ctx, model, stmt)
    form_data = (
        await _resolve_bulk_form(ctx, form_cls, form_nodes, bases, rows, selection)
        if form_cls
        else None
    )
    if action.background_over is not None and len(rows) > action.background_over:
        raw_vals = getattr(form_data, "cleaned_data", None)
        if ctx.reg.enqueue_task_hook is None:
            raise RuntimeError("Background task runner is not initialized")
        task_rec = await ctx.reg.enqueue_task_hook(
            "obox.bulk_action",
            view_name=ctx.spec.name,
            action_name=action.name,
            ids=[r.id for r in rows],
            user_id=getattr(ctx.user, "id", None),
            form_values=dict(cast("Mapping[str, Any]", raw_vals))
            if isinstance(raw_vals, Mapping)
            else None,
        )
        ctx.toast(ctx.locale.gettext("Action queued in background."), color="info")
        return HTMLResponse("", 202, headers={"X-Obox-Task-Id": task_rec.task_id})
    bound = _bind_handler(ctx, view, action.handler)
    response = await call(bound, selection, form_data) if form_cls else await call(bound, selection)
    if response is not None:
        return response
    ctx.emit("obox:saved", count=len(rows))
    return HTMLResponse("", 204)


async def row_action_endpoint(ctx: Context) -> Response:
    view = ctx.spec.view
    ract = ctx.reg.row_actions_map.get(view, {}).get(ctx.request.path_params["row_action"])
    if ract is None:
        raise HTTPException(404)
    if not ctx.has_perm(ract.perm):
        raise HTTPException(403)
    model = view.model
    try:
        cond = pk_condition(model, ctx.request.path_params["id"])
    except (ValueError, TypeError) as exc:
        raise HTTPException(404) from exc
    obj = await ctx.db.scalar(ctx.base_queryset.where(cond))
    if obj is None:
        raise HTTPException(404)
    if ract.handler is None:
        raise HTTPException(404)
    bound = getattr(ctx.view_instance(view), ract.handler.__name__)
    n_params = len(list(inspect.signature(bound).parameters))
    if ract.form is not None:
        form_inst = (
            await _validate_declarative_form(ctx, ract.form)
            if issubclass(ract.form, DeclarativeForm)
            else None
        )
        res = (
            await call(bound, ctx, obj, form_inst)
            if n_params >= 3
            else await call(bound, obj, form_inst)
        )
    else:
        res = await call(bound, ctx, obj) if n_params >= 2 else await call(bound, obj)
    if isinstance(res, Response):
        return res
    ctx.emit("obox:saved", id=obj.id)
    return HTMLResponse("", 204)


def _grid_choices_meta(
    ctx: Context, plan: ListPlan
) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]], dict[str, dict[str, str]]]:
    c_labels: dict[str, dict[str, str]] = {}
    c_colors: dict[str, dict[str, str]] = {}
    f_choices: dict[str, dict[str, str]] = {}
    for k in plan.group_fields:
        if k in plan.annotations:
            continue
        typ = path(plan.model, k)[1].type.python_type
        if isinstance(typ, type) and issubclass(typ, Choices):
            c_labels[k] = {m.value: ctx.locale.gettext(m.label) for m in typ}
            if colors := typ.colors():
                c_colors[k] = dict(colors)
            if k in plan.allowed:
                f_choices[k] = c_labels[k]
        elif k in plan.allowed and isinstance(typ, type) and issubclass(typ, enum.Enum):
            f_choices[k] = {str(m.value): str(m.value) for m in typ}
    return c_labels, c_colors, f_choices


async def _row_action_allowed(ctx: Context, action_link: ui.Link, obj: Any) -> bool:
    target_obj = ctx.view_instance(ctx.reg.routes[action_link.target].view)
    for cls, method in (
        (UpdateView, "can_update"),
        (DeleteView, "can_delete"),
        (DetailView, "can_read"),
    ):
        if isinstance(target_obj, cls):
            return bool(await call(getattr(target_obj, method), ctx, obj))
    return True


async def _grid_sub_endpoints(
    ctx: Context, plan: ListPlan, state: ListState, v: type[Any]
) -> Response | None:
    p, m = ctx.params, plan.model
    if export_fmt := p.get("_export"):
        ann_keys = list(plan.annotations)
        rows_out = [
            [
                c.cell(rt[0], dict(zip(ann_keys, rt[1:], strict=True)), plain=True)
                for c in plan.columns
            ]
            for rt in await ctx.db.execute(plan.export_statement(state))
        ]
        return await _export_response(
            ctx,
            export_fmt,
            [c.label for c in plan.columns],
            rows_out,
            m.__resource__,
            v.label or m.__label__ or m.__name__,
        )
    if "_neighbors" in p:
        prev_pk, next_pk = await plan.neighbors(state, p["_neighbors"])
        u_spec, u_view, d_view, has_custom = _record_link_helper(ctx, m)
        n_ids = [pk for pk in (prev_pk, next_pk) if pk is not None]
        objs = (
            {i.id: i for i in await ctx.db.scalars(ctx.q(m).where(m.id.in_(n_ids)))}
            if (n_ids and has_custom)
            else {}
        )
        return JSONResponse(
            [
                await _resolve_record_url(ctx, m, pk, objs.get(pk), u_spec, u_view, d_view)
                if pk is not None
                else None
                for pk in (prev_pk, next_pk)
            ]
        )
    if "_expand_group" in p and state.grouping:
        rows = await plan.expand_group(state, p["_expand_group"])
        return JSONResponse(
            {"rows": [{"id": r.id, "cells": [value(r, k) for k in plan.db_paths]} for r in rows]}
        )
    return None


async def _build_grid_rows(
    ctx: Context,
    plan: ListPlan,
    state: ListState,
    executed: Sequence[Any],
    *,
    has_more: bool,
    actions_links: list[ui.Link],
    group_aggs: dict[tuple[Any, ...], dict[str, Any]],
) -> tuple[list[Any], str | None, list[Any]]:
    m = plan.model
    u_spec, u_view, d_view, _ = _record_link_helper(ctx, m)
    decoded, next_cursor, last_group = decode_page_rows(
        plan, state, executed, has_more=has_more, n_flags=len(actions_links)
    )
    previous = list(state.last_group)
    rows: list[Any] = []
    for obj, pk_id, keys, counts, ann_vals, flags in decoded:
        links = [
            (a.label, ctx.url(a.target, id=obj.id))
            for a, flag in zip(actions_links, flags, strict=True)
            if flag and await _row_action_allowed(ctx, a, obj)
        ]
        headers = [
            (
                keys[i],
                counts[i],
                group_aggs.get(tuple(keys[: i + 1]), {}) if i == len(keys) - 1 else {},
            )
            for i in range(len(keys))
            if previous[: i + 1] != keys[: i + 1]
        ]
        previous = keys
        url = await _resolve_record_url(ctx, m, pk_id, obj, u_spec, u_view, d_view)
        rows.append((pk_id, headers, links, url, [c.cell(obj, ann_vals) for c in plan.columns]))
    await foreign_labels(
        ctx,
        [
            (c.column, cells, i, cells[i])
            for i, c in enumerate(plan.columns)
            if c.column is not None and c.column.foreign_keys
            for *_, cells in rows
        ],
    )
    return rows, next_cursor, last_group


def _grid_sort_url(p: Mapping[str, str], change: Any, col_name: str) -> str:
    parts = p["sort"].split(",") if p.get("sort") else []
    idx = next((i for i, ps in enumerate(parts) if ps.removeprefix("-") == col_name), None)
    if idx is None:
        parts.insert(0, col_name)
    elif parts[idx] == col_name:
        parts[idx] = "-" + col_name
    else:
        parts.pop(idx)
    return str(change(sort=",".join(parts) or None, page=1, cursor=None, last_group=None))


async def _load_grid_prefs(ctx: Context) -> dict[str, Any]:
    if not getattr(ctx.user, "id", None):
        return {}
    rec = await ctx.db.scalar(
        select(GridPreference).where(
            GridPreference.user_id == ctx.user.id, GridPreference.grid_name == ctx.spec.name
        )
    )
    return rec.prefs if rec is not None else {}


def _grid_config(
    ctx: Context,
    v: type[Any],
    m: type[Model],
    plan: ListPlan,
    state: ListState,
    f_choices: dict[str, Any],
    saved_prefs: dict[str, Any],
) -> tuple[list[str], dict[str, Any]]:
    names = [c.name for c in plan.columns]
    labels_map = {c.name: c.label for c in plan.columns}
    for k in plan.group_fields:
        if k not in labels_map:
            labels_map[k] = ctx.locale.gettext(field_label(m, k, v.labels))
    cfg = {
        "grid_name": ctx.spec.name,
        "fields": names,
        "labels": labels_map,
        "messages": {msg: ctx.locale.gettext(msg) for msg in CLIENT_MESSAGES},
        "filters": {
            k: ("Decimal" if k in plan.annotations else path(m, k)[1].type.python_type.__name__)
            for k in plan.allowed
        },
        "choices": f_choices,
        "group": state.grouping,
        "sort": state.sorts,
        "where": state.conditions,
        "row_height": saved_prefs.get("row_height", getattr(v, "row_height", "md")),
        "pinned": saved_prefs.get("pinned", list(getattr(v, "pinned_columns", []))),
        "prefs": saved_prefs,
    }
    return names, cfg


async def _grid_create_url(ctx: Context, m: type[Model]) -> str | None:
    spec = related_route(ctx, m, "create")
    if not (spec and ctx.has_perm(spec.perm)):
        return None
    if issubclass(spec.view, CreateView) and not await call(
        ctx.view_instance(spec.view).can_create, ctx
    ):
        return None
    return ctx.url(spec.name)


async def grid(ctx: Context) -> Response:
    v = ctx.spec.view
    view_inst, m, p = ctx.view_instance(v), v.model, ctx.params
    plan = ListPlan.for_grid(
        ctx, v, list(await call(view_inst.get_ordering, ctx) or []), explicit=field_names(v)
    )
    state = plan.parse(p)
    ctx.queryset = plan.statement(state, order_by=state.order)
    for param_key, handler in (
        ("component", partial),
        ("action", bulk),
        ("row_action", row_action_endpoint),
    ):
        if param_key in ctx.request.path_params:
            return await handler(ctx)
    if sub := await _grid_sub_endpoints(ctx, plan, state, v):
        return sub

    summary_aggs = _normalize_summary(v.summary)
    total = await plan.totals(state, summary_aggs)
    ctx.total = total["total_rows"]
    group_aggs = await plan.group_totals(state, _normalize_group_summary(v.group_summary))
    actions_links = [
        a
        for a in v.row_actions
        if ctx.has_perm(getattr(a, "perm", None)) and ctx.has_perm(ctx.reg.routes[a.target].perm)
    ]
    size = int(getattr(v, "paginate_by", 50))
    executed, has_more, offset_base = await plan.page(
        state,
        size=size,
        paginator_class=getattr(v, "paginator_class", None),
        extra_cols=[a.when.sql(m, ctx) if a.when else m.id for a in actions_links],
    )
    rows, next_cursor, last_group = await _build_grid_rows(
        ctx,
        plan,
        state,
        executed,
        has_more=has_more,
        actions_links=actions_links,
        group_aggs=group_aggs,
    )

    def change(**kw: Any) -> str:
        params = {key: val for key, val in {**p, **kw}.items() if val is not None}
        if "where" in params:
            params["where"] = state.conditions[0]
        return ctx.url(ctx.spec.name, **params)

    c_labels, c_colors, f_choices = _grid_choices_meta(ctx, plan)
    import_spec = related_route(ctx, m, "import")
    names, cfg = _grid_config(ctx, v, m, plan, state, f_choices, await _load_grid_prefs(ctx))
    next_cursor_url = (
        change(
            cursor=next_cursor,
            last_group=json.dumps(last_group, default=str) if last_group else None,
            page=None,
        )
        if next_cursor
        else None
    )
    return await render(
        ctx,
        "grid.html",
        actions=[a for a in ctx.reg.actions.get(v, {}).values() if ctx.has_perm(a.perm)],
        decorated_row_actions=[
            ra for ra in ctx.reg.row_actions_map.get(v, {}).values() if ctx.has_perm(ra.perm)
        ],
        groups=[k.removeprefix("-") for k in state.grouping],
        kinds={c.name: c.kind for c in plan.columns},
        choice_labels=c_labels,
        choice_colors=c_colors,
        config=cfg,
        rows=rows,
        names=names,
        display_cols={c.name for c in plan.columns if c.render is not None},
        sort_url=fn_partial(_grid_sort_url, p, change),
        create=await _grid_create_url(ctx, m),
        import_url=ctx.url(import_spec.name)
        if import_spec and ctx.has_perm(import_spec.perm)
        else None,
        export_xlsx_url=change(_export="xlsx", page=None, cursor=None),
        export_csv_url=change(_export="csv", page=None, cursor=None),
        total=total,
        summary_keys=list(summary_aggs),
        page=state.page,
        offset_base=offset_base,
        size=size,
        has_more=has_more,
        next_cursor_url=next_cursor_url,
        change=change,
        modal=getattr(v, "modal", False),
    )


async def _parse_import_upload(
    ctx: Context, v: type[ImportView], import_fields: list[str], form_cls: type[ModelForm]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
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
    preview: list[dict[str, Any]] = []
    valid: list[dict[str, Any]] = []
    errors = 0
    for item in raw_rows:
        data_only = {k: item.get(k) for k in import_fields if k in item}
        form = form_cls(data_only, ctx=ctx)
        ok = await form.is_valid()
        if ok:
            valid.append(data_only)
        else:
            errors += 1
        preview.append(
            {
                "row": item.get("_row", 0),
                "data": data_only,
                "ok": ok,
                "errors": form.errors,
                "non_field_errors": form.non_field_errors,
            }
        )
    if errors == 0 and valid and ctx.session is not None:
        ctx.session["_import_staging"] = valid
    return preview, valid, errors


async def import_screen(ctx: Context) -> Response:
    v = cast("type[ImportView]", ctx.spec.view)
    m = v.model
    app_prefix = ctx.spec.name.rsplit(".", 1)[0]
    if not (ctx.has_perm(f"{app_prefix}.create") or ctx.has_perm(f"{app_prefix}.update")):
        raise HTTPException(403)
    mapper = sa_inspect(m)
    declared = field_names(v)
    import_fields = (
        [k for k in declared if k in mapper.columns and not is_attachment(m, k)]
        if declared is not None
        else [
            c.key
            for c in mapper.columns
            if c.key != "id" and not c.info.get("hidden") and not c.info.get("readonly")
        ]
    )
    if ctx.request.method == "GET" and ctx.params.get("template") == "1":
        return Response(
            await generate_import_template(
                import_fields, title=v.label or m.__label__ or m.__name__
            ),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f'attachment; filename="{m.__resource__}_template.xlsx"'
            },
        )
    form_cls: type[ModelForm] = (
        v.form_class
        if v.form_class and issubclass(v.form_class, ModelForm)
        else ModelForm.for_model(m, fields=import_fields)
    )
    preview: list[dict[str, Any]] = []
    valid: list[dict[str, Any]] = []
    errors = imported = 0
    confirmed = False
    if ctx.request.method == "POST":
        if ctx.params.get("confirm") == "1" or ctx.text("_confirm") == "1":
            staged = ctx.session.pop("_import_staging", None) if ctx.session is not None else None
            if not staged or not isinstance(staged, list):
                raise HTTPException(422, gettext_noop("No staged import data found."))
            staged_list = cast("list[dict[str, Any]]", staged)
            if len(staged_list) > v.async_threshold:
                if ctx.reg.enqueue_task_hook is None:
                    raise RuntimeError("Background task runner is not initialized")
                rec = await ctx.reg.enqueue_task_hook(
                    "obox.import_rows",
                    view_name=ctx.spec.name,
                    rows=staged_list,
                    import_fields=import_fields,
                    user_id=getattr(ctx.user, "id", None),
                )
                ctx.toast(ctx.locale.gettext("Import queued in background."), color="info")
                return HTMLResponse("", 202, headers={"X-Obox-Task-Id": rec.task_id})
            imported = await _upsert_import_rows(ctx, v, staged_list, import_fields)
            confirmed = True
            ctx.add_message(
                "success", ctx.locale.gettext("Imported {count} records.", count=imported)
            )
            if (grid_url := link(ctx, m, "grid")) and not ctx.hx:
                return ctx.redirect(grid_url)
        else:
            preview, valid, errors = await _parse_import_upload(ctx, v, import_fields, form_cls)
    return await render(
        ctx,
        "import.html",
        import_fields=import_fields,
        preview_rows=preview,
        error_count=errors,
        valid_count=len(valid),
        imported_count=imported,
        confirmed=confirmed,
        template_url=ctx.url(ctx.spec.name, template="1"),
        confirm_url=ctx.url(ctx.spec.name, confirm="1"),
        grid_url=link(ctx, m, "grid"),
    )


async def calendar_move(ctx: Context) -> Response:
    v = cast("type[CalendarView]", ctx.spec.view)
    m = v.model
    update_spec = related_route(ctx, m, "update")
    perm = update_spec.perm if update_spec else f"{ctx.spec.name.rsplit('.', 1)[0]}.update"
    if not ctx.has_perm(perm):
        raise HTTPException(403)
    try:
        pk, new_date = int(ctx.text("id")), ctx.locale.parse_date(ctx.text("date"))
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
    if v.end_field:
        raw_end = ctx.text("end_date")
        if raw_end:
            try:
                end_dt = ctx.locale.parse_date(raw_end)
            except ValueError as exc:
                raise HTTPException(422, gettext_noop("Invalid end date.")) from exc
        else:
            # D2: preserve multi-day event duration on drag-move when end_date not explicitly sent
            old_start, old_end = getattr(obj, v.date_field, None), getattr(obj, v.end_field, None)
            end_dt = (new_date + (old_end - old_start)) if (old_start and old_end) else None
        if end_dt is not None:
            if end_dt < new_date:
                raise HTTPException(422, gettext_noop("End date cannot precede start date."))
            payload[v.end_field] = end_dt
    # D2: validate through ModelForm if configured on update view
    if (
        update_spec
        and (fc := getattr(update_spec.view, "form_class", None))
        and issubclass(fc, ModelForm)
    ):
        mf = fc(
            {
                **{
                    c.key: getattr(obj, c.key)
                    for c in sa_inspect(m).columns
                    if c.key in obj.__dict__
                },
                **payload,
            },
            instance=obj,
            ctx=ctx,
        )
        if not await mf.is_valid():
            raise HTTPException(422, str(mf.errors or mf.non_field_errors))
        payload = mf.writable_data()
    await service.update(obj, payload, ctx=ctx)
    ctx.emit("obox:saved", id=obj.id)
    return HTMLResponse("", 204)


def _calendar_window(
    ctx: Context, cal_mode: str
) -> tuple[date, date, list[list[date]], date, dict[str, str], dict[str, str]]:
    try:
        anchor = (
            date.fromisoformat(ctx.params["date"])
            if "date" in ctx.params
            else (
                date.fromisoformat(ctx.params["month"] + "-01")
                if "month" in ctx.params
                else ctx.today()
            )
        )
    except ValueError as exc:
        msg = (
            "'month' must be in YYYY-MM format."
            if "month" in ctx.params
            else "'date' must be in YYYY-MM-DD format."
        )
        raise FilterError(gettext_noop(msg)) from exc
    if cal_mode == "month":
        first = anchor.replace(day=1)
        weeks = calendar.Calendar().monthdatescalendar(first.year, first.month)
        return (
            weeks[0][0],
            weeks[-1][-1],
            weeks,
            first,
            {"view": cal_mode, "month": (first - timedelta(days=1)).strftime("%Y-%m")},
            {"view": cal_mode, "month": (first + timedelta(days=32)).strftime("%Y-%m")},
        )
    span = 7 if cal_mode == "week" else 3
    first = anchor - timedelta(days=anchor.weekday()) if span == 7 else anchor
    days_list = [first + timedelta(days=i) for i in range(span)]
    return (
        days_list[0],
        days_list[-1],
        [days_list],
        first,
        {"view": cal_mode, "date": (first - timedelta(days=span)).isoformat()},
        {"view": cal_mode, "date": (first + timedelta(days=span)).isoformat()},
    )


async def _load_calendar_events(
    ctx: Context,
    v: type[CalendarView],
    m: type[Model],
    range_start: date,
    range_end: date,
    cal_fields: Sequence[str],
    u_spec: Any,
    u_view: Any,
    d_view: Any,
) -> tuple[dict[date, list[tuple[str | CalendarEvent, str | None, int]]], list[dict[str, Any]]]:
    format_event = ctx.view_instance(v).event
    events: dict[date, list[tuple[str | CalendarEvent, str | None, int]]] = {}
    timeline: list[dict[str, Any]] = []
    for obj in await ctx.db.scalars(ctx.queryset.options(*loaders(m, cal_fields))):
        title = " · ".join(str(ctx.locale.format(value(obj, f))) for f in cal_fields) or str(obj)
        ev = format_event(obj) or (
            CalendarEvent(title=title, color=str(value(obj, v.color_field) or "blue"))
            if v.color_field
            else None
        )
        event_url = await _resolve_record_url(ctx, m, obj.id, obj, u_spec, u_view, d_view)
        start_d: date = getattr(obj, v.date_field)
        end_d: date = (
            getattr(obj, v.end_field) if (v.end_field and getattr(obj, v.end_field)) else start_d
        )
        disp: str | CalendarEvent = ev or title
        timeline.append(
            {"id": obj.id, "start": start_d, "end": end_d, "event": disp, "url": event_url}
        )
        cur_d = max(start_d, range_start)
        while cur_d <= min(end_d, range_end):
            events.setdefault(cur_d, []).append((disp, event_url, obj.id))
            cur_d += timedelta(days=1)
    return events, timeline


async def month(ctx: Context) -> Response:
    v = cast("type[CalendarView]", ctx.spec.view)
    m = v.model
    cal_mode = ctx.params.get("view", getattr(v, "default_view", "month"))
    if cal_mode not in ("month", "week", "3day"):
        raise FilterError(gettext_noop("Calendar view must be 'month', 'week', or '3day'."))
    range_start, range_end, weeks, first, prev_params, next_params = _calendar_window(ctx, cal_mode)
    if ctx.params.get("where"):
        try:
            cal_filter = json.loads(ctx.params["where"])
        except ValueError as exc:
            raise FilterError(gettext_noop("Invalid JSON in 'where'.")) from exc
        ctx.queryset = ctx.queryset.where(where(m, cal_filter, ctx, set(v.filterable)))
    day_col, end_col, base_unfiltered = (
        getattr(m, v.date_field),
        getattr(m, v.end_field) if v.end_field else None,
        ctx.queryset,
    )
    range_cond = (
        (day_col <= range_end)
        & ((end_col >= range_start) | (end_col.is_(None) & (day_col >= range_start)))
        if end_col is not None
        else day_col.between(range_start, range_end)
    )
    ctx.queryset = ctx.queryset.where(range_cond).order_by(day_col, m.id)
    if "component" in ctx.request.path_params:
        return await partial(ctx)
    cal_fields = field_names(v) or ()
    u_spec, u_view, d_view, _ = _record_link_helper(ctx, m)
    events, timeline = await _load_calendar_events(
        ctx, v, m, range_start, range_end, cal_fields, u_spec, u_view, d_view
    )
    undated = (
        [
            {
                "id": obj.id,
                "title": " · ".join(str(ctx.locale.format(value(obj, f))) for f in cal_fields)
                or str(obj),
                "url": link(ctx, m, "detail", obj.id),
            }
            for obj in await ctx.db.scalars(
                base_unfiltered.where(day_col.is_(None))
                .options(*loaders(m, cal_fields))
                .order_by(m.id)
                .limit(50)
            )
        ]
        if getattr(v, "show_undated", True) and sa_inspect(m).columns[v.date_field].nullable
        else []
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

    return await render(
        ctx,
        "calendar.html",
        cal_mode=cal_mode,
        weeks=weeks,
        events=events,
        timeline_events=timeline,
        undated=undated,
        add=add,
        prev=ctx.url(ctx.spec.name, **prev_params),
        next=ctx.url(ctx.spec.name, **next_params),
        today_url=ctx.url(ctx.spec.name, view=cal_mode, date=ctx.today().isoformat()),
        view_urls={
            mode: ctx.url(ctx.spec.name, view=mode, date=first.isoformat())
            for mode in ("month", "week", "3day")
        },
        move_url=ctx.request.url.path.rstrip("/") + "/_move" if (u_spec and u_view) else None,
        range_create_url=link(ctx, m, "create"),
        date_field=v.date_field,
        end_field=v.end_field or "",
        first=first,
        has_end_field=bool(v.end_field),
    )


async def analytics_screen(ctx: Context) -> Response:
    if "component" in ctx.request.path_params:
        return await partial(ctx)
    if pivot_name := ctx.params.get("_export_pivot"):
        comp = ctx.reg.nodes.get(ctx.spec.view, {}).get(pivot_name)
        if not isinstance(comp, ui.PivotTable):
            raise HTTPException(404)
        piv = (await data(ctx, comp, False)).get("pivot", {})
        headers = [piv.get("row_dim") or "Row", *[str(c) for c in piv.get("col_keys", [])]]
        rows_out = [
            [r["key"], *[cell["value"] for cell in r["cells"]]] for r in piv.get("rows", [])
        ]
        return await _export_response(
            ctx, ctx.params.get("format", "xlsx"), headers, rows_out, pivot_name, pivot_name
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
        ctx.queryset = (
            await call(hook, ctx, ctx.queryset)
            if len(inspect.signature(hook).parameters) >= 2
            else await call(hook, ctx)
        )
    if hasattr(view, "model") and ctx.queryset is not None:
        ctx.queryset = ctx.apply_scope(ctx.queryset, view.model)
    ctx.base_queryset = ctx.queryset


async def _grid_prefs_endpoint(ctx: Context, *, reset: bool = False) -> Response:
    user = ctx.require_user()
    grid_name = ctx.request.path_params["name"]
    existing = await ctx.db.scalar(
        select(GridPreference).where(
            GridPreference.user_id == user.id, GridPreference.grid_name == grid_name
        )
    )
    if reset:
        if existing is not None:
            await ctx.db.delete(existing)
            await ctx.db.flush()
        return JSONResponse({"reset": True})
    raw_body = await ctx.request.body()
    try:
        raw_payload: Any = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except ValueError as exc:
        raise HTTPException(400, gettext_noop("Invalid preferences payload")) from exc
    if not isinstance(raw_payload, dict):
        raise HTTPException(400, gettext_noop("Invalid preferences payload"))
    allowed = {"order", "widths", "hidden", "pinned", "row_height"}
    cleaned = {str(k): v for k, v in cast("dict[str, Any]", raw_payload).items() if k in allowed}
    encoded = json.dumps(cleaned)
    if existing is None:
        ctx.db.add(GridPreference(user_id=user.id, grid_name=grid_name, prefs_json=encoded))
    else:
        existing.prefs_json = encoded
    await ctx.db.flush()
    return JSONResponse(cleaned)


ROUTABLES = [
    StaticRoutable(
        (
            Endpoint(
                "/_grid/{name}/prefs",
                "obox.grid.prefs",
                ("POST",),
                lambda ctx: _grid_prefs_endpoint(ctx, reset=False),
                LOGIN,
            ),
            Endpoint(
                "/_grid/{name}/prefs/reset",
                "obox.grid.prefs.reset",
                ("POST",),
                lambda ctx: _grid_prefs_endpoint(ctx, reset=True),
                LOGIN,
            ),
        )
    )
]


async def screen(ctx: Context) -> Response:
    view_inst = ctx.view_instance(ctx.spec.view)
    if (custom_dispatch := getattr(view_inst, "dispatch", None)) is not None:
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
            return (
                await partial(ctx)
                if "component" in ctx.request.path_params
                else await render(ctx, "page.html")
            )
        case _:
            return await record(ctx)
