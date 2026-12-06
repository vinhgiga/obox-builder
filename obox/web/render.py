from pathlib import Path
from typing import Any

from jinja2 import ChoiceLoader, Environment, FileSystemLoader, PackageLoader, select_autoescape
from starlette.responses import HTMLResponse

from obox.apps.registry import Registry
from obox.core.principal import SUPERUSER_PERMISSION
from obox.web.context import Context


class Renderer:
    def __init__(self, registry: Registry):
        self.registry = registry
        paths = [app.path / "templates" for app in reversed(registry.apps)]
        self.environment = Environment(
            loader=ChoiceLoader([FileSystemLoader(paths), PackageLoader("obox.web", "templates")]),
            enable_async=True,
            autoescape=select_autoescape(),
        )
        self.imports: dict[str, str] = {}
        self.styles: list[str] = []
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
                for script in source.scripts:
                    self.imports[f"{app.label}/{script}"] = self.asset(app.label, script)
                for css in source.styles:
                    if (url := self.asset(app.label, css)) not in self.styles:
                        self.styles.append(url)

    @staticmethod
    def asset(app: str, value: str) -> str:
        if value.startswith("/") or ".." in Path(value).parts:
            raise ValueError(f"Asset must be relative to {app}/static")
        if value.startswith(f"{app}/"):
            value = value[len(app) + 1 :]
        return f"/_obox/static/{app}/{value}"

    async def fragment(self, template: str, **values: Any) -> str:
        return await self.environment.get_template(template).render_async(**values)

    async def page(
        self, ctx: Context, template: str, title: str, *, status: int = 200, **values: Any
    ) -> HTMLResponse:
        request = ctx.request
        csrf = values.pop("csrf", ctx.csrf_token)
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
            imports={name: ctx.url(url) for name, url in self.imports.items()},
            styles=[ctx.url(url) for url in self.styles],
            links=self.links(ctx),
        )
        return HTMLResponse(
            html,
            status_code=status,
            headers={
                "Vary": "HX-Request, HX-History-Restore-Request",
                "Cache-Control": "no-store",
            },
        )

    def links(self, ctx: Context) -> dict[str, str]:
        links: dict[str, str] = {}
        if self.registry.settings.admin_enabled and ctx.allows(SUPERUSER_PERMISSION):
            links[ctx.url("/_obox/admin")] = "Administration"
        for route in self.registry.routes:
            if (
                route.page is not None
                and route.method == "GET"
                and route.surface == "html"
                and route.action == "list"
                and (route.public or ctx.allows(route.permission))
            ):
                links[ctx.url(route.path)] = (
                    (route.grid or route.page.name).replace("_", " ").title()
                )
        return links
