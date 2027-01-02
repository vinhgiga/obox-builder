from __future__ import annotations

import enum
import inspect
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from sqlalchemy import inspect as sa_inspect
from starlette.exceptions import HTTPException

from obox.core.pipeline import Endpoint, throttle, to_response
from obox.core.plugins import AnyOf, RouteSpec, codes
from obox.data.filters import path, where
from obox.data.model import is_attachment
from obox.infra.runtime import call
from obox.ui import widgets as ui
from obox.ui.widgets import uses_layout
from obox.views.base import (
    Action,
    CrudView,
    GridAnnotation,
    GridDisplay,
    GridView,
    View,
    ViewNode,
    expand_crud,
    field_names,
    resolve,
)
from obox.views.screens import calendar_move, screen

if TYPE_CHECKING:
    from obox.core.context import Context
    from obox.core.registry import Registry

# ---------------------------------------------------------------------------
# View validation & Routable endpoint compilation (§3.2)
# ---------------------------------------------------------------------------


def _validate_button_fill(c: ui.Button, model: Any, owner: type[View] | None) -> None:
    if not isinstance(c.fill, Mapping) or model is None:
        return
    mapper = sa_inspect(model)
    for key in c.fill:
        if ".*." in key:
            rel_name, col_name = key.split(".*.", 1)
            rel = mapper.relationships.get(rel_name)
            if rel is None or not rel.uselist:
                raise ValueError(
                    f"{owner.__name__ if owner else ''}.{c.name}: "
                    f"unknown inline relation '{rel_name}'"
                )
            path(rel.mapper.class_, col_name)
        elif "-" not in key:
            path(model, key)


def _validate_node_data(c: ui.Component) -> None:
    if not c.data:
        return
    if not callable(c.where):
        where(c.data, c.where)
    if isinstance(c, ui.Select):
        for column in c.option_columns():
            path(c.data, column)
    if isinstance(c, ui.Table):
        for key in (*ui.paths(c), *c.sortable):
            path(c.data, key)
    if isinstance(c, (ui.BarChart, ui.DonutChart)) and c.x is not None:
        path(c.data, getattr(c.x, "field", c.x))


def _validate_nodes(
    reg: Registry, nodes: dict[str, ui.Component], owner: type[View] | None = None
) -> None:
    model = getattr(owner, "model", None) if owner is not None else None
    allowed_filters: set[str] = set(owner.filterable) if owner is not None else set()
    for c in nodes.values():
        reg.permissions.update(codes(c.permission()))
        if (
            isinstance(c, ui.TextInput)
            and c.filter is not None
            and owner is not None
            and owner.action == "grid"
            and c.filter not in allowed_filters
        ):
            raise ValueError(
                f"{owner.__name__}.{c.name}: filter '{c.filter}' is not in filters/filterable"
            )
        if isinstance(c, ui.Button):
            _validate_button_fill(c, model, owner)
        if c.template_name:
            reg.env.get_template(c.template_name)
        if c.query:
            c.query.compile()
        _validate_node_data(c)


def _validate_form_overrides(reg: Registry, view: type[View], recorded: list[str] | None) -> None:
    if not view.form_overrides:
        return
    columns = sa_inspect(view.model).columns
    can_create = view.action == "create"
    has_attachments = any(is_attachment(view.model, k) for k in (recorded or ()))
    for key, widget in view.form_overrides.items():
        if not isinstance(widget, ui.Select) or (col_obj := columns.get(key)) is None:
            continue
        if col_obj.foreign_keys:
            target = reg.database.models[next(iter(col_obj.foreign_keys)).column.table.name]
            if widget.where and not callable(widget.where):
                where(target, widget.where)
            if widget.text:
                path(target, widget.text)
            if isinstance(widget, ui.TreeSelect):
                for group_col in widget.group_columns():
                    path(target, group_col)
        if isinstance(widget, ui.MultiSelect) and can_create:
            if view.inlines or has_attachments:
                raise ValueError(
                    f"{view.__name__}: MultiSelect in form_overrides cannot be combined "
                    "with inlines or attachments"
                )
            typ = col_obj.type.python_type
            has_choices = bool(
                col_obj.foreign_keys
                or col_obj.info.get("choices")
                or issubclass(typ, enum.Enum)
                or (isinstance(widget, ui.TreeSelect) and widget.nodes)
            )
            if not has_choices:
                raise ValueError(
                    f"{view.__name__}: MultiSelect override on '{key}' requires "
                    "a foreign key or choice column"
                )


def _register_form_nodes(reg: Registry, form_cls: type[ViewNode]) -> dict[str, ui.Component]:
    if form_cls not in reg.nodes:
        reg.nodes[form_cls] = form_nodes = ui.graph(form_cls)
        _validate_nodes(reg, form_nodes)
    return reg.nodes[form_cls]


def _validate_grid_actions(
    reg: Registry, obj: type[GridView], all_actions: list[Any], app_name: str, resource: str
) -> dict[str, Action]:
    validated: dict[str, Action] = {}
    for entry in all_actions:
        act = getattr(entry, "grid_action", None)
        if not isinstance(act, Action):
            raise TypeError(f"{obj.__name__}.actions entries must be decorated with @grid.action()")
        if act.name in validated:
            raise ValueError(f"{obj.__name__}: duplicate action {act.name!r}")
        is_method = any(vars(cls).get(entry.__name__) is entry for cls in obj.__mro__)
        eff_perm = (
            act.perm
            if act.perm is not None
            else (f"{app_name}.{resource}.{act.name}" if is_method else None)
        )
        if eff_perm != act.perm:
            act = replace(act, perm=eff_perm)
        reg.permissions.update(codes(act.perm))
        if act.template_name:
            reg.env.get_template(act.template_name)
        if act.form is not None:
            uses_layout(act.form)
            if act.form.template_name:
                reg.env.get_template(act.form.template_name)
            fnodes = _register_form_nodes(reg, act.form)
            if act.selection_field is not None:
                sn = fnodes.get(act.selection_field)
                if sn is None or sn.parent is not None or not isinstance(sn, ui.MultiSelect):
                    raise ValueError(
                        f"{obj.__name__}.{act.name}: selection_field {act.selection_field!r} "
                        f"must be a top-level MultiSelect or TreeSelect on {act.form.__name__}"
                    )
        validated[act.name] = act
    return validated


def _collect_grid_members(
    obj: type[GridView],
) -> tuple[
    dict[str, GridAnnotation],
    dict[str, GridDisplay],
    list[Callable[..., Any]],
    dict[str, Action],
]:
    annotations: dict[str, GridAnnotation] = {}
    displays: dict[str, GridDisplay] = {}
    method_actions: list[Callable[..., Any]] = []
    row_acts: dict[str, Action] = {}
    for cls in reversed(obj.__mro__):
        for attr_val in vars(cls).values():
            if not inspect.isfunction(attr_val):
                continue
            if ann := getattr(attr_val, "grid_annotation", None):
                annotations[ann.name] = ann
            if disp := getattr(attr_val, "grid_display", None):
                displays[disp.name] = disp
            if getattr(attr_val, "grid_action", None) is not None:
                method_actions.append(attr_val)
            if ract := getattr(attr_val, "grid_row_action", None):
                row_acts[ract.name] = ract
    return annotations, displays, method_actions, row_acts


def _validate_grid_members(reg: Registry, obj: type[GridView], app_name: str) -> None:
    annotations, displays, method_actions, row_acts = _collect_grid_members(obj)
    if annotations:
        reg.annotations_map[obj] = annotations
    if displays:
        reg.displays_map[obj] = displays
    if isinstance(obj.actions, str):
        raise TypeError(f"{obj.__name__}.actions must be a sequence of @grid.action functions")
    resource = obj.model.__resource__ if hasattr(obj, "model") else "item"
    all_actions = [*obj.actions, *(fn for fn in method_actions if fn not in obj.actions)]
    if all_actions:
        reg.actions[obj] = _validate_grid_actions(reg, obj, all_actions, app_name, resource)
    if row_acts:
        out_ra: dict[str, Action] = {}
        for name, act in row_acts.items():
            final = replace(
                act, perm=act.perm if act.perm is not None else f"{app_name}.{resource}.{act.name}"
            )
            reg.permissions.update(codes(final.perm))
            if final.form is not None:
                _register_form_nodes(reg, final.form)
            out_ra[name] = final
        reg.row_actions_map[obj] = out_ra


def _validate_view_model(reg: Registry, obj: type[View], declared: list[str] | None) -> None:
    virtual_cols = set(reg.annotations_map.get(obj, ())) | set(reg.displays_map.get(obj, ()))
    for key in [
        *(declared or ()),
        *obj.filterable,
        *obj.search,
        *obj.ordering,
        *obj.grouping,
        *obj.readonly_fields,
    ]:
        bare = key.lstrip("-")
        if bare not in virtual_cols and not is_attachment(obj.model, bare):
            path(obj.model, bare)
    for inline in obj.inlines:
        rel = getattr(obj.model, inline.relation).property
        if not rel.info.get("owned"):
            raise ValueError(inline.relation)
        child = rel.mapper.class_
        for key in [*inline.fields, *inline.readonly_fields]:
            if not is_attachment(child, key):
                path(child, key)
    extra_anns = {k: ann.fn(obj()) for k, ann in reg.annotations_map.get(obj, {}).items()}
    if obj.filtering is not None:
        where(obj.model, obj.filtering, extra_columns=extra_anns)
    _validate_form_overrides(reg, obj, declared)


def _spec_handler(spec: RouteSpec, *, move: bool = False) -> Callable[[Context], Any]:
    async def handle(ctx: Context) -> Any:
        ctx.build_navigation()
        ctx.spec = spec
        if move:
            return await calendar_move(ctx)
        if spec.handler is not None:
            return to_response(await call(spec.handler, ctx))
        if spec.perm is None and ctx.form:
            throttle(ctx, spec.name, getattr(spec.view, "rate_limit", 5))
            if ctx.form.get("website"):
                raise HTTPException(422)
        return await screen(ctx)

    return handle


def _spec_endpoints(reg: Registry, spec: RouteSpec) -> list[Endpoint]:
    def _ep(
        path_str: str,
        name: str,
        methods: tuple[str, ...],
        handler: Any = None,
        perm: Any = spec.perm,
        *,
        csrf: bool = spec.csrf,
        api: bool = spec.api,
    ) -> Endpoint:
        return Endpoint(
            path_str, name, methods, handler or _spec_handler(spec), perm, csrf=csrf, api=api
        )

    ep_list = [_ep(spec.path, spec.name, tuple(spec.methods))]
    if spec.handler is not None:
        return ep_list
    if spec.action == "calendar":
        ep_list.append(
            _ep(
                spec.path + "/_move", spec.name + ".move", ("POST",), _spec_handler(spec, move=True)
            )
        )
    if nodes := reg.nodes.get(spec.view):
        methods = (
            ("GET", "POST")
            if any(getattr(c, "onclick", None) for c in nodes.values())
            else ("GET",)
        )
        ep_list.append(_ep(spec.path + "/_c/{component}", spec.name + ".component", methods))
        ep_list.append(_ep(spec.path + "/_c/{component}/options", spec.name + ".options", ("GET",)))
    if reg.actions.get(spec.view):
        ep_list.append(_ep(spec.path + "/_a/{action}", spec.name + ".action", ("POST",)))
    if reg.row_actions_map.get(spec.view):
        ep_list.append(
            _ep(spec.path + "/{id}/_ra/{row_action}", spec.name + ".row_action", ("POST",))
        )
    view_cls: type[Any] = spec.view
    for cls in reversed(view_cls.__mro__):
        for attr_name, attr_val in vars(cls).items():
            if ep_meta := getattr(attr_val, "_obox_endpoint", None):
                emethods, subpath, ename, eperm, ecsrf, eapi = ep_meta
                ep_list.append(
                    _ep(
                        spec.path.rstrip("/") + "/" + subpath.lstrip("/"),
                        f"{spec.name}.{ename}",
                        emethods,
                        _view_method_handler(spec, attr_name),
                        eperm,
                        csrf=ecsrf,
                        api=eapi,
                    )
                )
    return ep_list


def _view_method_handler(spec: RouteSpec, attr_name: str) -> Callable[[Context], Any]:
    async def handle(ctx: Context) -> Any:
        ctx.build_navigation()
        ctx.spec = spec
        return to_response(await call(getattr(ctx.view_instance(spec.view), attr_name), ctx))

    return handle


def _compile_view_class(
    reg: Registry, obj: type[View], specs: list[RouteSpec], app_name: str, seen: set[str]
) -> list[Endpoint]:
    toolbars = [tb for tb in (obj.toolbar, obj.bottom_toolbar) if tb]
    for tb in toolbars:
        uses_layout(tb)
        if tb.template_name:
            reg.env.get_template(tb.template_name)
    uses_layout(obj)
    reg.nodes[obj] = nodes = ui.graph(obj, *toolbars)
    _validate_nodes(reg, nodes, obj)
    if issubclass(obj, GridView):
        _validate_grid_members(reg, obj, app_name)
    if obj.template_name:
        reg.env.get_template(obj.template_name)
    declared = field_names(obj) if hasattr(obj, "model") else None
    if hasattr(obj, "model"):
        _validate_view_model(reg, obj, declared)
    out: list[Endpoint] = []
    for spec in specs:
        if obj.action == "view" and nodes and "perm" not in obj.route_options:
            spec.perm = (
                AnyOf(
                    *(
                        c.permission()
                        for c in nodes.values()
                        if c.parent is None and (c.data is not None or hasattr(c, "perm"))
                    )
                )
                or spec.perm
            )
        if (
            spec.perm is None
            and hasattr(obj, "model")
            and declared is None
            and obj.form_class is None
        ):
            raise ValueError(f"{obj}: public views require explicit fields")
        reg.register_route(spec, obj, seen)
        for ep in _spec_endpoints(reg, spec):
            reg.permissions.update(codes(ep.perm))
            out.append(ep)
    return out


def compile_routable(reg: Registry, target: Any, app_name: str, seen: set[str]) -> list[Endpoint]:
    """Validate and compile any @route function, @route/@crud View, or Routable into Endpoints."""
    if inspect.isfunction(target):
        if "route_options" not in vars(target):
            return []
        eps: list[Endpoint] = []
        for spec in resolve(target, app_name):
            reg.register_route(spec, target, seen)
            eps.extend(_spec_endpoints(reg, spec))
        return eps
    if (
        not inspect.isclass(target)
        or not issubclass(target, View)
        or "route_options" not in vars(target)
    ):
        return []
    pairs: list[tuple[type[View], list[RouteSpec]]] = (
        [
            (sub_cls, [spec])
            for sub_cls, spec in expand_crud(target, getattr(target, "app", app_name))
        ]
        if issubclass(target, CrudView) and target.route_options.get("_crud")
        else [(target, list(resolve(target, app_name)))]
    )
    out: list[Endpoint] = []
    for obj, specs in pairs:
        out.extend(_compile_view_class(reg, obj, specs, app_name, seen))
    return out
