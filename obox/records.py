from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import Context
    from .db import Model
import enum
from datetime import date, datetime
from decimal import Decimal

from fastapi import HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy import Text, inspect, update
from sqlalchemy.orm import selectinload

from . import ui
from .core import call
from .db import Stamped
from .i18n import gettext_noop
from .query import coerce, field, loaders, path
from .screens import fields, link, render, value
from .uploads import files, is_attachment, purge
from .web import redirect


class RecordForm:
    def __init__(self, controls: list[dict[str, Any]]):
        self._fields = {f["name"]: f for f in controls}

    def __iter__(self):
        return iter(self._fields.values())

    def __getitem__(self, name: str):
        return self._fields[name]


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
):
    result: list[dict[str, Any]] = []
    m = type(obj)
    for key in names:
        name = prefix + key
        widget = (widgets or {}).get(key)
        if key in readonly_fields:
            label = ctx.spec.view.labels.get(key) or path(m, key)[1].info.get("label") or key
            result.append(
                {
                    "key": label,
                    "name": name,
                    "kind": "text",
                    "val": value(obj, key),
                    "widget": widget,
                    "option_colors": getattr(widget, "option_colors", {}),
                    "readonly": True,
                    "required": False,
                }
            )
            continue
        if is_attachment(m, key):
            root = root or obj
            result.append(
                {
                    "key": key,
                    "name": name,
                    "kind": "files",
                    "widget": widget or ui.Attachments,
                    "files": []
                    if inspect(obj).transient
                    else await files(ctx, root, obj, key, name, save),
                    "readonly": readonly,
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
        options = []
        locked = readonly or c.primary_key or c.info.get("readonly")
        if c.foreign_keys and not locked:
            target = ctx.database.models[next(iter(c.foreign_keys)).column.table.name]
            if getattr(ctx.spec.view, "options_perm", None) == "strict":
                spec = ctx.reg.find(target, "list")
                if not spec:
                    raise HTTPException(403)
                ctx.require(spec.perm)
            options = [
                (str(x.id), str(x)) for x in await ctx.db.scalars(ctx.q(target).order_by(target.id))
            ]
        elif issubclass(typ, enum.Enum):
            options = [(e.value, e.value) for e in typ]
        elif c.info.get("choices"):
            options = [(str(x), str(x)) for x in c.info["choices"]]
        widget_type = widget if isinstance(widget, type) else type(widget)
        if options or c.foreign_keys:
            kind = "radio" if issubclass(widget_type, ui.SegmentedControl) else "select"
        if isinstance(widget, ui.Textarea) or isinstance(c.type, Text):
            kind = "textarea"
        initial = value(obj, key)
        if inspect(obj).transient:
            default = getattr(c.default, "arg", None) if c.default else initial
            initial = ctx.params.get(
                "initial." + key, default if not callable(default) else initial
            )
        if save and not locked:
            raw = ctx.text(name)
            if not raw and c.default and inspect(obj).transient and typ is not bool:
                continue
            default = getattr(c.default, "arg", None)
            if not raw and default is not None and not inspect(obj).transient and typ is not bool:
                if callable(default):
                    continue
                raw = str(default)
            label = c.info.get("label") or key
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
                setattr(obj, key, coerce(attr, raw, ctx) if raw else default)
            except ValueError as exc:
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
        result.append(
            {
                "key": c.info.get("label") or key,
                "name": name,
                "kind": kind,
                "options": options,
                "widget": widget,
                "option_colors": getattr(widget, "option_colors", {}),
                "val": initial,
                "readonly": locked,
                "required": not c.nullable and c.default is None and typ is not bool,
            }
        )
    return result


async def record(ctx: Context):
    from .components import partial, permitted
    from .views import CrudView

    v = ctx.spec.view
    m = v.model
    mode = ctx.spec.action
    post = ctx.request.method == "POST" and "component" not in ctx.request.path_params
    pk = ctx.request.path_params.get("id")
    nodes = ctx.reg.nodes[v]
    intent = ctx.text("intent") if post else ""
    button = nodes.get(intent)
    if intent and (
        mode not in ("create", "update")
        or not isinstance(button, ui.Save)
        or not permitted(ctx, button, nodes)
    ):
        raise HTTPException(403)
    lock = getattr(getattr(m, "_policy", None), "lock_when", None)
    locked = False
    obj: Model = m()
    if pk is not None:
        ctx.queryset = ctx.queryset.where(m.id == pk)
        stmt = ctx.queryset.options(*loaders(m, v.readonly_fields))
        for key in v.fields or ():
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
        locked = bool(lock and await lock.check(ctx, m, pk))
        if post:
            if locked:
                raise HTTPException(409)
            guard = update(m).where(m.id == pk, ctx.scope(m)).values(id=pk)
            if lock:
                guard = guard.where(~lock.sql(m, ctx))
            result = await ctx.db.scalar(
                guard.returning(m.id).execution_options(synchronize_session=False)
            )
            if result is None:
                raise HTTPException(409)
    ctx.obj, ctx.locked = obj, locked
    if "component" in ctx.request.path_params:
        return await partial(ctx)
    readonly = locked or mode in ("read", "delete")
    save = post and not readonly
    destinations: dict[str, str] = {}
    if issubclass(v, CrudView) and v.save_options and ctx.spec.perm and not readonly:
        for destination in ("create", "update"):
            spec = ctx.reg.find(m, destination)
            if spec and spec.view is v and ctx.has_perm(spec.perm):
                destinations[destination] = spec.name
    names = v.fields
    if names is None:
        names = [*v.readonly_fields]
        names.extend(
            k
            for k in fields(m)
            if k != "id"
            and k not in v.readonly_fields
            and not inspect(m).columns[k].info.get("readonly")
        )
    form = await inputs(
        ctx, obj, names, readonly, save, widgets=v.form_overrides, readonly_fields=v.readonly_fields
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
                        ctx, row, inline.fields, readonly, save, prefix, inline.widgets, obj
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
        await call(getattr(v, "before_" + mode, None), ctx, obj)
        if mode == "delete":
            await purge(ctx, obj)
            await ctx.db.delete(obj)
        else:
            if mode == "create":
                if isinstance(obj, Stamped):
                    if not ctx.user.id:
                        raise HTTPException(403)
                    obj.created_by_id = ctx.user.id
                ctx.add(obj)
            await call(getattr(v, "clean", None), ctx, obj)
        await ctx.db.flush()
        if mode == "create":
            for key in names:
                if is_attachment(m, key):
                    await ctx.db.refresh(obj, [key])
                    await files(ctx, obj, obj, key, key, True)
        if isinstance(button, ui.Save):
            if button.when and not await button.when.check(ctx, m, obj.id):
                raise HTTPException(
                    422,
                    ctx.locale.gettext(
                        getattr(button, "message", gettext_noop("Condition not met"))
                    ),
                )
            if mode == "create":
                ctx.queryset = ctx.queryset.where(m.id == obj.id)
            await call(button.onclick, ctx, ctx.queryset)
        await call(getattr(v, "after_" + mode, None), ctx, obj)
        await ctx.db.flush()

        destination = button.destination if isinstance(button, ui.Save) else ctx.text("_save")
        next_url = next_list = None
        if destination in destinations:
            params = {"id": obj.id} if destination == "update" else {}
            next_url = ctx.url(destinations[destination], **params)
        elif isinstance(button, ui.Save) and mode == "update":
            if destination == "update":
                next_url = ctx.url(ctx.spec.name, id=obj.id)
            elif destination == "next":
                next_list = link(ctx, m, "list")
        if ctx.fragment or (ctx.hx and next_list):
            ctx.emit("obox:saved", id=obj.id, next_url=next_url, next_list=next_list)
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
    return await render(
        ctx,
        "record.html",
        obj=obj,
        form=RecordForm(form),
        groups=groups,
        readonly=readonly,
        locked=locked,
        destinations=destinations,
        delete_url=link(ctx, m, "delete", obj.id) if mode == "update" and not locked else None,
        record_list=link(ctx, m, "list") if mode in ("read", "update") else None,
        mode=mode,
    )
