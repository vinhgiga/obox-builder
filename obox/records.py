from __future__ import annotations

import enum
import itertools
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from sqlalchemy import Text, inspect, or_, update
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.exc import StaleDataError
from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, JSONResponse, Response

from . import ui
from .comments import list_comments
from .components import build_tree, tree_values
from .core import ValidationError, call
from .db import Choices, SoftDeleteMixin, Stamped, VersionMixin
from .fieldtypes import decode_pk, encode_pk, pk_columns, pk_condition
from .forms import ModelForm
from .history import get_history, record_history
from .i18n import gettext_noop, normalize_nfc
from .query import Query, coerce, field, field_label, loaders, path, where
from .screens import fields, foreign_labels, link, related_route, render, value
from .services import ProtectedDeleteError, collect_related, get_service, snapshot_model
from .uploads import files, is_attachment
from .views import (
    CreateView,
    DeleteView,
    DetailView,
    UpdateView,
    View,
    field_sections,
    uses_layout,
)
from .web import redirect

if TYPE_CHECKING:
    from .core import Context
    from .db import Model

__all__ = ["RecordForm", "choices", "inputs", "multi_choices", "record"]

_KIND_BY_TYPE: dict[type[Any], str] = {
    date: "date",
    datetime: "datetime-local",
    int: "number",
    float: "number",
    Decimal: "number",
    bool: "checkbox",
}


class RecordForm:
    def __init__(self, controls: list[dict[str, Any]]) -> None:
        self._fields = {f["name"]: f for f in controls}

    def __iter__(self) -> Any:
        return iter(self._fields.values())

    def __getitem__(self, name: str) -> dict[str, Any]:
        return self._fields[name]


def _raw_value(obj: Any, dotted: str) -> Any:
    for part in dotted.split("."):
        if obj is None:
            return None
        obj = getattr(obj, part)
    return obj


def _label_text(raw: Any) -> str:
    return "" if raw is None else str(getattr(raw, "label", raw))


def _valid_int_id(raw: str) -> int | None:
    if not raw.isdecimal() or len(raw) > 10:
        return None
    parsed = int(raw)
    return parsed if parsed <= 2**31 - 1 else None


def _field_error(ctx: Context, msg_id: str, lbl: Any, field_name: str) -> ValidationError:
    return ValidationError(
        ctx.locale.gettext(msg_id, field=ctx.locale.gettext(str(lbl))),
        field=field_name,
    )


def _choice_meta(typ: Any) -> tuple[list[tuple[str, str]], dict[str, str], dict[str, str]]:
    if isinstance(typ, type) and issubclass(typ, Choices):
        opts = typ.options()
        return opts, dict(opts), dict(typ.colors())
    if isinstance(typ, type) and issubclass(typ, enum.Enum):
        return [(str(e.value), str(e.value)) for e in typ], {}, {}
    return [], {}, {}


def _control(
    key: Any,
    name: str,
    kind: str,
    val: Any,
    column: Any,
    widget: Any,
    option_colors: dict[str, str],
    option_labels: dict[str, str],
    *,
    readonly: bool,
    required: bool,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "key": key,
        "name": name,
        "kind": kind,
        "val": val,
        "column": column,
        "widget": widget,
        "option_colors": {**option_colors, **getattr(widget, "option_colors", {})},
        "option_labels": option_labels,
        "help_text": column.info.get("help_text") or "",
        "readonly": readonly,
        "required": required,
        **extra,
    }


async def _fk_target_stmt(ctx: Context, column: Any, widget: Any) -> tuple[type[Model], Any]:
    target = ctx.database.models[next(iter(column.foreign_keys)).column.table.name]
    if getattr(ctx.spec.view, "options_perm", None) == "strict":
        spec = ctx.reg.find(target, "grid")
        if not spec:
            raise HTTPException(403)
        ctx.require(spec.perm)
    stmt = ctx.q(target)
    if widget_where := getattr(widget, "where", None):
        condition = await call(widget_where, ctx, stmt) if callable(widget_where) else widget_where
        stmt = stmt.where(where(target, condition, ctx))
    return target, stmt


async def choices(
    ctx: Context, column: Any, name: str, lookup: str, widget: Any, save: bool
) -> list[tuple[str, str]] | None:
    target, base_stmt = await _fk_target_stmt(ctx, column, widget)
    stmt = base_stmt.order_by(target.id)
    if save:
        parsed = _valid_int_id(ctx.text(name))
        if parsed is None:
            return []
        with ctx.db.no_autoflush:
            return (
                [(str(parsed), "")] if await ctx.db.scalar(stmt.where(target.id == parsed)) else []
            )

    limit = ctx.settings.FK_AUTOCOMPLETE_THRESHOLD
    text = getattr(widget, "text", None)
    widget_where = getattr(widget, "where", None)
    cache: Any = ("choices", target, id(widget) if (widget_where or text) else None)
    if cache not in ctx.memo:
        load_stmt = stmt.limit(limit + 1)
        if text:
            load_stmt = load_stmt.options(*loaders(target, [text]))
        ctx.memo[cache] = [
            (str(x.id), _label_text(_raw_value(x, text)) if text else str(x))
            for x in await ctx.db.scalars(load_stmt)
        ]
    options: list[tuple[str, str]] = ctx.memo[cache]
    if (
        len(options) <= limit
        and not isinstance(widget, ui.Autocomplete)
        and widget is not ui.Autocomplete
    ):
        return options
    if ctx.params.get("_options") == lookup and "matches" not in ctx.memo:
        term = ctx.params.get("q", "").strip()
        ctx.memo["matches"] = []
        if len(term) >= getattr(widget, "min_chars", ui.Autocomplete.min_chars):
            search_col = text or next(
                (k for k in ("name", "display_name", "title", "code") if k in fields(target)), None
            )
            if search_col:
                rels, col_expr = path(target, search_col)
                for rel in rels:
                    stmt = stmt.outerjoin(rel)
                stmt = stmt.where(col_expr.icontains(term, autoescape=True))
            elif (parsed := _valid_int_id(term)) is not None:
                stmt = stmt.where(target.id == parsed)
            else:
                return None
            stmt = stmt.limit(getattr(widget, "limit", ui.Autocomplete.limit))
            if text:
                stmt = stmt.options(*loaders(target, [text]))
            ctx.memo["matches"] = [
                (x.id, _label_text(_raw_value(x, text)) if text else str(x))
                for x in await ctx.db.scalars(stmt)
            ]
    return None


async def multi_choices(
    ctx: Context,
    column: Any,
    widget: ui.MultiSelect,
    enum_options: list[tuple[str, str]],
    save: bool,
    raw_values: list[str],
) -> tuple[list[tuple[str, str]], list[dict[str, Any]], set[str]]:
    if isinstance(widget, ui.TreeSelect) and widget.nodes:
        resolved: Sequence[dict[str, Any]] = (
            await call(widget.nodes, ctx, ctx.queryset) if callable(widget.nodes) else widget.nodes
        ) or ()
        nodes = list(resolved)
        return [], nodes, tree_values(nodes)
    if column.foreign_keys:
        target, base_stmt = await _fk_target_stmt(ctx, column, widget)
        if save:
            parsed_ids = [_valid_int_id(raw) for raw in raw_values]
            if not parsed_ids or any(pid is None for pid in parsed_ids):
                return [], [], set()
            clean_ids = [pid for pid in parsed_ids if pid is not None]
            with ctx.db.no_autoflush:
                valid = set(
                    await ctx.db.scalars(
                        base_stmt.with_only_columns(target.id).where(target.id.in_(clean_ids))
                    )
                )
            return [], [], {str(pk) for pk in valid}
        text = widget.text
        if isinstance(widget, ui.TreeSelect):
            groups = widget.group_columns()
            if text:
                cols = list(dict.fromkeys([*groups, text, "id"]))
                q = Query(target, select=cols, order_by=cols).compile(ctx, base=base_stmt)
                rows = (await ctx.db.execute(q)).mappings()
                nodes = build_tree(
                    [
                        (
                            tuple(_label_text(row[g]) for g in groups),
                            str(row["id"]),
                            _label_text(row[text]),
                        )
                        for row in rows
                    ]
                )
            else:
                q = (
                    Query(target, order_by=[*groups, "id"])
                    .compile(ctx, base=base_stmt)
                    .options(*loaders(target, groups))
                )
                nodes = build_tree(
                    [
                        (
                            tuple(_label_text(_raw_value(row, g)) for g in groups),
                            str(row.id),
                            str(row),
                        )
                        for row in await ctx.db.scalars(q)
                    ]
                )
            return [], nodes, set()
        order = [text, "id"] if text else ["id"]
        q = Query(target, order_by=order).compile(ctx, base=base_stmt)
        if text:
            q = q.options(*loaders(target, [text]))
        opts = [
            (str(x.id), _label_text(_raw_value(x, text)) if text else str(x))
            for x in await ctx.db.scalars(q)
        ]
        return opts, [], {k for k, _ in opts}
    base_options = enum_options or [(str(x), str(x)) for x in column.info.get("choices") or ()]
    if isinstance(widget, ui.TreeSelect):
        nodes = [{"value": k, "label": v} for k, v in base_options]
        return [], nodes, {k for k, _ in base_options}
    return base_options, [], {k for k, _ in base_options}


async def inputs(
    ctx: Context,
    obj: Model,
    names: Sequence[str],
    readonly: bool,
    save: bool,
    prefix: str = "",
    widgets: dict[str, Any] | None = None,
    root: Any = None,
    readonly_fields: Sequence[str] = (),
    multi_allowed: bool = False,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    m = type(obj)
    obj_pk = getattr(obj, pk_columns(m)[0].key, None)
    for key in names:
        name = prefix + key
        widget = (widgets or {}).get(key)
        if key in readonly_fields and not is_attachment(m, key):
            col_obj = path(m, key)[1]
            _, opt_labels, colors = _choice_meta(col_obj.type.python_type)
            result.append(
                _control(
                    field_label(m, key, ctx.spec.view.labels),
                    name,
                    "text",
                    value(obj, key),
                    col_obj,
                    widget,
                    colors,
                    opt_labels,
                    readonly=True,
                    required=False,
                )
            )
            continue
        if is_attachment(m, key):
            result.append(
                {
                    "key": key,
                    "name": name,
                    "kind": "files",
                    "required": False,
                    "widget": widget or ui.Attachments,
                    "pending": save and not obj_pk and key not in readonly_fields,
                    "files": []
                    if not obj_pk
                    else await files(
                        ctx, root or obj, obj, key, name, save and key not in readonly_fields
                    ),
                    "readonly": readonly or key in readonly_fields,
                }
            )
            continue
        attr = field(m, key)
        c = inspect(m).columns[key]
        typ = c.type.python_type
        lbl = field_label(m, key, ctx.spec.view.labels)
        enum_options, opt_labels, colors = _choice_meta(typ)
        lookup = prefix.split("-", 1)[0] + "." + key if prefix else key
        locked = bool(readonly or c.primary_key or c.info.get("readonly"))
        required = not c.nullable and c.default is None and typ is not bool
        default = getattr(c.default, "arg", None) if c.default is not None else None

        if multi_allowed and not locked and isinstance(widget, ui.MultiSelect):
            kind = "tree" if isinstance(widget, ui.TreeSelect) else "multiple"
            initial_values = (
                [v for v in ctx.params.getlist("initial." + key) if v] if not obj_pk else []
            )
            multi_values: list[Any] = []
            if save:
                raw_list = list(
                    dict.fromkeys(
                        v for v in ctx.form.getlist(name) if isinstance(v, str) and v != ""
                    )
                )
                if not raw_list and required:
                    raise _field_error(ctx, gettext_noop("{field} is required"), lbl, name)
                options, nodes, allowed = await multi_choices(
                    ctx, c, widget, enum_options, True, raw_list
                )
                if raw_list and any(raw not in allowed for raw in raw_list):
                    raise _field_error(ctx, gettext_noop("Invalid value for {field}"), key, name)
                try:
                    multi_values = [coerce(attr, raw, ctx) for raw in raw_list]
                except (ValueError, OverflowError, InvalidOperation) as exc:
                    raise _field_error(ctx, gettext_noop("{field} is invalid"), lbl, name) from exc
                setattr(obj, key, multi_values[0] if multi_values else default)
            else:
                options, nodes, _ = await multi_choices(ctx, c, widget, enum_options, False, [])
            result.append(
                _control(
                    lbl,
                    name,
                    kind,
                    initial_values,
                    c,
                    widget,
                    colors,
                    opt_labels,
                    readonly=locked,
                    required=required,
                    options=options,
                    nodes=nodes,
                    multi_values=multi_values,
                    lookup=lookup,
                )
            )
            continue

        kind = _KIND_BY_TYPE.get(typ, "text")
        options, remote = [], False
        if c.foreign_keys and not locked:
            available = await choices(ctx, c, name, lookup, widget, save)
            remote = available is None
            options = available or []
        elif enum_options:
            options = enum_options
        elif c.info.get("choices"):
            options = [(str(x), str(x)) for x in c.info["choices"]]
        if options or c.foreign_keys:
            kind = "radio" if getattr(widget, "kind", None) == "radio" else "select"
        if remote:
            kind = "autocomplete"
        if isinstance(widget, ui.Textarea) or isinstance(c.type, Text):
            kind = "textarea"

        initial = value(obj, key)
        if not obj_pk:
            initial = ctx.params.get(
                "initial." + key, default if not callable(default) else initial
            )
        if isinstance(initial, datetime) and not locked:
            initial = ctx.local(initial).strftime("%Y-%m-%d %H:%M")

        if save and not locked:
            raw = normalize_nfc(ctx.text(name))
            if not raw and c.default and not obj_pk and typ is not bool:
                continue
            if not raw and default is not None and obj_pk and typ is not bool:
                if callable(default):
                    continue
                raw = str(default)
            if not raw and required:
                raise _field_error(ctx, gettext_noop("{field} is required"), lbl, name)
            if raw and kind in ("select", "radio") and raw not in dict(options):
                raise _field_error(ctx, gettext_noop("Invalid value for {field}"), key, name)
            if typ is bool:
                raw = raw or "0"
            if raw and (length := getattr(c.type, "length", None)) and len(raw) > length:
                raise ValidationError(key, field=name)
            try:
                parsed = coerce(attr, raw, ctx) if raw else default
            except (ValueError, OverflowError, InvalidOperation) as exc:
                raise _field_error(ctx, gettext_noop("{field} is invalid"), lbl, name) from exc
            setattr(obj, key, parsed)

        result.append(
            _control(
                lbl,
                name,
                kind,
                initial,
                c,
                widget,
                colors,
                opt_labels,
                readonly=locked,
                required=required,
                options=options,
                lookup=lookup,
            )
        )
    return result


async def _toolbar_save(ctx: Context, view: type[View], intent: str) -> ui.Save | None:
    tb = view.bottom_toolbar
    if not tb or not uses_layout(tb):
        return None
    tree = await call(ctx.view_instance(tb).layout, ctx)
    leaves = (
        [tree]
        if isinstance(tree, ui.Component)
        else (list(tree.iter_components()) if isinstance(tree, ui.LayoutNode) else [])
    )
    return next(
        (
            comp
            for comp in leaves
            if isinstance(comp, ui.Save) and getattr(comp, "name", None) == intent
        ),
        None,
    )


def _fanout_create_objects(m: type[Model], obj: Model, form: list[dict[str, Any]]) -> list[Model]:
    """Expand MultiSelect overrides in form_overrides into multiple records on create (UC19.9)."""
    fanout = [
        (f["column"].key, f["multi_values"])
        for f in form
        if f.get("multi_values") and len(f["multi_values"]) > 1
    ]
    if not fanout:
        return [obj]
    base_values = {
        f["column"].key: getattr(obj, f["column"].key)
        for f in form
        if "column" in f and not f["readonly"] and f["column"].key in obj.__dict__
    }
    fan_keys = [k for k, _ in fanout]
    objs: list[Model] = []
    for idx, combo in enumerate(itertools.product(*(vals for _, vals in fanout))):
        target = obj if idx == 0 else m()
        if idx > 0:
            for k, val in base_values.items():
                setattr(target, k, val)
        for k, val in zip(fan_keys, combo, strict=True):
            setattr(target, k, val)
        objs.append(target)
    return objs


async def record(ctx: Context) -> Response:
    from .components import partial, permitted

    v = ctx.spec.view
    view = ctx.view_instance(v)
    m = v.model
    mode = ctx.spec.action
    post = ctx.request.method == "POST" and "component" not in ctx.request.path_params
    pk = ctx.request.path_params.get("id")
    button = None
    if post and mode in ("create", "update"):
        intent = ctx.text("intent")
        nodes = ctx.reg.nodes[v]
        if intent:
            button = nodes.get(intent) or await _toolbar_save(ctx, v, intent)
            if not isinstance(button, ui.Save):
                raise HTTPException(403)
            if not permitted(ctx, button, nodes):
                raise HTTPException(403)
            if button.destination == "next" and mode != "update":
                raise HTTPException(403)
    if mode == "create" and isinstance(view, CreateView) and not await call(view.can_create, ctx):
        raise HTTPException(403)
    obj: Model = m()
    sections = field_sections(v)
    declared_names = (
        [key for _, _, section_rows in sections for row in section_rows for key in row]
        if sections is not None
        else None
    )
    can_update = True
    can_delete = True

    restore_requested = (
        post
        and mode == "delete"
        and (ctx.params.get("restore") == "1" or ctx.text("_restore") == "1")
    )

    if pk is not None:
        try:
            pk_vals = decode_pk(m, pk)
            pk_cond = pk_condition(m, pk)
        except (ValueError, TypeError) as exc:
            raise HTTPException(404) from exc
        pk_cols = pk_columns(m)
        if post and not restore_requested:
            guard = (
                update(m)
                .where(pk_cond, ctx.scope(m))
                .values(**{col.key: val for col, val in zip(pk_cols, pk_vals, strict=True)})
            )
            if (
                await ctx.db.scalar(
                    guard.returning(pk_cols[0]).execution_options(synchronize_session=False)
                )
                is None
            ):
                raise HTTPException(404)
        if restore_requested and issubclass(m, SoftDeleteMixin):
            found = await get_service(m, ctx=ctx).get(pk, ctx=ctx, include_deleted=True)
        else:
            ctx.queryset = ctx.queryset.where(pk_cond)
            stmt = ctx.queryset.options(*loaders(m, v.readonly_fields))
            for key in declared_names or ():
                if is_attachment(m, key):
                    stmt = stmt.options(selectinload(getattr(m, key)))
            for inline in v.inlines:
                rel = getattr(m, inline.relation)
                if not rel.property.info.get("owned"):
                    raise ValueError(inline.relation)
                child_cls = rel.property.mapper.class_
                stmt = stmt.options(
                    selectinload(rel).options(
                        *loaders(child_cls, inline.readonly_fields),
                        *(
                            selectinload(getattr(child_cls, key))
                            for key in inline.fields
                            if is_attachment(child_cls, key)
                        ),
                    )
                )
            found = await ctx.db.scalar(stmt)
        if found is None:
            raise HTTPException(404)
        obj = found
    ctx.obj = obj

    if restore_requested and isinstance(obj, SoftDeleteMixin):
        await get_service(m, ctx=ctx).restore(obj, ctx=ctx)
        await ctx.db.flush()
        target = link(ctx, m, "grid")
        return redirect(ctx, target) if target else HTMLResponse(ctx.locale.gettext("Restored"))

    if pk is not None:
        if mode == "detail" and isinstance(view, DetailView):
            if not await call(view.can_read, ctx, obj):
                raise HTTPException(403)
        elif mode == "update" and isinstance(view, UpdateView):
            can_update = bool(await call(view.can_update, ctx, obj))
            if post and not can_update:
                raise HTTPException(409)
        elif mode == "delete" and isinstance(view, DeleteView):
            can_delete = bool(await call(view.can_delete, ctx, obj))
            if post and not can_delete:
                raise HTTPException(409)

    readonly = (mode == "update" and not can_update) or mode in ("detail", "delete")
    ctx.readonly = readonly
    ctx.can_delete = can_delete
    if "component" in ctx.request.path_params:
        return await partial(ctx)

    if (
        post
        and mode == "update"
        and isinstance(obj, VersionMixin)
        and (submitted_ver := ctx.text("_version"))
    ):
        try:
            if int(submitted_ver) != int(obj.version):
                raise StaleDataError("Concurrent edit conflict")
        except ValueError as exc:
            raise HTTPException(422, gettext_noop("Invalid version")) from exc

    protected_impacts: list[Any] = []
    affected_impacts: list[Any] = []
    use_soft_delete = False
    if mode == "delete" and pk is not None:
        soft_opt = getattr(v, "soft_delete", None)
        use_soft_delete = (
            isinstance(obj, SoftDeleteMixin)
            if soft_opt is None
            else (bool(soft_opt) and isinstance(obj, SoftDeleteMixin))
        )
        if not use_soft_delete:
            protected_impacts, affected_impacts = await collect_related(
                ctx.db, obj, ctx.database.models.values()
            )
            if protected_impacts:
                can_delete = ctx.can_delete = False
                if post:
                    raise ProtectedDeleteError(
                        ctx.locale.gettext(
                            "Cannot delete this record because protected related records exist."
                        ),
                        protected=protected_impacts,
                    )

    save = post and not readonly
    active_model_form: ModelForm | None = None
    if save and v.form_class is not None and issubclass(v.form_class, ModelForm):
        active_model_form = v.form_class(
            ctx.form, instance=obj if mode == "update" else None, ctx=ctx
        )
        if not await active_model_form.is_valid():
            if ctx.hx:
                first_f = next(iter(active_model_form.errors), None)
                msg = (
                    active_model_form.errors[first_f][0]
                    if first_f
                    else (
                        active_model_form.non_field_errors[0]
                        if active_model_form.non_field_errors
                        else "Invalid form"
                    )
                )
                raise ValidationError(msg, field=first_f)
            form_controls = await inputs(
                ctx,
                obj,
                list(active_model_form.form_fields.keys()),
                readonly=False,
                save=False,
                widgets=v.form_overrides,
                readonly_fields=v.readonly_fields,
            )
            for ctrl in form_controls:
                cname = ctrl["name"]
                if cname in active_model_form.bound_data:
                    ctrl["val"] = active_model_form.bound_data[cname]
                if cname in active_model_form.errors:
                    ctrl["errors"] = active_model_form.errors[cname]
            resp = await render(
                ctx,
                "record.html",
                obj=obj,
                form=RecordForm(form_controls),
                field_sections=[
                    {"title": None, "description": "", "rows": [[f] for f in form_controls]}
                ],
                groups=[],
                readonly=False,
                can_update=can_update,
                can_delete=can_delete,
                form_errors=active_model_form.errors,
                non_field_errors=active_model_form.non_field_errors,
                record_list=link(ctx, m, "grid") if mode in ("detail", "update") else None,
                mode=mode,
            )
            resp.status_code = 422
            return resp
        for col_name, val in active_model_form.writable_data().items():
            setattr(obj, col_name, val)

    names = declared_names
    if names is None:
        if v.form_class is not None and issubclass(v.form_class, ModelForm) and v.form_class.fields:
            names = list(v.form_class.fields)
        else:
            names = [
                *v.readonly_fields,
                *(
                    k
                    for k in fields(m)
                    if k != "id"
                    and k not in v.readonly_fields
                    and not inspect(m).columns[k].info.get("readonly")
                ),
            ]
        sections = [(None, "", [(k,) for k in names])]

    old_snap = (
        snapshot_model(obj) if (post and mode in ("update", "delete") and m.__history__) else {}
    )
    form = await inputs(
        ctx,
        obj,
        names,
        readonly,
        save and active_model_form is None,
        widgets=v.form_overrides,
        readonly_fields=v.readonly_fields,
        multi_allowed=(mode == "create"),
    )
    groups: list[Any] = []
    for inline in v.inlines:
        children = getattr(obj, inline.relation)
        rows: list[Any] = []
        entries = [(f"{inline.relation}-{i}-", row) for i, row in enumerate(children)]
        if inline.dynamic and not readonly:
            child = getattr(m, inline.relation).property.mapper.class_
            if save:
                for key in ctx.form:
                    if key.startswith(inline.relation + "-new-") and key.endswith("-id"):
                        row = child()
                        children.append(row)
                        entries.append((key[:-2], row))
            else:
                entries.append((f"{inline.relation}-new-__index__-", child()))
        for prefix, row in entries:
            if save and ctx.form.getlist(prefix + "id") != [str(value(row, "id"))]:
                raise HTTPException(422, gettext_noop("Invalid item"))
            if save and inline.dynamic and ctx.text(prefix + "delete"):
                children.remove(row)
                continue
            rows.append(
                (
                    row,
                    prefix,
                    await inputs(
                        ctx,
                        row,
                        inline.fields,
                        readonly,
                        save,
                        prefix,
                        inline.widgets,
                        obj,
                        inline.readonly_fields,
                    ),
                )
            )
        if save and any(
            key.startswith(inline.relation + "-")
            and not any(key.startswith(prefix) for prefix, _ in entries)
            for key in ctx.form
        ):
            raise HTTPException(422, gettext_noop("Invalid item"))
        groups.append((inline, rows))

    if post:
        service = get_service(m, ctx=ctx)
        objs = _fanout_create_objects(m, obj, form) if mode == "create" else [obj]
        if mode == "delete":
            await service.delete(
                obj,
                ctx=ctx,
                soft=use_soft_delete,
                attachment_policy=getattr(v, "attachment_policy", "purge"),
                comment_policy=getattr(v, "comment_policy", "keep"),
                history_policy=getattr(v, "history_policy", "keep"),
            )
            await ctx.db.flush()
        else:
            payload = active_model_form.writable_data() if active_model_form else {}
            for item in objs:
                ctx.obj = item
                if mode == "create":
                    await service.before_create(item, payload)
                    if isinstance(item, Stamped):
                        if not ctx.user.id:
                            raise HTTPException(403)
                        item.created_by_id = ctx.user.id
                    ctx.add(item)
                elif mode == "update":
                    await service.before_update(item, payload)
                await call(getattr(view, "clean", None), ctx, item)
            await ctx.db.flush()
            if save:
                for row, controls in [
                    (obj, form),
                    *((r, controls) for _, rows in groups for r, _, controls in rows),
                ]:
                    for control in controls:
                        if control.get("pending"):
                            key = control["key"]
                            await ctx.db.refresh(row, [key])
                            await files(ctx, obj, row, key, control["name"], True)
            if isinstance(button, ui.Save):
                for item in objs:
                    if button.when and not await button.when.check(ctx, m, item.id):
                        raise HTTPException(
                            422,
                            ctx.locale.gettext(
                                getattr(button, "message", gettext_noop("Condition not met"))
                            ),
                        )
                if mode == "create":
                    ctx.queryset = ctx.queryset.where(m.id.in_([item.id for item in objs]))
                await call(button.onclick, ctx, ctx.queryset)
            for item in objs:
                ctx.obj = item
                if m.__history__:
                    await record_history(
                        ctx,
                        item,
                        mode,
                        old_values={} if mode == "create" else old_snap,
                        new_values=snapshot_model(item),
                    )
                await (
                    service.after_create(item) if mode == "create" else service.after_update(item)
                )
            await ctx.db.flush()
            if save:
                pks = [encode_pk(item) for item in objs]
                cond = or_(*(pk_condition(m, p) for p in pks))
                visible_rows = list(await ctx.db.scalars(ctx.q(m).where(cond)))
                if {encode_pk(r) for r in visible_rows} != set(pks):
                    raise HTTPException(403)

        last_obj = objs[-1]
        if form_valid_hook := getattr(view, "form_valid", None):
            custom_resp = await call(form_valid_hook, ctx, last_obj)
            if isinstance(custom_resp, Response):
                return custom_resp

        destination = button.destination if isinstance(button, ui.Save) else ""
        next_url = next_list = None
        last_pk = encode_pk(last_obj)
        if destination in ("create", "update") and not (destination == "update" and len(objs) > 1):
            if (
                ctx.spec.perm is not None
                and (dest := related_route(ctx, m, destination))
                and ctx.has_perm(dest.perm)
            ):
                params = {"id": last_pk} if destination == "update" else {}
                next_url = ctx.url(dest.name, **params)
            elif isinstance(button, ui.Save) and mode == "update" and destination == "update":
                next_url = ctx.url(ctx.spec.name, id=last_pk)
        elif isinstance(button, ui.Save) and mode == "update" and destination == "next":
            next_list = link(ctx, m, "grid")
        if ctx.fragment or (ctx.hx and next_list):
            ctx.emit("obox:saved", id=last_pk, next_url=next_url, next_list=next_list)
            return HTMLResponse("", 204)
        if next_url:
            return redirect(ctx, next_url)
        if ctx.spec.perm is None:
            return HTMLResponse(ctx.locale.gettext(gettext_noop("Thank you")))
        custom_success = (
            await call(getattr(view, "get_success_url", None), ctx, last_obj)
            if mode in ("create", "update")
            else None
        )
        target = custom_success or link(ctx, m, "grid")
        return (
            redirect(ctx, target)
            if target
            else HTMLResponse(ctx.locale.gettext(gettext_noop("Saved")))
        )

    if "_options" in ctx.params and not post:
        if "matches" not in ctx.memo:
            raise HTTPException(404)
        return JSONResponse(ctx.memo["matches"])

    controls = [*form, *(f for _, rows in groups for _, _, row_fields in rows for f in row_fields)]
    await foreign_labels(
        ctx,
        [
            (f["column"], f, "label_value" if f["kind"] == "autocomplete" else "val", f["val"])
            for f in controls
            if "column" in f and (f["readonly"] or f["kind"] == "autocomplete")
        ],
    )
    record_form = RecordForm(form)
    rendered_sections = [
        {
            "title": title,
            "description": description,
            "rows": [[record_form[k] for k in row] for row in section_rows],
        }
        for title, description, section_rows in (sections or ())
    ]

    history_entries: list[Any] = []
    comments_list: list[Any] = []
    custom_panels: list[dict[str, Any]] = []
    if mode == "detail" and pk is not None:
        obj_id = encode_pk(obj)
        if m.__history__:
            history_entries = await get_history(ctx.db, m, obj_id)
        if m.__comments__:
            comments_list = await list_comments(ctx.db, m, obj_id)
        if isinstance(view, DetailView):
            custom_panels = [
                {"key": pkey, "title": ptitle, "content": await call(pfn, ctx, obj)}
                for pkey, ptitle, pfn in view.panels
            ]

    obj_ctx_name = await call(view.get_context_object_name, obj)
    extra_obj = {obj_ctx_name: obj} if obj_ctx_name else {}

    return await render(
        ctx,
        "record.html",
        obj=obj,
        form=record_form,
        field_sections=rendered_sections,
        groups=groups,
        readonly=readonly,
        can_update=can_update,
        can_delete=can_delete,
        version_value=getattr(obj, "version", None) if isinstance(obj, VersionMixin) else None,
        protected_impacts=protected_impacts,
        affected_impacts=affected_impacts,
        use_soft_delete=use_soft_delete,
        history_entries=history_entries,
        comments_list=comments_list,
        custom_panels=custom_panels,
        show_history=mode == "detail" and bool(m.__history__),
        show_comments=mode == "detail" and bool(m.__comments__),
        print_mode=ctx.params.get("print") == "1",
        print_enabled=bool(getattr(v, "print_enabled", False)) if mode == "detail" else False,
        record_list=link(ctx, m, "grid") if mode in ("detail", "update") else None,
        mode=mode,
        **extra_obj,
    )
