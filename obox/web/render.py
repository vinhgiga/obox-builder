from pathlib import Path
from typing import Any

from jinja2 import ChoiceLoader, Environment, FileSystemLoader, PackageLoader, select_autoescape
from starlette.responses import HTMLResponse

from obox.apps.registry import Registry
from obox.apps.routes import Route
from obox.contrib.auth.apps import get_auth_config
from obox.core.i18n import gettext_noop
from obox.core.names import url_slug
from obox.core.principal import SUPERUSER_PERMISSION
from obox.views import IndexView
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
        self.imports: dict[str, tuple[str, str]] = {}
        self.styles: list[tuple[str, str]] = []
        for app in registry.apps:
            declarations: list[Any] = [app.config]
            declarations.extend(page.view for page in registry.pages if page.app is app)
            for page in registry.pages:
                if page.app is app:
                    declarations.extend(page.grids.values())
            declarations.extend(
                route.form
                for route in registry.routes
                if route.page is not None and route.page.app is app and route.form is not None
            )
            for source in declarations:
                for script in getattr(source, "scripts", ()):
                    self.imports[f"{app.label}/{script}"] = self.asset(app.label, script)
                for css in getattr(source, "styles", ()):
                    if (url := self.asset(app.label, css)) not in self.styles:
                        self.styles.append(url)

    @staticmethod
    def asset(app: str, value: str) -> tuple[str, str]:
        if value.startswith("/") or ".." in Path(value).parts:
            raise ValueError(f"Asset must be relative to {app}/static")
        if value.startswith(f"{app}/"):
            value = value[len(app) + 1 :]
        return url_slug(app), value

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
            values["ctx"] = ctx
        return await self.environment.get_template(template).render_async(
            _=locale.gettext,
            pgettext=locale.pgettext,
            ngettext=locale.ngettext,
            localize=locale.format,
            **values,
        )

    def app_links(self, ctx: Context) -> dict[str, str]:
        return {
            ctx.url_for(self.home_routes[app.name]): ctx.locale.gettext(label(app.label))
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

    async def home(self, ctx: Context, route: Route) -> HTMLResponse:
        app = route.app
        assert app is not None
        routes = [
            item
            for item in self.registry.routes
            if item.page is not None
            and item.page.app is app
            and item.method == "GET"
            and (item.action == "list" or (item.surface == "html" and item.action == "create"))
            and (item.public or ctx.allows(item.permission))
        ]
        routes.sort(
            key=lambda route: (route.surface != "html", route.action != "list", bool(route.grid))
        )
        resources: dict[str, tuple[str, bool]] = {}
        for item in routes:
            assert item.page is not None
            resources.setdefault(item.page.name, (ctx.url_for(item), item.surface == "api"))
        for item in self.registry.routes:
            if (
                item.app is app
                and item.form is not None
                and item.method == "GET"
                and ctx.allows(item.permission)
            ):
                resources[item.path.rsplit("/", 1)[-1]] = (ctx.url_for(item), False)
        view = app.home_view
        return await self.page(
            ctx,
            view.template,
            ctx.locale.gettext(view.title or label(app.label)),
            route=route,
            resources=[
                (ctx.locale.gettext(label(name)), url, api)
                for name, (url, api) in resources.items()
            ]
            + [
                (ctx.locale.gettext(item.dashboard.title), ctx.url_for(item), False)
                for item in self.registry.routes
                if item.app is app
                and item.action == "dashboard"
                and item.dashboard is not None
                and ctx.allows(item.permission)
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
        grids = self.grids(ctx)
        page = route.page if route else None
        app = page.app if page else (route.app if route else None)
        home = self.home_routes.get(app.name) if app else None
        is_grid = bool(route and route.action == "list" and status == 200)
        if is_grid and route is not None:
            values["view_name"] = translate(view_label(route))
            values["views"] = {
                ctx.url_for(item): translate(view_label(item))
                for item in grids
                if item.page is page
            }
        resources: dict[tuple[str, str], Route] = {}
        for item in grids:
            assert item.page is not None
            key = (item.page.app.label, item.page.name)
            if key not in resources or not item.grid:
                resources[key] = item
        tabs = [
            (ctx.url_for(item), translate(label(resource)), page is item.page)
            for (app_label, resource), item in resources.items()
            if page is not None and app_label == page.app.label
        ]
        admin_links = self.admin_links(ctx)
        values["admin_links"] = admin_links
        content = await self.fragment(template, ctx=ctx, csrf=csrf, **values)
        is_fragment = request.headers.get("HX-Request") == "true" and (
            request.headers.get("HX-History-Restore-Request") != "true"
        )
        auth = get_auth_config(self.registry)
        host_logout = (
            ctx.url_for(auth.logout_route)
            if ctx.user is not None
            and auth is not None
            and auth.request_auth is not None
            and auth.logout_route is not None
            else None
        )
        html = await self.fragment(
            "obox/page.html" if is_fragment else "obox/shell.html",
            title=title,
            content=content,
            ctx=ctx,
            csrf=csrf,
            imports={
                name: ctx.asset(filename, app=slug)
                for name, (slug, filename) in self.imports.items()
            },
            styles=[ctx.asset(filename, app=slug) for slug, filename in self.styles],
            links=self.links(ctx),
            app_name=translate(label(app.label)) if app else "",
            app_url=ctx.url_for(home) if home else "",
            app_links={name: url for url, name in self.app_links(ctx).items()},
            resource_tabs=tabs,
            is_grid=is_grid,
            auth_enabled=self.registry.auth_enabled,
            login_enabled=auth is not None and auth.login_enabled,
            obox_logout=auth is not None and auth.request_auth is None,
            host_logout=host_logout,
            comments_enabled=self.registry.comments_enabled,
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
        links = self.admin_links(ctx)
        for route in self.grids(ctx):
            assert route.page is not None
            title = route.page.grids[route.grid].title or label(route.grid or route.page.name)
            links[ctx.url_for(route)] = ctx.locale.gettext(title)
        return links

    def grids(self, ctx: Context) -> list[Route]:
        return [
            route
            for route in self.registry.routes
            if route.page is not None
            and route.method == "GET"
            and route.surface == "html"
            and route.action == "list"
            and (route.public or ctx.allows(route.permission))
        ]


def label(name: str) -> str:
    return name.replace("_", " ").replace("-", " ").title()


def view_label(route: Route) -> str:
    assert route.page is not None
    return route.page.grids[route.grid].title or (
        label(route.grid) if route.grid else gettext_noop("Grid view")
    )
