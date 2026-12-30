from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import Context
    from .db import Model
import enum
import itertools
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from fastapi import HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import Text, inspect, update
from sqlalchemy.orm import selectinload

from . import ui
from .components import build_tree, tree_values
from .core import call
from .db import Choices, Stamped
from .i18n import gettext_noop
from .query import Query, coerce, field, field_label, loaders, path, where
from .screens import fields, foreign_labels, link, related_route, render, value
from .uploads import files, is_attachment, purge
from .views import CreateView, DeleteView, DetailView, UpdateView, View, field_sections, uses_layout
from .web import redirect


class RecordForm:
    def __init__(self, controls: list[dict[str, Any]]):
        self._fields = {f["name"]: f for f in controls}

    def __iter__(self):
        return iter(self._fields.values())

    def __getitem__(self, name: str):
        return self._fields[name]


def _raw_value(obj: Any, dotted: str) -> Any:
    for part in dotted.split("."):
        if obj is None:
            return None
        obj = getattr(obj, part)
    return obj


def _label_text(raw: Any) -> str:
    if raw is None:
        return ""
    return str(getattr(raw, "label", raw))


def _valid_int_id(raw: str) -> int | None:
    if not raw.isdecimal() or len(raw) > 10:
        return None
    parsed = int(raw)
    return parsed if parsed <= 2**31 - 1 else None


async def _fk_target_stmt(ctx: Context, column: Any, widget: Any):
    target = ctx.database.models[next(iter(column.foreign_keys)).column.table.name]
    if getattr(ctx.spec.view, "options_perm", None) == "strict":
        spec = ctx.reg.find(target, "list")
        if not spec:
            raise HTTPException(403)
        ctx.require(spec.perm)
    stmt = ctx.q(target)
    widget_where = getattr(widget, "where", None)
    if widget_where:
        condition = (
            await call(widget_where, ctx, stmt) if callable(widget_where) else widget_where
        )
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
                [(str(parsed), "")]
                if await ctx.db.scalar(stmt.where(target.id == parsed))
                else []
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
            await call(widget.nodes, ctx, ctx.queryset)
            if callable(widget.nodes)
            else widget.nodes
        ) or ()
        nodes = list(resolved)
        return [], nodes, tree_values(nodes)
    if column.foreign_keys:
        target, base_stmt = await _fk_target_stmt(ctx, column, widget)
        if save:
            parsed_ids: list[int] = []
            for raw in raw_values:
                parsed = _valid_int_id(raw)
                if parsed is None:
                    return [], [], set()
                parsed_ids.append(parsed)
            if not parsed_ids:
                return [], [], set()
            with ctx.db.no_autoflush:
                valid = set(
                    await ctx.db.scalars(
                        base_stmt.with_only_columns(target.id).where(target.id.in_(parsed_ids))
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


def _choice_meta(typ: Any) -> tuple[list[tuple[str, str]], dict[str, str], dict[str, str]]:
    if isinstance(typ, type) and issubclass(typ, Choices):
        opts = typ.options()
        return opts, dict(opts), dict(typ.colors())
    if isinstance(typ, type) and issubclass(typ, enum.Enum):
        opts = [(str(e.value), str(e.value)) for e in typ]
        return opts, {}, {}
    return [], {}, {}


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
):
    result: list[dict[str, Any]] = []
    m = type(obj)
    for key in names:
        name = prefix + key
        widget = (widgets or {}).get(key)
        if key in readonly_fields and not is_attachment(m, key):
            col_obj = path(m, key)[1]
            label = field_label(m, key, ctx.spec.view.labels)
            _, option_labels, default_colors = _choice_meta(col_obj.type.python_type)
            result.append(
                {
                    "key": label,
                    "name": name,
                    "kind": "text",
                    "val": value(obj, key),
                    "column": col_obj,
                    "widget": widget,
                    "option_colors": {**default_colors, **getattr(widget, "option_colors", {})},
                    "option_labels": option_labels,
                    "readonly": True,
                    "required": False,
                }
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
                    "pending": save and not obj.id and key not in readonly_fields,
                    "files": []
                    if not obj.id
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
        kind = {
            date: "date",
            datetime: "datetime-local",
            int: "number",
            float: "number",
            Decimal: "number",
            bool: "checkbox",
        }.get(typ, "text")
        options: list[tuple[str, str]] = []
        nodes: list[dict[str, Any]] = []
        enum_options, option_labels, default_colors = _choice_meta(typ)
        remote = False
        lookup = prefix.split("-", 1)[0] + "." + key if prefix else key
        locked = readonly or c.primary_key or c.info.get("readonly")
        if multi_allowed and not locked and isinstance(widget, ui.MultiSelect):
            kind = "tree" if isinstance(widget, ui.TreeSelect) else "multiple"
            initial_values: list[str] = (
                [v for v in ctx.params.getlist("initial." + key) if v] if not obj.id else []
            )
            multi_values: list[Any] = []
            if save:
                raw_list = list(
                    dict.fromkeys(
                        v for v in ctx.form.getlist(name) if isinstance(v, str) and v != ""
                    )
                )
                label = field_label(m, key, ctx.spec.view.labels)
                default = getattr(c.default, "arg", None)
                if not raw_list and not c.nullable and default is None:
                    raise HTTPException(
                        422,
                        {
                            "field": name,
                            "message": ctx.locale.gettext(
                                gettext_noop("{field} is required"),
                                field=ctx.locale.gettext(str(label)),
                            ),
                        },
                    )
                options, nodes, allowed = await multi_choices(
                    ctx, c, widget, enum_options, True, raw_list
                )
                if raw_list and any(raw not in allowed for raw in raw_list):
                    raise HTTPException(
                        422,
                        {
                            "field": name,
                            "message": ctx.locale.gettext(
                                gettext_noop("Invalid value for {field}"),
                                field=ctx.locale.gettext(key),
                            ),
                        },
                    )
                try:
                    multi_values = [coerce(attr, raw, ctx) for raw in raw_list]
                except (ValueError, OverflowError, InvalidOperation) as exc:
                    raise HTTPException(
                        422,
                        {
                            "field": name,
                            "message": ctx.locale.gettext(
                                gettext_noop("{field} is invalid"),
                                field=ctx.locale.gettext(str(label)),
                            ),
                        },
                    ) from exc
                setattr(obj, key, multi_values[0] if multi_values else default)
            else:
                options, nodes, _ = await multi_choices(ctx, c, widget, enum_options, False, [])
            result.append(
                {
                    "key": field_label(m, key, ctx.spec.view.labels),
                    "name": name,
                    "kind": kind,
                    "options": options,
                    "nodes": nodes,
                    "multi_values": multi_values,
                    "widget": widget,
                    "option_colors": {**default_colors, **getattr(widget, "option_colors", {})},
                    "option_labels": option_labels,
                    "val": initial_values,
                    "column": c,
                    "lookup": lookup,
                    "readonly": locked,
                    "required": not c.nullable and c.default is None and typ is not bool,
                }
            )
            continue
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
        if not obj.id:
            default = getattr(c.default, "arg", None) if c.default else initial
            initial = ctx.params.get(
                "initial." + key, default if not callable(default) else initial
            )
        if isinstance(initial, datetime) and not locked:
            initial = ctx.local(initial).strftime("%Y-%m-%d %H:%M")
        if save and not locked:
            raw = ctx.text(name)
            if not raw and c.default and not obj.id and typ is not bool:
                continue
            default = getattr(c.default, "arg", None)
            if not raw and default is not None and obj.id and typ is not bool:
                if callable(default):
                    continue
                raw = str(default)
            label = field_label(m, key, ctx.spec.view.labels)
            if not raw and not c.nullable and default is None and typ is not bool:
                raise HTTPException(
                    422,
                    {
                        "field": name,
                        "message": ctx.locale.gettext(
                            gettext_noop("{field} is required"),
                            field=ctx.locale.gettext(str(label)),
                        ),
                    },
                )
            if raw and kind in ("select", "radio") and raw not in dict(options):
                raise HTTPException(
                    422,
                    {
                        "field": name,
                        "message": ctx.locale.gettext(
                            gettext_noop("Invalid value for {field}"),
                            field=ctx.locale.gettext(key),
                        ),
                    },
                )
            if typ is bool:
                raw = raw or "0"
            if raw and (length := getattr(c.type, "length", None)) and len(raw) > length:
                raise HTTPException(422, {"field": name, "message": key})
            try:
                parsed = coerce(attr, raw, ctx) if raw else default
            except (ValueError, OverflowError, InvalidOperation) as exc:
                raise HTTPException(
                    422,
                    {
                        "field": name,
                        "message": ctx.locale.gettext(
                            gettext_noop("{field} is invalid"),
                            field=ctx.locale.gettext(str(label)),
                        ),
                    },
                ) from exc
            setattr(obj, key, parsed)
        result.append(
            {
                "key": field_label(m, key, ctx.spec.view.labels),
                "name": name,
                "kind": kind,
                "options": options,
                "widget": widget,
                "option_colors": {**default_colors, **getattr(widget, "option_colors", {})},
                "option_labels": option_labels,
                "val": initial,
                "column": c,
                "lookup": lookup,
                "readonly": locked,
                "required": not c.nullable and c.default is None and typ is not bool,
            }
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
    for comp in leaves:
        if isinstance(comp, ui.Save) and getattr(comp, "name", None) == intent:
            return comp
    return None


async def record(ctx: Context):
    from .components import partial, permitted

    v = ctx.spec.view
    view = ctx.view_instance(v)
    m = v.model
    mode = ctx.spec.action
    post = ctx.request.method == "POST" and "component" not in ctx.request.path_params
    pk = ctx.request.path_params.get("id")
    nodes = ctx.reg.nodes[v]
    intent = ctx.text("intent") if post else ""
    button = nodes.get(intent)
    if intent:
        if mode not in ("create", "update"):
            raise HTTPException(403)
        if button is not None:
            if not isinstance(button, ui.Save) or not permitted(ctx, button, nodes):
                raise HTTPException(403)
        elif not (v.bottom_toolbar and uses_layout(v.bottom_toolbar)):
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
    if pk is not None:
        if post:
            guard = update(m).where(m.id == pk, ctx.scope(m)).values(id=pk)
            result = await ctx.db.scalar(
                guard.returning(m.id).execution_options(synchronize_session=False)
            )
            if result is None:
                raise HTTPException(404)
        ctx.queryset = ctx.queryset.where(m.id == pk)
        stmt = ctx.queryset.options(*loaders(m, v.readonly_fields))
        for key in declared_names or ():
            if is_attachment(m, key):
                stmt = stmt.options(selectinload(getattr(m, key)))
        for inline in v.inlines:
            rel = getattr(m, inline.relation)
            if not rel.property.info.get("owned"):
                raise ValueError(inline.relation)
            stmt = stmt.options(
                selectinload(rel).options(
                    *loaders(rel.property.mapper.class_, inline.readonly_fields),
                    *(
                        selectinload(getattr(rel.property.mapper.class_, key))
                        for key in inline.fields
                        if is_attachment(rel.property.mapper.class_, key)
                    ),
                )
            )
        found: Model | None = await ctx.db.scalar(stmt)
        if found is None:
            raise HTTPException(404)
        obj = found
    ctx.obj = obj
    if intent and button is None:
        button = await _toolbar_save(ctx, v, intent)
        if button is None or not permitted(ctx, button, nodes):
            raise HTTPException(403)
    if pk is not None:
        if mode == "read" and isinstance(view, DetailView):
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
    readonly = (mode == "update" and not can_update) or mode in ("read", "delete")
    ctx.readonly = readonly
    ctx.can_delete = can_delete
    if "component" in ctx.request.path_params:
        return await partial(ctx)
    save = post and not readonly
    names = declared_names
    if names is None:
        names = [*v.readonly_fields]
        names.extend(
            k
            for k in fields(m)
            if k != "id"
            and k not in v.readonly_fields
            and not inspect(m).columns[k].info.get("readonly")
        )
        sections = [(None, "", [(k,) for k in names])]
    form = await inputs(
        ctx,
        obj,
        names,
        readonly,
        save,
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
        objs: list[Model] = [obj]
        if mode == "create":
            fanout = [
                (f["column"].key, f["multi_values"])
                for f in form
                if f.get("multi_values") and len(f["multi_values"]) > 1
            ]
            if fanout:
                base_keys = [
                    f["column"].key
                    for f in form
                    if "column" in f and not f["readonly"] and f["column"].key in obj.__dict__
                ]
                base_values = {k: getattr(obj, k) for k in base_keys}
                fan_keys = [k for k, _ in fanout]
                objs = []
                for idx, combo in enumerate(itertools.product(*(vals for _, vals in fanout))):
                    target_obj = obj if idx == 0 else m()
                    if idx > 0:
                        for k, val in base_values.items():
                            setattr(target_obj, k, val)
                    for k, val in zip(fan_keys, combo, strict=True):
                        setattr(target_obj, k, val)
                    objs.append(target_obj)
        if mode == "delete":
            await call(getattr(view, "before_" + mode, None), ctx, obj)
            await purge(ctx, obj)
            await ctx.db.delete(obj)
            await ctx.db.flush()
            await call(getattr(view, "after_" + mode, None), ctx, obj)
            await ctx.db.flush()
        else:
            for item in objs:
                ctx.obj = item
                await call(getattr(view, "before_" + mode, None), ctx, item)
                if mode == "create":
                    if isinstance(item, Stamped):
                        if not ctx.user.id:
                            raise HTTPException(403)
                        item.created_by_id = ctx.user.id
                    ctx.add(item)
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
                await call(getattr(view, "after_" + mode, None), ctx, item)
            await ctx.db.flush()

            if save:
                ids = [item.id for item in objs]
                visible_ids = set(
                    await ctx.db.scalars(ctx.q(m).with_only_columns(m.id).where(m.id.in_(ids)))
                )
                if visible_ids != set(ids):
                    raise HTTPException(403)

        last_obj = objs[-1]
        destination = button.destination if isinstance(button, ui.Save) else ""
        next_url = next_list = None
        if destination in ("create", "update") and not (destination == "update" and len(objs) > 1):
            if (
                ctx.spec.perm is not None
                and (dest := related_route(ctx, m, destination))
                and ctx.has_perm(dest.perm)
            ):
                params = {"id": last_obj.id} if destination == "update" else {}
                next_url = ctx.url(dest.name, **params)
            elif isinstance(button, ui.Save) and mode == "update" and destination == "update":
                next_url = ctx.url(ctx.spec.name, id=last_obj.id)
        elif isinstance(button, ui.Save) and mode == "update" and destination == "next":
            next_list = link(ctx, m, "list")
        if ctx.fragment or (ctx.hx and next_list):
            ctx.emit("obox:saved", id=last_obj.id, next_url=next_url, next_list=next_list)
            return HTMLResponse("", 204)
        if next_url:
            return redirect(ctx, next_url)
        if ctx.spec.perm is None:
            return HTMLResponse(ctx.locale.gettext(gettext_noop("Thank you")))
        target = link(ctx, m, "list")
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
        record_list=link(ctx, m, "list") if mode in ("read", "update") else None,
        mode=mode,
    )
