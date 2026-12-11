from typing import Any

from starlette.responses import JSONResponse, Response

from obox.apps.registry import Registry
from obox.apps.routes import Route
from obox.contrib.history.service import read_history
from obox.core.i18n import gettext_noop
from obox.web.context import Context
from obox.web.grid import field_label
from obox.web.render import Renderer


def records_history(registry: Registry, route: Route) -> bool:
    if (
        not registry.history_enabled
        or route.page is None
        or route.method == "GET"
        or route.custom
        or route.action not in {"create", "update", "delete"}
    ):
        return False
    resource = route.page.resource
    return bool(resource.history) or any(
        registry.relation(relation.mapper.class_).resource.history
        for name in resource.inlines(route.action)
        if (relation := resource.relations[name].relation) is not None
    )


async def history_route(route: Route, ctx: Context, renderer: Renderer) -> Response:
    assert route.page is not None
    resource = route.page.resource
    cursor = ctx.request.query_params.get("before")
    item_id = ctx.request.path_params["item_id"]
    page = await read_history(ctx, resource, item_id, cursor)
    if route.surface == "api":
        return JSONResponse(page.model_dump(mode="json", by_alias=True))

    fragment = ctx.request.headers.get("HX-Request") == "true"
    values: dict[str, Any] = {
        "entries": page.data,
        "fields": {
            resource.public_name(name): (
                field_label(resource, name),
                resource.columns[name].python_type,
            )
            for name in resource.history
        },
        "times": {entry.id: ctx.locale.relative_time(entry.at) for entry in page.data},
        "continuation": fragment and cursor is not None,
        "next_url": (
            f"{ctx.url_for(route, item_id=item_id)}?before={page.meta.next_before}"
            if page.meta.next_before is not None
            else ""
        ),
    }
    if fragment:
        html = await renderer.fragment("obox/history.html", ctx=ctx, **values)
        return renderer.html(html, ctx.locale)
    return await renderer.page(
        ctx,
        "obox/history.html",
        ctx.locale.gettext(gettext_noop("Revision history")),
        route=route,
        **values,
    )
