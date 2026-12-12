from typing import Any

from jinja2 import ChoiceLoader, Environment, FileSystemLoader, PackageLoader, select_autoescape
from starlette.responses import HTMLResponse

from obox.apps.registry import Registry
from obox.apps.routes import InstalledApp, ModelRoute, Route
from obox.core.i18n import gettext_noop
from obox.core.principal import SUPERUSER_PERMISSION
from obox.views import FormView, GridView, IndexView
from obox.web.context import Context
from obox.web.i18n import Localization, Localizer


class Renderer:
    def __init__(self, registry: Registry):
        self.registry = registry
        self.localization = Localization(registry)
        paths = [app.path / "templates" for app in reversed(registry.apps)]
        self.environment = Environment(
            loader=ChoiceLoader([FileSystemLoader(paths), PackageLoader("obox.web", "templates")]),
            enable_async=True,
            autoescape=select_autoescape(),
        )
        self.home_routes = {
            route.app.name: route
            for route in registry.routes
            if route.action == "home" and route.app is not None
        }
        self.grid_routes = [
            route
            for page in registry.pages
            for route in page.routes
            if route.action == "list" and route.method == "GET" and route.surface == "html"
        ]

    async def fragment(
        self,
        template: str,
        *,
        ctx: Context | None = None,
        locale: Localizer | None = None,
        **values: Any,
    ) -> str:
        locale = ctx.locale if ctx is not None else locale or self.localization.default
        if ctx is not None:

            def url_for(name: str, **params: object) -> str:
                return ctx.request.url_for(name, **params).path

            values["ctx"] = ctx
            values["url_for"] = url_for
        return await self.environment.get_template(template).render_async(
            _=locale.gettext,
            pgettext=locale.pgettext,
            ngettext=locale.ngettext,
            localize=locale.format,
            **values,
        )

    def app_links(self, ctx: Context) -> dict[str, str]:
        return {
            ctx.url_for(self.home_routes[app.name]): ctx.locale.gettext(label(app.name))
            for app in self.registry.apps
            if not app.config.bundled
        }

    def can_admin(self, ctx: Context) -> bool:
        return self.registry.settings.admin_enabled and ctx.allows(SUPERUSER_PERMISSION)

    def admin_links(self, ctx: Context) -> dict[str, str]:
        if not self.can_admin(ctx):
            return {}
        return {
            ctx.url_for("obox-admin-user"): ctx.locale.gettext("Users"),
            ctx.url_for("obox-admin-role"): ctx.locale.gettext("Roles"),
        }

    async def index(self, ctx: Context, view: type[IndexView]) -> HTMLResponse:
        return await self.page(
            ctx,
            view.template,
            ctx.locale.gettext(view.title),
            apps=self.app_links(ctx),
            admin=self.can_admin(ctx),
        )

    def navigation(self, ctx: Context, app: InstalledApp) -> list[tuple[str, Route]]:
        items: list[tuple[str, Route]] = []
        for candidates in app.navigation:
            for item in candidates:
                if item.public or ctx.allows(item.permission):
                    name = (
                        item.page.name
                        if isinstance(item, ModelRoute)
                        else item.path.rsplit("/", 1)[-1]
                    )
                    target = item.target
                    title = (
                        target.title
                        if target is not None and not isinstance(target, type)
                        else label(name)
                    )
                    items.append((ctx.locale.gettext(title), item))
                    break
        return items

    async def home(self, ctx: Context, route: Route) -> HTMLResponse:
        app = route.app
        assert app is not None
        view = app.config.home_view
        return await self.page(
            ctx,
            view.template,
            ctx.locale.gettext(view.title or label(app.name)),
            route=route,
            resources=[
                (name, ctx.url_for(item), item.surface == "api")
                for name, item in self.navigation(ctx, app)
            ],
        )

    async def page(
        self,
        ctx: Context,
        template: str,
        title: str,
        *,
        route: Route | None = None,
        status: int = 200,
        **values: Any,
    ) -> HTMLResponse:
        request = ctx.request
        translate = ctx.locale.gettext
        if isinstance(values.get("error"), str):
            values["error"] = translate(values["error"])
        csrf = values.pop("csrf", ctx.csrf_token)
        page = route.page if isinstance(route, ModelRoute) else None
        app = page.app if page else route.app if route else None
        home = self.home_routes.get(app.name) if app else None
        is_grid = False
        if isinstance(route, ModelRoute) and route.action == "list" and status == 200:
            is_grid = True
            values["view_name"] = translate(view_label(route))
            values["views"] = {
                ctx.url_for(item): translate(view_label(item))
                for item in self.grids(ctx)
                if item.page is page
            }
        tabs = []
        if app and route and route.action != "home":
            tabs = [
                (
                    ctx.url_for(item),
                    name,
                    item is route or (isinstance(item, ModelRoute) and item.page is page),
                )
                for name, item in self.navigation(ctx, app)
                if item.surface == "html"
                and not (isinstance(item.target, type) and issubclass(item.target, FormView))
            ]
        admin_links = self.admin_links(ctx)
        values["admin_links"] = admin_links
        content = await self.fragment(template, ctx=ctx, csrf=csrf, **values)
        is_fragment = request.headers.get("HX-Request") == "true" and (
            request.headers.get("HX-History-Restore-Request") != "true"
        )
        html = await self.fragment(
            "obox/page.html" if is_fragment else "obox/shell.html",
            title=title,
            content=content,
            ctx=ctx,
            csrf=csrf,
            asset_apps=self.registry.apps,
            links=self.links(ctx),
            app_name=translate(label(app.name)) if app else "",
            app_url=ctx.url_for(home) if home else "",
            app_links={name: url for url, name in self.app_links(ctx).items()},
            resource_tabs=tabs,
            is_grid=is_grid,
            auth_enabled=self.registry.auth_enabled,
            admin=bool(admin_links),
            admin_links=admin_links,
        )
        return self.html(html, ctx.locale, status=status)

    @staticmethod
    def html(html: str, locale: Localizer, *, status: int = 200) -> HTMLResponse:
        return HTMLResponse(
            html,
            status_code=status,
            headers={
                "Vary": "Accept-Language, HX-Request, HX-History-Restore-Request",
                "Content-Language": locale.language,
                "Cache-Control": "no-store",
            },
        )

    def links(self, ctx: Context) -> dict[str, str]:
        return self.admin_links(ctx) | {
            ctx.url_for(route): ctx.locale.gettext(view_label(route, label(route.page.name)))
            for route in self.grids(ctx)
        }

    def grids(self, ctx: Context) -> list[ModelRoute]:
        return [route for route in self.grid_routes if route.public or ctx.allows(route.permission)]


def label(name: str) -> str:
    return name.replace("_", " ").replace("-", " ").title()


def view_label(route: ModelRoute, fallback: str = gettext_noop("Grid view")) -> str:
    screen = route.screen
    assert screen is not None
    assert issubclass(screen.view, GridView)
    return screen.view.title or (label(screen.grid) if screen.grid else fallback)
