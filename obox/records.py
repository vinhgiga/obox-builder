from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import Context
    from .db import Model
import enum
import json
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
from .query import coerce, field, loaders
from .screens import fields, link, render, value
from .uploads import files, is_attachment, purge
from .web import redirect


async def inputs(
    ctx: Context,
    obj: Model,
    names: Sequence[str],
    readonly: bool,
    save: bool,
    prefix: str = "",
    widgets: dict[str, Any] | None = None,
    root: Any = None,
):
    result: list[dict[str, Any]] = []
    m = type(obj)
    for key in names:
        name = prefix + key
        if is_attachment(m, key):
            root = root or obj
            result.append(
                {
                    "key": key,
                    "name": name,
                    "kind": "files",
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
        widget = (widgets or {}).get(key)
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
                "option_colors": getattr(widget, "option_colors", {}),
                "val": initial,
                "readonly": locked,
                "required": not c.nullable and c.default is None and typ is not bool,
            }
        )
    return result


async def record(ctx: Context):
    from .views import CrudView

    v = ctx.spec.view
    m = v.model
    mode = ctx.spec.action
    post = ctx.request.method == "POST"
    pk = ctx.request.path_params.get("id")
    actions = (
        []
        if issubclass(v, CrudView)
        else [
            a for a in getattr(v, "actions", []) if ctx.has_perm(getattr(a, "perm", ctx.spec.perm))
        ]
    )
    intent = ctx.request.path_params.get("action") or ctx.text("intent")
    action = next((a for a in actions if isinstance(a, ui.Action) and a.name == intent), None)
    if intent and not action:
        raise HTTPException(403)
    lock = getattr(getattr(m, "_policy", None), "lock_when", None)
    locked = False
    obj = m()
    if pk is not None:
        stmt = (
            ctx.q(m)
            .where(m.id == pk)
            .options(*loaders(m, [*v.readonly_fields, *getattr(v, "display_fields", ())]))
        )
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
        obj = await ctx.db.scalar(stmt)
        if not obj:
            raise HTTPException(404)
        locked = bool(lock and await lock.check(ctx, m, pk))
        if post and not (action and action.mode == "patch"):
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
    if action and action.mode == "patch":
        if locked:
            raise HTTPException(409)
        patch = await call(action.handler, ctx, obj)
        await ctx.db.rollback()
        ctx.events.clear()
        return HTMLResponse("", headers={"HX-Trigger": json.dumps({"obox:patch": patch})})
    readonly = locked or mode in ("read", "delete")
    save = post and not readonly and (not action or action.save_first)
    destinations: dict[str, str] = {}
    if issubclass(v, CrudView) and v.save_options and ctx.spec.perm and not readonly:
        for destination in ("create", "update"):
            spec = ctx.reg.find(m, destination)
            if spec and spec.view is v and ctx.has_perm(spec.perm):
                destinations[destination] = spec.name
    names = (
        v.fields
        if v.fields is not None
        else [
            k
            for k in fields(m)
            if k != "id"
            and k not in v.readonly_fields
            and not inspect(m).columns[k].info.get("readonly")
        ]
    )
    form = await inputs(ctx, obj, names, readonly, save, widgets=v.form_overrides)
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
        if action:
            if action.when and not await action.when.check(ctx, m, obj.id):
                raise HTTPException(
                    422,
                    ctx.locale.gettext(
                        getattr(action, "message", gettext_noop("Condition not met"))
                    ),
                )
            await call(action.handler, ctx, obj)
        await call(getattr(v, "after_" + mode, None), ctx, obj)
        await ctx.db.flush()

        destination = ctx.text("_save")
        next_url = None
        if destination in destinations:
            params = {"id": obj.id} if destination == "update" else {}
            next_url = ctx.url(destinations[destination], **params)
        if ctx.fragment:
            ctx.emit("obox:saved", id=obj.id, next_url=next_url)
            return HTMLResponse("", 204)
        if next_url:
            return redirect(ctx, next_url)
        if ctx.spec.perm is None:
            return HTMLResponse(ctx.locale.gettext(gettext_noop("Thank you")))
        target = link(ctx, m, "list")
        return redirect(ctx, target) if target else HTMLResponse(
            ctx.locale.gettext(gettext_noop("Saved"))
        )
    visible = [a for a in actions if not getattr(a, "when", None) or await a.when.check(ctx, m, pk)]
    extra: dict[str, Any] = await call(getattr(v, "context", None), ctx, obj) or {}
    return render(
        ctx,
        "record.html",
        obj=obj,
        form=form,
        groups=groups,
        readonly=readonly,
        locked=locked,
        actions=visible,
        destinations=destinations,
        mode=mode,
        buttons=ui,
        **extra,
    )
