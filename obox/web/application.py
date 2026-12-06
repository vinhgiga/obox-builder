import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, FastAPI, Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker
from starlette.responses import FileResponse, HTMLResponse, JSONResponse

from obox.apps.registry import InstalledApp, Registry, Route
from obox.auth import csrf_check
from obox.conf import Settings, settings
from obox.core.errors import RequestError, forbidden, not_found, unauthorized
from obox.db.engine import make_engine
from obox.query.fields import Fields
from obox.resource.service import Records
from obox.web.api import api_contract, run_api
from obox.web.auth import administration, auth_route, new_session, request_context
from obox.web.context import HOME_ROUTE, Context, router_prefix
from obox.web.forms import form_route
from obox.web.grid import grid_route, links
from obox.web.http import navigate
from obox.web.inlines import load_inlines
from obox.web.render import Renderer

logger = logging.getLogger(__name__)
STATIC = Path(__file__).resolve().parent / "static"


class Obox:
    def __init__(self, config: Settings | None = None, *, settings_module: str | None = None):
        self.config = config if config is not None else settings.get(settings_module)
        self.registry = Registry(self.config)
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

        self.router = APIRouter(lifespan=lifespan)
        for route in sorted(self.registry.routes, key=lambda item: ("{" in item.path, item.path)):
            response_model, extra = api_contract(route)
            api = route.surface == "api"
            status = {"create": 201, "delete": 204}.get(route.action, 200) if api else 200
            self.router.add_api_route(
                route.path,
                self.endpoint(route),
                methods=[route.method],
                name=HOME_ROUTE
                if route.action == "home"
                else f"{route.method.lower()}_{route.path}",
                status_code=status,
                response_class=JSONResponse if api and status != 204 else Response,
                response_model=response_model,
                include_in_schema=api and route.action not in {"csrf", "login", "logout"},
                openapi_extra=extra,
            )

    def endpoint(self, route: Route) -> Callable[[Request], Awaitable[Response]]:
        async def endpoint(request: Request) -> Response:
            request_id = uuid4().hex
            nonce = uuid4().hex
            request.state.obox_script_nonce = nonce
            response = await self.handle_request(route, request, request_id)
            response.headers["X-Request-ID"] = request_id
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Referrer-Policy"] = "same-origin"
            response.headers["Content-Security-Policy"] = (
                f"default-src 'self'; script-src 'self' 'nonce-{nonce}'; "
                "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
            )
            if request.cookies or route.surface == "api":
                response.headers["Cache-Control"] = "no-store"
            return response

        return endpoint

    async def handle_request(self, route: Route, request: Request, request_id: str) -> Response:
        ctx: Context | None = None
        if route.action in {"asset", "static"} and route.page is None:
            try:
                return self.asset(route, request)
            except RequestError as error:
                return Response(status_code=error.status)
        async with self.sessions() as session:
            try:
                ctx = await request_context(request, session)
                if not route.public:
                    if ctx.user is None:
                        raise unauthorized()
                    if not ctx.allows(route.permission):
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
                logger.exception("Request %s failed", request_id)
                return await self.render_error(
                    route,
                    request,
                    ctx,
                    RequestError(500, "INTERNAL_ERROR", "Internal server error"),
                )

    async def render_error(
        self, route: Route, request: Request, ctx: Context | None, error: RequestError
    ) -> Response:
        if route.surface == "api":
            return JSONResponse(error.payload(), status_code=error.status)
        if error.status == 401:
            return navigate(request, f"{router_prefix(request)}/_obox/auth/login")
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
            return await self.renderer.page(ctx, "obox/home.html", "Obox")
        resolve_relation = partial(self.registry.resolve_relation, ctx=ctx, surface=route.surface)
        records = Records(Fields(ctx, resolve_relation, public=route.public), route.page.resource)
        if route.surface == "api":
            if route.method not in {"GET", "HEAD"} and route.action != "query":
                csrf_check(ctx.csrf_token, ctx.request.headers.get("X-CSRF-Token", ""))
            return await run_api(route, ctx, records)
        if route.action == "list":
            return await grid_route(route, ctx, self.renderer, records)
        if route.action == "read":
            item = await records.get(ctx.request.path_params["item_id"])
            data = (await records.serialize(route.page.resource, [item]))[0]
            declarations = {
                name: label
                for candidate in self.registry.routes
                if candidate.page is route.page and candidate.form is not None
                for name, label in candidate.form.inlines.items()
            }
            related = (
                await load_inlines(self.registry, records, declarations, item)
                if not route.public
                else []
            )
            return await self.renderer.page(
                ctx,
                "obox/detail.html",
                route.page.name.replace("_", " ").title(),
                record=data,
                inlines=[
                    (section.title, section.rows()) for section in related if section.children
                ],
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
