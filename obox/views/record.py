"""Record views (Detail, Create, Update, Delete) powered by ModelService and unified Field."""

from __future__ import annotations

import itertools
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import Text, inspect, update
from sqlalchemy.orm import selectinload
from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, JSONResponse, Response

from obox.data.codecs import decode_pk, encode_pk, pk_columns, pk_condition
from obox.data.filters import loaders
from obox.data.history import get_history
from obox.data.model import SoftDeleteMixin, VersionMixin, is_attachment
from obox.data.service import (
    Changeset,
    DeletePolicy,
    ProtectedDeleteError,
    collect_related,
    get_service,
)
from obox.forms.form import Field, FormError, ModelForm, ModelSource, fields_for
from obox.infra.i18n import gettext_noop
from obox.infra.runtime import ValidationError, call
from obox.ui import widgets as ui
from obox.ui.render import partial, permitted
from obox.ui.widgets import uses_layout
from obox.views.base import (
    CreateView,
    DeleteView,
    DetailView,
    UpdateView,
    View,
    field_sections,
    fields,
    foreign_labels,
    link,
    related_route,
    render,
    value,
)

if TYPE_CHECKING:
    from obox.core.context import Context
    from obox.data.model import Model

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


def _field_kind(f: Field, *, options: list[Any], remote: bool) -> str:
    if f.multiple:
        return "tree" if isinstance(f.widget, ui.TreeSelect) else "multiple"
    if remote:
        return "autocomplete"
    if options or isinstance(f.source, ModelSource):
        return "radio" if getattr(f.widget, "kind", None) == "radio" else "select"
    if isinstance(f.widget, ui.Textarea) or (
        f.column is not None and isinstance(f.column.type, Text)
    ):
        return "textarea"
    return _KIND_BY_TYPE.get(f.python_type, "text")


async def _parse_one(ctx: Context, f: Field, name: str, obj_pk: Any) -> tuple[bool, Any, list[Any]]:
    if f.multiple:
        raw_list = list(dict.fromkeys(f.extract_raw(ctx.form, name)))
        try:
            vals = await f.parse(raw_list, ctx)
        except FormError as exc:
            raise ValidationError(
                f"{f.name}: {ctx.locale.gettext(exc.message)}", field=name
            ) from exc
        return True, (vals[0] if vals else f.default), vals
    raw = f.extract_raw(ctx.form, name)
    if not raw and f.python_type is not bool:
        if f.column is not None and f.column.default and not obj_pk:
            return False, None, []
        if f.default is not None and obj_pk:
            if callable(f.default):
                return False, None, []
            raw = str(f.default)
    if f.python_type is bool:
        raw = raw or "0"
    try:
        parsed = await f.parse(raw, ctx)
    except FormError as exc:
        raise ValidationError(f"{f.name}: {ctx.locale.gettext(exc.message)}", field=name) from exc
    return True, (f.default if (parsed is None and not raw) else parsed), []


def _fields_map(
    ctx: Context,
    model: type[Model],
    names: Sequence[str],
    *,
    widgets: dict[str, Any] | None = None,
    readonly_fields: Sequence[str] = (),
    multi_allowed: bool = False,
) -> dict[str, Field]:
    return fields_for(
        model,
        names,
        widgets,
        readonly_fields=readonly_fields,
        strict_perm=getattr(ctx.spec.view, "options_perm", None) == "strict",
        multi_allowed=multi_allowed,
        labels=ctx.spec.view.labels,
    )


async def _parse_fields(
    ctx: Context,
    obj: Model,
    names: Sequence[str],
    *,
    prefix: str = "",
    widgets: dict[str, Any] | None = None,
    readonly_fields: Sequence[str] = (),
    multi_allowed: bool = False,
    mutate: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, list[Any]]]:
    obj_pk = getattr(obj, pk_columns(type(obj))[0].key, None)
    parsed_values: dict[str, Any] = {}
    pending_files: list[dict[str, Any]] = []
    fanout: dict[str, list[Any]] = {}
    for key, f in _fields_map(
        ctx,
        type(obj),
        names,
        widgets=widgets,
        readonly_fields=readonly_fields,
        multi_allowed=multi_allowed,
    ).items():
        name = prefix + key
        if f.is_file:
            if not f.readonly:
                pending_files.append({"key": key, "name": name, "had_pk": bool(obj_pk)})
        elif not f.readonly:
            has_val, val, multi_vals = await _parse_one(ctx, f, name, obj_pk)
            if has_val:
                if mutate:
                    setattr(obj, key, val)
                else:
                    parsed_values[key] = val
                if len(multi_vals) > 1:
                    fanout[key] = multi_vals
    return parsed_values, pending_files, fanout


async def _build_controls(
    ctx: Context,
    obj: Model,
    names: Sequence[str],
    *,
    readonly: bool,
    prefix: str = "",
    widgets: dict[str, Any] | None = None,
    root: Any = None,
    readonly_fields: Sequence[str] = (),
    multi_allowed: bool = False,
) -> list[dict[str, Any]]:
    obj_pk = getattr(obj, pk_columns(type(obj))[0].key, None)
    controls: list[dict[str, Any]] = []
    for key, f in _fields_map(
        ctx,
        type(obj),
        names,
        widgets=widgets,
        readonly_fields=readonly_fields,
        multi_allowed=multi_allowed,
    ).items():
        name, locked = prefix + key, readonly or f.readonly
        if f.is_file:
            controls.append(
                {
                    "key": key,
                    "name": name,
                    "kind": "files",
                    "required": False,
                    "widget": f.widget or ui.Attachments,
                    "files": []
                    if not obj_pk or ctx.reg.attachment_files_hook is None
                    else await ctx.reg.attachment_files_hook(
                        ctx, root or obj, obj, key, name, False
                    ),
                    "readonly": locked,
                }
            )
            continue
        lookup = prefix.split("-", 1)[0] + "." + key if prefix else key
        options: list[tuple[str, str]] = []
        nodes: list[dict[str, Any]] = []
        remote = False
        if f.source is not None and not locked:
            options, nodes, remote = await f.source.options(ctx)
            if remote and ctx.params.get("_options") == lookup and "matches" not in ctx.memo:
                ctx.memo["matches"], _, _ = await f.source.options(
                    ctx, term=ctx.params.get("q", "").strip()
                )
        if f.multiple and not locked:
            initial: Any = (
                [v for v in ctx.params.getlist("initial." + key) if v] if not obj_pk else []
            )
        else:
            initial = value(obj, key)
            if not obj_pk:
                initial = ctx.params.get(
                    "initial." + key, f.default if not callable(f.default) else initial
                )
            if isinstance(initial, datetime) and not locked:
                initial = ctx.local(initial).strftime("%Y-%m-%d %H:%M")
        controls.append(
            {
                "key": f.label or key,
                "name": name,
                "kind": _field_kind(f, options=options, remote=remote) if not locked else "text",
                "val": initial,
                "column": f.column,
                "widget": f.widget,
                "option_colors": {
                    **(f.source.colors() if f.source else {}),
                    **getattr(f.widget, "option_colors", {}),
                },
                "option_labels": f.source.labels() if f.source else {},
                "help_text": f.help_text,
                "readonly": locked,
                "required": False if locked else f.required,
                "options": options,
                "nodes": nodes,
                "lookup": lookup,
            }
        )
    return controls


class _RecordPage:
    """Per-request state for Detail/Create/Update/Delete views."""

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.v: type[View] = ctx.spec.view
        self.mode: str = ctx.spec.action
        self.view: Any = ctx.view_instance(self.v)
        self.m: type[Model] = self.v.model
        self.post = ctx.request.method == "POST" and "component" not in ctx.request.path_params
        self.pk = ctx.request.path_params.get("id")
        self.sections = field_sections(self.v)
        self.declared = (
            [k for _, _, rows in self.sections for r in rows for k in r]
            if self.sections is not None
            else None
        )
        self.restore = (
            self.post
            and self.mode == "delete"
            and (ctx.params.get("restore") == "1" or ctx.text("_restore") == "1")
        )
        self.obj: Model = self.m()
        self.button: ui.Save | None = None
        self.can_update = self.can_delete = True
        self.readonly = False
        self.use_soft = False
        self.protected: list[Any] = []
        self.affected: list[Any] = []

    async def _resolve_button(self) -> ui.Save | None:

        intent = self.ctx.text("intent")
        if not intent:
            return None
        nodes = self.ctx.reg.nodes[self.v]
        btn = nodes.get(intent)
        if btn is None and self.v.bottom_toolbar and uses_layout(self.v.bottom_toolbar):
            tree = await call(self.ctx.view_instance(self.v.bottom_toolbar).layout, self.ctx)
            leaves = (
                [tree]
                if isinstance(tree, ui.Component)
                else (list(tree.iter_components()) if isinstance(tree, ui.LayoutNode) else [])
            )
            btn = next(
                (
                    c
                    for c in leaves
                    if isinstance(c, ui.Save) and getattr(c, "name", None) == intent
                ),
                None,
            )
        if (
            not isinstance(btn, ui.Save)
            or not permitted(self.ctx, btn, nodes)
            or (btn.destination == "next" and self.mode != "update")
        ):
            raise HTTPException(403)
        return btn

    async def _load_obj(self) -> Model:
        try:
            pk_vals, pk_cond = decode_pk(self.m, self.pk), pk_condition(self.m, self.pk)
        except (ValueError, TypeError) as exc:
            raise HTTPException(404) from exc
        pk_cols = pk_columns(self.m)
        if self.post and not self.restore:
            guard = (
                update(self.m)
                .where(pk_cond, self.ctx.scope(self.m))
                .values(**dict(zip((c.key for c in pk_cols), pk_vals, strict=True)))
            )
            if (
                await self.ctx.db.scalar(
                    guard.returning(pk_cols[0]).execution_options(synchronize_session=False)
                )
                is None
            ):
                raise HTTPException(404)
        if self.restore and issubclass(self.m, SoftDeleteMixin):
            found = await get_service(self.m, ctx=self.ctx).get(
                self.pk, ctx=self.ctx, include_deleted=True
            )
        else:
            self.ctx.queryset = self.ctx.queryset.where(pk_cond)
            stmt = self.ctx.queryset.options(
                *loaders(self.m, self.v.readonly_fields),
                *(
                    selectinload(getattr(self.m, k))
                    for k in (self.declared or ())
                    if is_attachment(self.m, k)
                ),
            )
            for inline in self.v.inlines:
                rel = getattr(self.m, inline.relation)
                if not rel.property.info.get("owned"):
                    raise ValueError(inline.relation)
                child = rel.property.mapper.class_
                stmt = stmt.options(
                    selectinload(rel).options(
                        *loaders(child, inline.readonly_fields),
                        *(
                            selectinload(getattr(child, k))
                            for k in inline.fields
                            if is_attachment(child, k)
                        ),
                    )
                )
            found = await self.ctx.db.scalar(stmt)
        if found is None:
            raise HTTPException(404)
        return found

    async def _check_access(self) -> None:
        if self.mode == "detail" and isinstance(self.view, DetailView):
            if not await call(self.view.can_read, self.ctx, self.obj):
                raise HTTPException(403)
        elif self.mode == "update" and isinstance(self.view, UpdateView):
            self.can_update = bool(await call(self.view.can_update, self.ctx, self.obj))
            if self.post and not self.can_update:
                raise HTTPException(409)
        elif self.mode == "delete" and isinstance(self.view, DeleteView):
            self.can_delete = bool(await call(self.view.can_delete, self.ctx, self.obj))
            if self.post and not self.can_delete:
                raise HTTPException(409)

    async def _check_delete(self) -> None:
        if self.mode != "delete" or self.pk is None:
            return
        soft_opt = getattr(self.v, "soft_delete", None)
        self.use_soft = (
            isinstance(self.obj, SoftDeleteMixin)
            if soft_opt is None
            else (bool(soft_opt) and isinstance(self.obj, SoftDeleteMixin))
        )
        if self.use_soft:
            return
        self.protected, self.affected = await collect_related(
            self.ctx.db, self.obj, self.ctx.database.models.values()
        )
        if self.protected:
            self.can_delete = self.ctx.can_delete = False
            if self.post:
                raise ProtectedDeleteError(
                    self.ctx.locale.gettext(
                        "Cannot delete this record because protected related records exist."
                    ),
                    protected=self.protected,
                )

    def _resolve_names(self, failed: ModelForm | None) -> tuple[list[str], Any]:
        if self.declared is not None:
            return self.declared, self.sections
        if failed is not None:
            names = list(failed.form_fields.keys())
        elif (
            self.v.form_class
            and issubclass(self.v.form_class, ModelForm)
            and self.v.form_class.fields
        ):
            names = list(self.v.form_class.fields)
        else:
            names = [
                *self.v.readonly_fields,
                *(
                    k
                    for k in fields(self.m)
                    if k != "id"
                    and k not in self.v.readonly_fields
                    and not inspect(self.m).columns[k].info.get("readonly")
                ),
            ]
        return names, [(None, "", [(k,) for k in names])]

    async def _parse_inlines(self, target: Model) -> list[tuple[Model, list[dict[str, Any]]]]:
        pending: list[tuple[Model, list[dict[str, Any]]]] = []
        for inline in self.v.inlines:
            children = getattr(target, inline.relation)
            entries = [(f"{inline.relation}-{i}-", row) for i, row in enumerate(children)]
            if inline.dynamic:
                child = getattr(self.m, inline.relation).property.mapper.class_
                for key in self.ctx.form:
                    if key.startswith(inline.relation + "-new-") and key.endswith("-id"):
                        row = child()
                        children.append(row)
                        entries.append((key[:-2], row))
            for prefix, row in entries:
                if self.ctx.form.getlist(prefix + "id") != [str(value(row, "id"))]:
                    raise HTTPException(422, gettext_noop("Invalid item"))
                if inline.dynamic and self.ctx.text(prefix + "delete"):
                    children.remove(row)
                    continue
                _, row_files, _ = await _parse_fields(
                    self.ctx,
                    row,
                    inline.fields,
                    prefix=prefix,
                    widgets=inline.widgets,
                    readonly_fields=inline.readonly_fields,
                    mutate=True,
                )
                if row_files:
                    pending.append((row, row_files))
            if any(
                key.startswith(inline.relation + "-")
                and not any(key.startswith(p) for p, _ in entries)
                for key in self.ctx.form
            ):
                raise HTTPException(422, gettext_noop("Invalid item"))
        return pending

    async def _write(self, names: Sequence[str], active_mf: ModelForm | None) -> list[Model]:
        service = get_service(self.m, ctx=self.ctx)
        if active_mf is not None:
            parsed_values, main_files, fanout = dict(active_mf.writable_data()), [], {}
        else:
            parsed_values, main_files, fanout = await _parse_fields(
                self.ctx,
                self.obj,
                names,
                widgets=self.v.form_overrides,
                readonly_fields=self.v.readonly_fields,
                multi_allowed=(self.mode == "create"),
            )
        inline_files: list[tuple[Model, list[dict[str, Any]]]] = []

        async def apply_inlines(target: Model) -> None:
            inline_files.extend(await self._parse_inlines(target))

        async def store_files(target: Model) -> None:
            if self.ctx.reg.attachment_files_hook is None:
                return
            for row, ctrls in [(target, main_files), *inline_files]:
                for ctrl in ctrls:
                    if not ctrl["had_pk"]:
                        await self.ctx.db.refresh(row, [ctrl["key"]])
                    await self.ctx.reg.attachment_files_hook(
                        self.ctx, target, row, ctrl["key"], ctrl["name"], True
                    )

        view_clean = getattr(self.view, "clean", None)
        clean_fn: Callable[[Model], Awaitable[None]] | None = (
            (lambda t: call(view_clean, self.ctx, t)) if view_clean else None
        )
        then_fn = self._button_callback()
        if self.mode == "update":
            cs = Changeset(
                parsed_values,
                apply_inlines=apply_inlines if self.v.inlines else None,
                clean=clean_fn,
                store_files=store_files,
            )
            await service.update(
                self.obj, cs, ctx=self.ctx, expected_version=self._version(), then=then_fn
            )
            return [self.obj]
        keys = list(fanout)
        payloads = (
            [
                {**parsed_values, **dict(zip(keys, combo, strict=True))}
                for combo in itertools.product(*(fanout[k] for k in keys))
            ]
            if fanout
            else [parsed_values]
        )
        objs: list[Model] = []
        for idx, payload in enumerate(payloads):
            cs = Changeset(
                payload,
                apply_inlines=apply_inlines if (idx == 0 and self.v.inlines) else None,
                clean=clean_fn,
                store_files=store_files if idx == 0 else None,
            )
            objs.append(
                await service.create(
                    cs, ctx=self.ctx, obj=self.obj if idx == 0 else None, then=then_fn
                )
            )
        return objs

    def _version(self) -> int | None:
        if (
            self.mode != "update"
            or not isinstance(self.obj, VersionMixin)
            or not (raw := self.ctx.text("_version"))
        ):
            return None
        try:
            return int(raw)
        except ValueError as exc:
            raise HTTPException(422, gettext_noop("Invalid version")) from exc

    def _button_callback(self) -> Callable[[Model], Awaitable[None]] | None:
        btn = self.button
        if not isinstance(btn, ui.Save):
            return None

        async def run_button(item: Model) -> None:
            if btn.when and not await btn.when.check(self.ctx, self.m, item.id):
                raise HTTPException(
                    422,
                    self.ctx.locale.gettext(
                        getattr(btn, "message", gettext_noop("Condition not met"))
                    ),
                )
            if self.mode == "create":
                self.ctx.queryset = self.ctx.queryset.where(self.m.id == item.id)
            await call(btn.onclick, self.ctx, self.ctx.queryset)

        return run_button

    async def _post_response(self, objs: list[Model]) -> Response:
        last_obj, last_pk = objs[-1], encode_pk(objs[-1])
        if (hook := getattr(self.view, "form_valid", None)) and isinstance(
            custom := await call(hook, self.ctx, last_obj), Response
        ):
            return custom
        dest = self.button.destination if isinstance(self.button, ui.Save) else ""
        next_url = next_list = None
        if dest in ("create", "update") and not (dest == "update" and len(objs) > 1):
            if (
                self.ctx.spec.perm is not None
                and (r := related_route(self.ctx, self.m, dest))
                and self.ctx.has_perm(r.perm)
            ):
                next_url = self.ctx.url(r.name, **({"id": last_pk} if dest == "update" else {}))
            elif isinstance(self.button, ui.Save) and self.mode == "update" and dest == "update":
                next_url = self.ctx.url(self.ctx.spec.name, id=last_pk)
        elif isinstance(self.button, ui.Save) and self.mode == "update" and dest == "next":
            next_list = link(self.ctx, self.m, "grid")
        if self.ctx.fragment or (self.ctx.hx and next_list):
            self.ctx.emit("obox:saved", id=last_pk, next_url=next_url, next_list=next_list)
            return HTMLResponse("", 204)
        if next_url:
            return self.ctx.redirect(next_url)
        if self.ctx.spec.perm is None:
            return HTMLResponse(self.ctx.locale.gettext(gettext_noop("Thank you")))
        target = (
            await call(getattr(self.view, "get_success_url", None), self.ctx, last_obj)
            if self.mode in ("create", "update")
            else None
        ) or link(self.ctx, self.m, "grid")
        return (
            self.ctx.redirect(target)
            if target
            else HTMLResponse(self.ctx.locale.gettext(gettext_noop("Saved")))
        )

    async def _build_inline_groups(self) -> list[Any]:
        groups: list[Any] = []
        for inline in self.v.inlines:
            entries = [
                (f"{inline.relation}-{i}-", r)
                for i, r in enumerate(getattr(self.obj, inline.relation))
            ]
            if inline.dynamic and not self.readonly:
                entries.append(
                    (
                        f"{inline.relation}-new-__index__-",
                        getattr(self.m, inline.relation).property.mapper.class_(),
                    )
                )
            rows = [
                (
                    r,
                    p,
                    await _build_controls(
                        self.ctx,
                        r,
                        inline.fields,
                        readonly=self.readonly,
                        prefix=p,
                        widgets=inline.widgets,
                        root=self.obj,
                        readonly_fields=inline.readonly_fields,
                    ),
                )
                for p, r in entries
            ]
            groups.append((inline, rows))
        return groups

    async def _render(
        self, names: Sequence[str], sections: Any, failed: ModelForm | None
    ) -> Response:
        form = await _build_controls(
            self.ctx,
            self.obj,
            names,
            readonly=self.readonly,
            widgets=self.v.form_overrides,
            readonly_fields=self.v.readonly_fields,
            multi_allowed=(self.mode == "create"),
        )
        groups = await self._build_inline_groups()
        if "_options" in self.ctx.params:
            if "matches" not in self.ctx.memo:
                raise HTTPException(404)
            return JSONResponse(self.ctx.memo["matches"])
        if failed is not None:
            for ctrl in form:
                if ctrl["name"] in failed.bound_data:
                    ctrl["val"] = failed.bound_data[ctrl["name"]]
                if ctrl["name"] in failed.errors:
                    ctrl["errors"] = failed.errors[ctrl["name"]]
        controls = [*form, *(f for _, rows in groups for _, _, rf in rows for f in rf)]
        await foreign_labels(
            self.ctx,
            [
                (f["column"], f, "label_value" if f["kind"] == "autocomplete" else "val", f["val"])
                for f in controls
                if f.get("column") is not None and (f["readonly"] or f["kind"] == "autocomplete")
            ],
        )
        rform = RecordForm(form)
        rendered_sections = [
            {"title": t, "description": d, "rows": [[rform[k] for k in r] for r in rows]}
            for t, d, rows in (sections or ())
        ]
        hist, comms, panels = await self._detail_extras()
        obj_ctx_name = await call(self.view.get_context_object_name, self.obj)
        extra: dict[str, Any] = {obj_ctx_name: self.obj} if obj_ctx_name else {}
        if failed is not None:
            extra["form_errors"], extra["non_field_errors"] = failed.errors, failed.non_field_errors
        resp = await render(
            self.ctx,
            "record.html",
            obj=self.obj,
            form=rform,
            field_sections=rendered_sections,
            groups=groups,
            readonly=self.readonly,
            can_update=self.can_update,
            can_delete=self.can_delete,
            version_value=getattr(self.obj, "version", None)
            if isinstance(self.obj, VersionMixin)
            else None,
            protected_impacts=self.protected,
            affected_impacts=self.affected,
            use_soft_delete=self.use_soft,
            history_entries=hist,
            comments_list=comms,
            custom_panels=panels,
            show_history=self.mode == "detail" and bool(self.m.__history__),
            show_comments=self.mode == "detail" and bool(self.m.__comments__),
            print_mode=self.ctx.params.get("print") == "1",
            print_enabled=bool(getattr(self.v, "print_enabled", False))
            if self.mode == "detail"
            else False,
            record_list=link(self.ctx, self.m, "grid")
            if self.mode in ("detail", "update")
            else None,
            mode=self.mode,
            **extra,
        )
        if failed is not None:
            resp.status_code = 422
        return resp

    async def _detail_extras(self) -> tuple[list[Any], list[Any], list[dict[str, Any]]]:
        if self.mode != "detail" or self.pk is None:
            return [], [], []
        oid = encode_pk(self.obj)
        hist = await get_history(self.ctx.db, self.m, oid) if self.m.__history__ else []
        comms: list[Any] = (
            list(await self.ctx.reg.list_comments_hook(self.ctx.db, self.m, oid))
            if self.m.__comments__ and self.ctx.reg.list_comments_hook is not None
            else []
        )
        panels = (
            [
                {"key": k, "title": t, "content": await call(fn, self.ctx, self.obj)}
                for k, t, fn in self.view.panels
            ]
            if isinstance(self.view, DetailView)
            else []
        )
        return hist, comms, panels

    async def _validate_model_form(self) -> tuple[ModelForm | None, ModelForm | None]:
        if not (self.v.form_class and issubclass(self.v.form_class, ModelForm)):
            return None, None
        mf = self.v.form_class(
            self.ctx.form, instance=self.obj if self.mode == "update" else None, ctx=self.ctx
        )
        if await mf.is_valid():
            return mf, None
        if self.ctx.hx:
            first_f = next(iter(mf.errors), None)
            msg = (
                mf.errors[first_f][0]
                if first_f
                else (mf.non_field_errors[0] if mf.non_field_errors else "Invalid form")
            )
            raise ValidationError(msg, field=first_f)
        return None, mf

    async def run(self) -> Response:
        if self.post and self.mode in ("create", "update"):
            self.button = await self._resolve_button()
        if (
            self.mode == "create"
            and isinstance(self.view, CreateView)
            and not await call(self.view.can_create, self.ctx)
        ):
            raise HTTPException(403)
        if self.pk is not None:
            self.obj = await self._load_obj()
        self.ctx.obj = self.obj
        if self.restore and isinstance(self.obj, SoftDeleteMixin):
            await get_service(self.m, ctx=self.ctx).restore(self.obj, ctx=self.ctx)
            await self.ctx.db.flush()
            target = link(self.ctx, self.m, "grid")
            return (
                self.ctx.redirect(target)
                if target
                else HTMLResponse(self.ctx.locale.gettext("Restored"))
            )
        if self.pk is not None:
            await self._check_access()
        self.readonly = (self.mode == "update" and not self.can_update) or self.mode in (
            "detail",
            "delete",
        )
        self.ctx.readonly, self.ctx.can_delete = self.readonly, self.can_delete
        if "component" in self.ctx.request.path_params:
            return await partial(self.ctx)
        await self._check_delete()
        if self.post and self.mode == "delete":
            policy = DeletePolicy(
                soft=self.use_soft,
                attachments=getattr(self.v, "attachment_policy", "purge"),
                comments=getattr(self.v, "comment_policy", "keep"),
                history=getattr(self.v, "history_policy", "keep"),
            )
            await get_service(self.m, ctx=self.ctx).delete(self.obj, ctx=self.ctx, policy=policy)
            await self.ctx.db.flush()
            return await self._post_response([self.obj])
        active_mf, failed = (
            await self._validate_model_form() if (self.post and not self.readonly) else (None, None)
        )
        names, sections = self._resolve_names(failed)
        if self.post and not self.readonly and failed is None:
            return await self._post_response(await self._write(names, active_mf))
        return await self._render(names, sections, failed)


async def record(ctx: Context) -> Response:
    return await _RecordPage(ctx).run()
