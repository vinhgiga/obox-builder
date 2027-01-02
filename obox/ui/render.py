"""Generic Component protocol renderer — zero isinstance dispatch on component classes (§3.8)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from markupsafe import Markup, escape
from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, Response

from obox.infra.i18n import gettext_noop
from obox.infra.runtime import call
from obox.ui import widgets as ui
from obox.ui.widgets import Component, ViewState, uses_layout

if TYPE_CHECKING:
    from obox.core.context import Context
    from obox.data.model import Model

_UNSET: Any = object()


def dependencies(c: Component) -> list[str]:
    return [k if isinstance(k, str) else k.name for k in c.keys]


def permitted(ctx: Context, c: Component, nodes: dict[str, Component]) -> bool:
    if c.parent and not permitted(ctx, c.parent, nodes):
        return False
    return ctx.has_perm(c.permission()) and all(
        permitted(ctx, nodes[k], nodes) for k in dependencies(c)
    )


def read(ctx: Context, c: Component) -> Any:
    return c.read(ctx)


async def visible(
    ctx: Context, c: Component, nodes: dict[str, Component], *, check_when: bool = True
) -> bool:
    return permitted(ctx, c, nodes) and await c.is_visible(ctx, nodes, check_when=check_when)


async def data(
    ctx: Context,
    c: Component,
    options: bool,
    *,
    base: Any = None,
    fallback_model: type[Model] | None = None,
) -> dict[str, Any]:
    return await c.load(
        ViewState(ctx=ctx, options=options, base=base, fallback_model=fallback_model)
    )


async def render_partials(
    ctx: Context, updates: Sequence[ui.PartialUpdate | Component], nodes: dict[str, Component]
) -> HTMLResponse:
    chunks: list[str] = []
    for item in updates:
        if isinstance(item, ui.PartialUpdate):
            tname = item.target.name if isinstance(item.target, Component) else item.target
            inner = item.html or (await part(ctx, nodes[tname], nodes) if tname in nodes else "")
            if not inner and tname not in nodes:
                continue
            target_sel, swap = (tname if tname.startswith("#") else f"#c-{tname}"), item.swap
        else:
            inner, target_sel, swap = await part(ctx, item, nodes), f"#c-{item.name}", "outerHTML"
        chunks.append(
            f'<hx-partial hx-target="{escape(target_sel)}" '
            f'hx-swap="{escape(swap)}">{inner}</hx-partial>'
        )
    return HTMLResponse("".join(chunks))


async def component(
    ctx: Context,
    c: Component,
    nodes: dict[str, Component],
    is_partial: bool,
    options: bool = False,
    *,
    in_form: bool = False,
    initial: Mapping[str, Any] | None = None,
    bases: Mapping[str, tuple[type[Model], Any]] | None = None,
) -> Markup | Response:
    post = ctx.request.method == "POST"
    if post and is_partial and not (c.is_action and getattr(c, "onclick", None)):
        raise HTTPException(405)
    keys = dependencies(c)
    triggers_keys = [k for k in keys if nodes[k].is_trigger]
    input_keys = [k for k in keys if k not in triggers_keys]
    values = SimpleNamespace(**{k: nodes[k].read(ctx) for k in input_keys})
    missing = [
        k
        for k in input_keys
        if nodes[k].required
        and (getattr(values, k) in (None, "", []) or getattr(values, k) is False)
    ]
    waiting = bool(missing or (triggers_keys and not is_partial)) and not c.is_trigger
    if missing and (triggers_keys or post) and is_partial:
        return HTMLResponse(
            ctx.render("errors.html", missing=missing), 422, headers={"HX-Reswap": "none"}
        )
    ctx.values = values
    if post and is_partial:
        res = await c.on_event(
            ViewState(ctx=ctx, nodes=nodes, render_partials=render_partials), "click"
        )
        return res if res is not None else HTMLResponse("", 204)

    triggers = ["obox:refresh"]
    if c.lazy and not is_partial and not triggers_keys:
        triggers.append("load")
    if c.refresh_every:
        triggers.append(f"every {c.refresh_every}s [!document.hidden]")
    triggers.extend("click from:#c-" + k for k in triggers_keys)
    if not triggers_keys:
        triggers.extend("obox:change-" + k + " from:body" for k in input_keys)
    lazy = c.lazy and not is_partial
    base_model, base_stmt = bases.get(c.name, (None, None)) if bases else (None, None)
    params = (
        {}
        if (waiting or lazy)
        else await data(ctx, c, options, base=base_stmt, fallback_model=base_model)
    )
    params.update(c.extra_render_params(ctx))
    slots = (
        {key: await part(ctx, nodes[f"{c.name}--{key}"], nodes) for key in c.slots}
        if not (waiting or lazy or options)
        else {}
    )
    field_key = getattr(c, "field_name", None) or c.name
    initial_val: Any = (
        initial.get(field_key, initial.get(c.name, _UNSET)) if initial is not None else _UNSET
    )
    kind_name = next(
        (cls.__name__ for cls in type(c).__mro__ if cls.__module__ == ui.__name__), type(c).__name__
    )
    return Markup(  # noqa: S704 - autoescaped Jinja component
        ctx.render(
            c.template,
            c=c,
            queryset=ctx.queryset,
            kind=kind_name,
            slots=SimpleNamespace(**slots) if slots else None,
            values=values,
            nested=c.is_nested(ctx),
            waiting=waiting,
            lazy=lazy,
            triggers=", ".join(triggers),
            include=",".join("#c-" + k for k in input_keys),
            options_only=options,
            show_label=bool(vars(c).get("show_label", c.default_show_label(in_form=in_form))),
            has_initial=initial_val is not _UNSET,
            initial_value=None if initial_val is _UNSET else initial_val,
            **params,
        )
    )


async def part(
    ctx: Context,
    c: Component,
    nodes: dict[str, Component],
    *,
    in_form: bool = False,
    initial: Mapping[str, Any] | None = None,
    bases: Mapping[str, tuple[type[Model], Any]] | None = None,
) -> str:
    if not await visible(ctx, c, nodes):
        return (
            ctx.locale.gettext(gettext_noop("You do not have permission"))
            if c.denied == "placeholder"
            else ""
        )
    result = await component(ctx, c, nodes, False, in_form=in_form, initial=initial, bases=bases)
    if isinstance(result, Response):
        raise TypeError("Unexpected response during initial render")
    return result


def _render_node(
    node: ui.LayoutNode | Component | Markup | str,
    ctx: Context,
    parts: dict[str, str],
    extra: dict[str, Any],
    counter: list[int],
    *,
    field_renderer: Any = None,
) -> Markup:
    if isinstance(node, Component):
        return Markup(parts.get(node.name, ""))  # noqa: S704 - already autoescaped component HTML
    if isinstance(node, ui.LayoutNode):
        rc = ui.RenderCtx(
            ctx,
            lambda ch: _render_node(ch, ctx, parts, extra, counter, field_renderer=field_renderer),
            parts,
            extra,
            counter,
        )
        return node.render_html(rc)
    if (
        not isinstance(node, Markup)
        and field_renderer
        and (rendered := field_renderer(node)) is not None
    ):
        return Markup(rendered)  # noqa: S704 - autoescaped form field
    return escape(node)


async def render_layout(
    ctx: Context,
    owner: type[Any],
    nodes: dict[str, Component],
    *,
    extra_context: dict[str, Any] | None = None,
    in_form: bool = False,
    initial: Mapping[str, Any] | None = None,
    bases: Mapping[str, tuple[type[Model], Any]] | None = None,
) -> tuple[Markup, dict[str, str]]:
    tree = await call(ctx.view_instance(owner).layout, ctx)
    if tree is None:
        return Markup(""), {}
    if not isinstance(tree, (ui.LayoutNode, Component, Markup, str)):
        raise TypeError(f"{owner.__name__}.layout() must return a LayoutNode, Component, or None")
    leaves = (
        [tree]
        if isinstance(tree, Component)
        else (list(tree.iter_components()) if isinstance(tree, ui.LayoutNode) else [])
    )
    active = dict(nodes)
    needed: list[str] = []
    for comp in leaves:
        name = getattr(comp, "name", None)
        if not name or (
            active.get(name) is not comp
            and not (comp.ephemeral or (name in active and comp.origin is active[name]))
        ):
            raise ValueError(
                f"{owner.__name__}: leaf components inside layout() "
                "must be declared as class attributes"
            )
        active[name] = comp
        if name not in needed:
            needed.append(name)
    to_render = (
        [k for k, c in active.items() if c.parent is None]
        if (isinstance(tree, ui.LayoutNode) and tree.has_partial())
        else needed
    )
    parts = {
        k: await part(ctx, active[k], active, in_form=in_form, initial=initial, bases=bases)
        for k in to_render
    }
    return _render_node(tree, ctx, parts, extra_context or {}, [0]), parts


async def node_context(ctx: Context) -> dict[str, Any]:
    view, nodes = ctx.spec.view, ctx.reg.nodes[ctx.spec.view]
    extra: dict[str, Any] = dict(await call(ctx.view_instance(view).get_context_data, ctx) or {})
    for node in (view, view.toolbar, view.bottom_toolbar):
        if node and (hook := getattr(ctx.view_instance(node), "context", None)):
            extra.update(await call(hook, ctx, ctx.queryset) or {})
    toolbar_keys: set[str] = set(ui.graph(view.toolbar)) if view.toolbar else set()
    bottom_keys: set[str] = set(ui.graph(view.bottom_toolbar)) if view.bottom_toolbar else set()
    parts: dict[str, str] = {}
    laid_out: set[str] = set()
    for target, key, owned_keys in (
        (
            view if view.action in ("view", "analytics") else None,
            "layout_html",
            set(nodes) - toolbar_keys - bottom_keys,
        ),
        (view.toolbar, "toolbar_html", toolbar_keys),
        (view.bottom_toolbar, "bottom_toolbar_html", bottom_keys),
    ):
        if target and uses_layout(target):
            html, target_parts = await render_layout(ctx, target, nodes, extra_context=extra)
            extra[key] = html
            parts.update(target_parts)
            laid_out |= owned_keys
    for k, c in nodes.items():
        if c.parent is None and k not in laid_out and k not in parts:
            parts[k] = await part(ctx, c, nodes)
    controls = parts.copy()
    if ctx.spec.action in ("detail", "update"):
        for name, step, title, glyph in (
            ("prev_record", -1, gettext_noop("Previous record"), "ti-chevron-left"),
            ("next_record", 1, gettext_noop("Next record"), "ti-chevron-right"),
            ("close", 0, gettext_noop("Close"), "ti-x"),
        ):
            controls.setdefault(
                name,
                Markup(  # noqa: S704 - autoescaped Jinja template
                    ctx.render("record_button.html", step=step, title=title, glyph=glyph)
                ),
            )
    owned = toolbar_keys | bottom_keys
    return {
        "c": SimpleNamespace(**controls),
        "parts": [h for k, h in parts.items() if h and k not in owned],
        "toolbar_parts": [h for k, h in parts.items() if h and k in toolbar_keys],
        "bottom_parts": [h for k, h in parts.items() if h and k in bottom_keys],
        "queryset": ctx.queryset,
        **extra,
    }


async def partial(ctx: Context) -> Response:
    nodes = ctx.reg.nodes[ctx.spec.view]
    c = nodes.get(ctx.request.path_params["component"])
    options = ctx.request.url.path.endswith("/options")
    if not c or (options and not c.accepts_options):
        raise HTTPException(404)
    if not permitted(ctx, c, nodes):
        raise HTTPException(403)
    post_action = ctx.request.method == "POST" and c.is_action and bool(getattr(c, "onclick", None))
    if not await visible(ctx, c, nodes, check_when=not post_action):
        raise HTTPException(403)
    result = await component(ctx, c, nodes, True, options)
    return result if isinstance(result, Response) else HTMLResponse(result)
