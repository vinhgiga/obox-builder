import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker
from starlette.responses import FileResponse, HTMLResponse, JSONResponse

from obox.auth import context, csrf_check, new_session
from obox.auth.web import administration, auth_route
from obox.conf import Settings, settings
from obox.core.context import Context
from obox.core.errors import RequestError, forbidden, not_found, unauthorized
from obox.core.registry import InstalledApp, Registry, Route
from obox.db.engine import make_engine
from obox.query.fields import Fields
from obox.resource.service import Records
from obox.web.api import api_contract, run_api
from obox.web.forms import form_route
from obox.web.grid import grid_route, links
from obox.web.http import navigate
from obox.web.render import Renderer

logger = logging.getLogger(__name__)
STATIC = Path(__file__).resolve().parent.parent / "web" / "static"
SUPERUSER = "obox.superuser"


def framework_routes(registry: Registry) -> None:
    for method, path, surface, action, permission, public in (
        ("GET", "/", "html", "home", "", True),
        ("GET", "/_obox/assets/{asset:path}", "html", "asset", "", True),
        ("GET", "/_obox/static/{app}/{asset:path}", "html", "static", "", True),
        ("GET", "/_obox/auth/login", "html", "login", "", True),
        ("POST", "/_obox/auth/login", "html", "login", "", True),
        ("POST", "/_obox/auth/logout", "html", "logout", "", True),
        ("GET", "/v0/auth/csrf", "api", "csrf", "", True),
        ("POST", "/v0/auth/login", "api", "login", "", True),
        ("POST", "/v0/auth/logout", "api", "logout", "", True),
        ("GET", "/v0/openapi.json", "api", "openapi", SUPERUSER, False),
    ):
        registry.add_route(Route(method, path, surface, action, permission, public))
    if registry.settings.admin_enabled:
        for method in ("GET", "POST"):
            registry.add_route(Route(method, "/_obox/admin", "html", "admin", SUPERUSER))


class Obox(FastAPI):
    def __init__(self, config: Settings | None = None, *, settings_module: str | None = None):
        self.config = config if config is not None else settings.get(settings_module)
        self.registry = Registry(self.config)
        framework_routes(self.registry)
        self.renderer = Renderer(self.registry)
        self.engine = make_engine(self.config.database_url)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False, autoflush=False)

        @asynccontextmanager
        async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
            activated: list[InstalledApp] = []
            try:
                for unit in self.registry.apps:
                    await unit.config.on_startup()
                    activated.append(unit)
                yield
            finally:
                try:
                    for unit in reversed(activated):
                        await unit.config.on_shutdown()
                finally:
                    await self.engine.dispose()

        super().__init__(
            title="Obox",
            version="0.1.0",
            lifespan=lifespan,
            docs_url=None,
            redoc_url=None,
            openapi_url=None,
            redirect_slashes=False,
        )
        self._definitions: dict[str, Any] = {}
        for route in sorted(self.registry.routes, key=lambda item: ("{" in item.path, item.path)):
            extra = api_contract(route, self._definitions)
            self.router.add_api_route(
                route.path,
                self.endpoint(route),
                methods=[route.method],
                name=f"{route.method.lower()}_{route.path}",
                status_code=(
                    {"create": 201, "delete": 204}.get(route.action, 200)
                    if route.surface == "api" and not route.custom
                    else 200
                ),
                response_class=Response,
                response_model=None,
                include_in_schema=route.surface == "api"
                and route.action not in {"openapi", "csrf", "login", "logout"},
                openapi_extra=extra,
            )

        @self.middleware("http")
        async def headers(
            request: Request, next_handler: Callable[[Request], Awaitable[Response]]
        ) -> Response:
            request.state.request_id = uuid4().hex
            request.state.script_nonce = uuid4().hex
            response = await next_handler(request)
            response.headers["X-Request-ID"] = request.state.request_id
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Referrer-Policy"] = "same-origin"
            response.headers["Content-Security-Policy"] = (
                f"default-src 'self'; script-src 'self' 'nonce-{request.state.script_nonce}'; "
                "style-src 'self' 'unsafe-inline'; "
                "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
            )
            if request.cookies or request.url.path.startswith("/v0/"):
                response.headers["Cache-Control"] = "no-store"
            return response

    def openapi(self) -> dict[str, Any]:
        definition = super().openapi()
        definition.setdefault("components", {}).setdefault("schemas", {}).update(self._definitions)
        return definition

    def endpoint(self, route: Route) -> Callable[[Request], Awaitable[Response]]:
        async def endpoint(request: Request) -> Response:
            ctx: Context | None = None
            if route.action in {"asset", "static"} and route.page is None:
                try:
                    return self.asset(route, request)
                except RequestError as error:
                    return Response(status_code=error.status)
            async with self.sessions() as session:
                try:
                    ctx = await context(request, session)
                    if not route.public:
                        if ctx.user is None:
                            raise unauthorized()
                        if not (
                            ctx.user.superuser
                            or (route.permission != SUPERUSER and ctx.allows(route.permission))
                        ):
                            raise forbidden()
                    response = await self.dispatch(route, ctx)
                    await session.commit()
                    return response
                except RequestError as error:
                    await session.rollback()
                    return await self.render_error(route, request, ctx, error)
                except IntegrityError:
                    await session.rollback()
                    return await self.render_error(
                        route,
                        request,
                        ctx,
                        RequestError(409, "CONFLICT", "Duplicate or invalid entry"),
                    )
                except Exception:
                    await session.rollback()
                    logger.exception("Request %s failed", request.state.request_id)
                    return await self.render_error(
                        route,
                        request,
                        ctx,
                        RequestError(500, "INTERNAL_ERROR", "Internal server error"),
                    )

        return endpoint

    async def render_error(
        self, route: Route, request: Request, ctx: Context | None, error: RequestError
    ) -> Response:
        if route.surface == "api":
            return JSONResponse(error.payload(), status_code=error.status)
        if error.status == 401:
            return navigate(request, "/_obox/auth/login")
        if ctx is not None:
            return await self.renderer.page(
                ctx, "obox/error.html", "Request failed", error=str(error), status=error.status
            )
        html = await self.renderer.fragment("obox/error.html", error=str(error))
        return HTMLResponse(html, status_code=error.status)

    def asset(self, route: Route, request: Request) -> FileResponse:
        directory = STATIC
        if route.action == "static":
            label = request.path_params["app"]
            app = next((app for app in self.registry.apps if app.label == label), None)
            if app is None:
                raise not_found()
            directory = (app.path / "static" / label).resolve()
        file = (directory / request.path_params["asset"]).resolve()
        if not file.is_relative_to(directory) or not file.is_file():
            raise not_found()
        return FileResponse(file)

    async def dispatch(self, route: Route, ctx: Context) -> Response:
        if route.page is None:
            if route.action in {"login", "logout", "csrf"}:
                return await auth_route(ctx, self.renderer, route.action, route.surface)
            if route.action == "admin":
                return await administration(ctx, self.renderer)
            if route.action == "openapi":
                return JSONResponse(self.openapi())
            return await self.renderer.page(ctx, "obox/home.html", "Obox")
        records = Records(
            Fields(self.registry, ctx, route.surface, public=route.public), route.page.resource
        )
        if route.surface == "api":
            if route.method not in {"GET", "HEAD"} and route.action != "query":
                csrf_check(ctx, ctx.request.headers.get("X-CSRF-Token", ""))
            return await run_api(route, ctx, records)
        if route.action == "list":
            return await grid_route(route, ctx, self.renderer, records)
        if route.action == "read":
            item = await records.get(ctx.request.path_params["item_id"])
            data = (await records.serialize(route.page.resource, [item]))[0]
            return await self.renderer.page(
                ctx,
                "obox/detail.html",
                route.page.name.replace("_", " ").title(),
                record=data,
                actions=links(self.renderer, route, ctx, ctx.request.path_params["item_id"]),
            )
        if (
            route.public
            and route.action == "create"
            and route.method == "GET"
            and not ctx.csrf_token
        ):
            cookie = Response()
            csrf = await new_session(ctx, cookie, self.config)
            response = await form_route(
                route, replace(ctx, csrf_token=csrf), self.renderer, records
            )
            response.headers["Set-Cookie"] = cookie.headers["Set-Cookie"]
            return response
        return await form_route(route, ctx, self.renderer, records)
