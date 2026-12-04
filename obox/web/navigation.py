"""Permission-filtered application homes and shared navigation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from starlette._utils import get_route_path

from obox.core.exceptions import NotAuthenticated, NotFound
from obox.core.principal import has_permission
from obox.runtime.context import Context
from obox.views.generic.edit import CreateView
from obox.views.generic.list import GridView
from obox.views.generic.model import ModelView
from obox.web.i18n import localize, translate
from obox.web.rendering import template_response
from obox.web.routes import OboxRoute
from obox.web.ui import template_context

if TYPE_CHECKING:
    from obox.runtime.runtime import _Runtime


async def app_list(obox: _Runtime, request: Request, ctx: Context) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if not getattr(ctx.principal, "is_authenticated", False) or not getattr(
        ctx.principal, "is_active", False
    ):
        return result
    for config in obox.apps.values():
        app_label = config.name
        entries: list[dict[str, Any]] = []
        entries.extend(
            {
                "label": translate(request, route.name.replace("_", " ").title()),
                "url": localize(
                    request, str(request.url_for(route.route_name(label)).path), rooted=True
                ),
                "kind": "route",
            }
            for (label, _), route in obox.routes.items()
            if label == app_label
            and route.menu
            and (route.permission is None or has_permission(ctx.principal, route.permission))
        )
        for view in config.views:
            if isinstance(view, type) and issubclass(view, ModelView) and view.has_view(GridView):
                grant = f"{app_label}.{view.name}"
                if has_permission(ctx.principal, f"{grant}.list"):
                    url = localize(request, f"/{app_label}/{view.name}")
                    can_create = view.has_view(CreateView) and has_permission(
                        ctx.principal, f"{grant}.create"
                    )
                    entries.append(
                        {
                            "label": view.resource.model.__name__,
                            "url": url,
                            "kind": "resource",
                            "list_url": url,
                            "add_url": url + "/new" if can_create else None,
                        }
                    )
        entries.extend(await config.get_navigation(obox, request, ctx))
        if entries:
            result.append(
                {
                    "label": app_label,
                    "title": translate(
                        request, getattr(config, "_title", app_label.replace("_", " ").title())
                    ),
                    "url": localize(request, config._ui_prefix),
                    "tab_bar_color": "#f3f4f6",
                    "entries": entries,
                }
            )
    return result


async def navigation(obox: _Runtime, request: Request, ctx: Context) -> list[dict[str, Any]]:
    applications = await app_list(obox, request, ctx)
    path = localize(request, str(request.scope.get("obox_path", get_route_path(request.scope))))
    current = next(
        (
            item
            for item in applications
            if path == item["url"] or path.startswith(item["url"] + "/")
        ),
        None,
    )
    request.state.obox_catalog = {
        "home_url": localize(request, "/admin"),
        "apps": applications,
        "current": current,
    }
    if current is None:
        return []
    return [
        {
            "label": translate(request, "Home"),
            "url": current["url"],
            "active": path == current["url"],
        },
        *(
            {**item, "active": path == item["url"] or path.startswith(item["url"] + "/")}
            for item in current["entries"]
        ),
    ]


def build_catalog(obox: _Runtime) -> APIRouter:
    router = APIRouter(route_class=OboxRoute, include_in_schema=False)
    dependency = Depends(obox.context_dependency("ui"), scope="function")

    async def render(request: Request, ctx: Context, app_label: str | None = None) -> HTMLResponse:
        if not getattr(ctx.principal, "is_authenticated", False) or not getattr(
            ctx.principal, "is_active", False
        ):
            raise NotAuthenticated("Authentication is required.")
        context = await template_context(obox, request, ctx)
        catalog = request.state.obox_catalog
        current = next((item for item in catalog["apps"] if item["label"] == app_label), None)
        if app_label is not None and current is None:
            raise NotFound("Application is unavailable.")
        return cast(
            HTMLResponse,
            await template_response(
                obox.templates,
                request=request,
                name="obox/app_index.html" if current else "obox/index.html",
                context={
                    **context,
                    "title": current["title"] if current else translate(request, "Applications"),
                    "applications": catalog["apps"],
                    "application": current,
                },
                headers={"Cache-Control": "private, no-store"},
            ),
        )

    if all(config._ui_prefix != "/admin" for config in obox.apps.values()):

        @router.get("/admin", name="obox_index")
        async def index(request: Request, ctx: Context = dependency) -> HTMLResponse:
            return await render(request, ctx)

    def app_home(label: str) -> Any:
        async def home(request: Request, ctx: Context = dependency) -> HTMLResponse:
            return await render(request, ctx, label)

        return home

    for config in obox.apps.values():
        router.add_api_route(
            config._ui_prefix,
            app_home(config.name),
            name=f"obox_app_{config.name}",
            response_class=HTMLResponse,
        )
    return router
