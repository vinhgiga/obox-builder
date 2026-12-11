import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import cast
from uuid import uuid4

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.responses import FileResponse, JSONResponse
from starlette.types import Receive, Scope, Send

from obox.apps.registry import INDEX_ROUTE, InstalledApp, Registry, Route
from obox.conf import Settings, settings
from obox.contrib.auth import AuthResult, csrf_check, login_user, read_principal
from obox.contrib.auth.apps import ADMIN_PATHS, LOGIN_PATH
from obox.contrib.auth.web import (
    account_route,
    administration,
    auth_route,
    authenticate_request,
    login_response,
    new_session,
)
from obox.contrib.comments.inbox import run_inbox
from obox.contrib.comments.service import remove_discussions
from obox.contrib.comments.web import FRAGMENT, comments_route, run_comments
from obox.contrib.files.web import serve_file
from obox.contrib.history.service import HistoryOrigin, prepare_history
from obox.contrib.history.web import history_route, records_history
from obox.core.errors import RequestError, forbidden, not_found, unauthorized
from obox.core.imports import import_object
from obox.db.base import Base
from obox.db.engine import make_engine
from obox.query.fields import Fields
from obox.resource.service import FinishWrite, Records
from obox.views import IndexView
from obox.web.api import api_contract, run_api
from obox.web.context import HOME_ROUTE, Context, router_prefix
from obox.web.forms import form_route, standalone_form_route
from obox.web.grid import grid_route
from obox.web.http import navigate
from obox.web.i18n import Localizer
from obox.web.render import Renderer

logger = logging.getLogger(__name__)
STATIC = Path(__file__).resolve().parent / "static"
RequestAuth = Callable[[Request, AsyncSession], Awaitable[AuthResult]]


class Obox:
    """Serve an Obox project directly or include its router in a FastAPI host."""

    def __init__(self, config: Settings | None = None, *, settings_module: str | None = None):
        self.config = config if config is not None else settings.get(settings_module)
        self.registry = Registry(self.config)
        auth = self.registry.auth_config
        self._request_auth: RequestAuth | None = None
        if auth is not None and auth.request_auth is not None:
            resolve = import_object(auth.request_auth)
            if not callable(resolve):
                raise TypeError(f"{auth.request_auth}: request_auth must be callable")
            self._request_auth = cast(RequestAuth, resolve)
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
            status = (
                {
                    "create": 201,
                    "file_create": 201,
                    "delete": 204,
                    "comment_create": 201,
                    "comment_delete": 204,
                    "comment_reaction": 204,
                    "comment_resolved": 204,
                }.get(route.action, 200)
                if api and not route.custom
                else 200
            )
            self.router.add_api_route(
                route.path,
                self.endpoint(route),
                methods=[route.method],
                name=HOME_ROUTE if route is INDEX_ROUTE else f"{route.method.lower()}_{route.path}",
                status_code=status,
                response_class=JSONResponse if api and status != 204 else Response,
                response_model=response_model,
                include_in_schema=api and route.action not in {"csrf", "login", "logout"},
                openapi_extra=extra,
            )
        if auth is not None and auth.login_router is not None:
            factory = import_object(auth.login_router)
            if not callable(factory):
                raise TypeError(f"{auth.login_router}: login_router must be callable")
            router = cast(Callable[[Obox], object], factory)(self)
            if not isinstance(router, APIRouter):
                raise TypeError(f"{auth.login_router}: login_router must return an APIRouter")
            self.router.include_router(router)

        self._app = FastAPI()
        self._app.include_router(self.router)
        self._app.add_api_route(
            "/", self.index_view(), methods=["GET"], name="index", include_in_schema=False
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self._app(scope, receive, send)

    async def sign_in(
        self, request: Request, response: Response | None = None, *, user_id: int
    ) -> Response:
        """Issue an Obox session after an application verifies a user's identity."""
        auth = self.registry.auth_config
        if auth is None or self._request_auth is not None:
            raise RuntimeError("sign_in requires Obox-managed sessions")
        cookie = Response()
        async with self.sessions.begin() as session:
            if self.engine.dialect.name == "sqlite":
                await session.execute(text("BEGIN IMMEDIATE"))
            user = await login_user(session, user_id)
            if user is None:
                raise HTTPException(401, "Sign in to continue")
            ctx = Context(request, session, None, path_prefix=router_prefix(request))
            if response is None:
                response = await login_response(ctx, auth, user)
            await new_session(ctx, cookie, self.config, user)
        response.headers.append("Set-Cookie", cookie.headers["Set-Cookie"])
        return response

    def index_view(
        self, view: type[IndexView] = IndexView
    ) -> Callable[[Request], Awaitable[Response]]:
        return self.endpoint(replace(INDEX_ROUTE, path="/", index_view=view))

    def endpoint(self, route: Route) -> Callable[[Request], Awaitable[Response]]:
        async def endpoint(request: Request) -> Response:
            request_id = uuid4().hex
            nonce = uuid4().hex
            request.state.obox_script_nonce = nonce
            request.state.obox_request_id = request_id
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
        locale = (
            self.renderer.localization.select(",".join(request.headers.getlist("Accept-Language")))
            if route.surface == "html"
            else self.renderer.localization.default
        )
        async with self.sessions() as session:
            try:
                writes_attachments = (
                    self.registry.files_enabled
                    and route.page is not None
                    and not route.custom
                    and route.action in {"create", "update", "delete"}
                    and route.method != "GET"
                )
                if self.engine.dialect.name == "sqlite" and (
                    writes_attachments
                    or (
                        route.page is None
                        and route.method == "POST"
                        and route.action in {"login", "reset_password", "admin_user"}
                    )
                    or records_history(self.registry, route)
                    or (
                        self.registry.comments_enabled
                        and route.method != "GET"
                        and not route.custom
                        and (
                            comments_route(route)
                            or route.action.startswith("notification_")
                            or route.action == "delete"
                            or (
                                route.page is not None
                                and route.action in {"create", "update"}
                                and bool(route.page.resource.inlines(route.action))
                            )
                            or (
                                route.action.startswith("file_")
                                and request.path_params.get("field") == "comments"
                            )
                        )
                    )
                ):
                    await session.execute(text("BEGIN IMMEDIATE"))
                ctx = Context(
                    request, session, None, path_prefix=router_prefix(request), locale=locale
                )
                if self._request_auth is not None:
                    identity = await self._request_auth(request, session)
                    ctx = replace(
                        ctx,
                        user=await read_principal(session, identity.user_id),
                        csrf_token=identity.csrf_token,
                    )
                elif self.registry.auth_enabled:
                    ctx = await authenticate_request(ctx)
                if not route.public:
                    if ctx.user is None:
                        raise unauthorized()
                    if not route.authenticated_only and not ctx.allows(route.permission):
                        raise forbidden()
                response = await self.dispatch(route, ctx, request_id)
                await session.commit()
                return response
            except RequestError as error:
                await session.rollback()
                return await self.render_error(route, request, ctx, locale, error)
            except IntegrityError:
                await session.rollback()
                return await self.render_error(
                    route,
                    request,
                    ctx,
                    locale,
                    RequestError(409, "CONFLICT", "Duplicate or invalid entry"),
                )
            except Exception:
                await session.rollback()
                logger.exception("Request %s failed", request_id)
                return await self.render_error(
                    route,
                    request,
                    ctx,
                    locale,
                    RequestError(500, "INTERNAL_ERROR", "Internal server error"),
                )

    async def render_error(
        self,
        route: Route,
        request: Request,
        ctx: Context | None,
        locale: Localizer,
        error: RequestError,
    ) -> Response:
        if route.surface == "api":
            return JSONResponse(error.payload(), status_code=error.status)
        if request.headers.get(FRAGMENT) == "true" and (
            comments_route(route) or route.action.startswith("notification_")
        ):
            payload = error.payload()
            payload["error"]["message"] = locale.gettext(str(error))
            return JSONResponse(payload, status_code=error.status)
        auth = self.registry.auth_config
        if error.status == 401 and auth is not None and auth.login_enabled:
            return navigate(request, f"{router_prefix(request)}{LOGIN_PATH}")
        if route.dashboard is not None and route.action == "dashboard_panel" and ctx is not None:
            from obox.contrib.analytics.web import dashboard_error

            return await dashboard_error(route, ctx, self.renderer, error.status)
        if ctx is not None:
            return await self.renderer.page(
                ctx,
                "obox/error.html",
                locale.gettext("Request failed"),
                route=route,
                error=str(error),
                status=error.status,
            )
        html = await self.renderer.fragment(
            "obox/error.html", locale=locale, error=locale.gettext(str(error))
        )
        return self.renderer.html(html, locale, status=error.status)

    def asset(self, route: Route, request: Request) -> FileResponse:
        directory = STATIC
        if route.action == "static":
            slug = request.path_params["app"]
            app = next((app for app in self.registry.apps if app.slug == slug), None)
            if app is None:
                raise not_found()
            directory = (app.path / "static" / app.label).resolve()
        file = (directory / request.path_params["asset"]).resolve()
        if not file.is_relative_to(directory) or not file.is_file():
            raise not_found()
        return FileResponse(file)

    async def dispatch(self, route: Route, ctx: Context, request_id: str) -> Response:
        if comments_route(route):
            return await run_comments(route, ctx, self.renderer)
        if route.page is None and route.action.startswith("notification_"):
            return await run_inbox(route, ctx, self.renderer)
        if route.dashboard is not None:
            from obox.contrib.analytics.web import dashboard_route

            return await dashboard_route(route, ctx, self.renderer, self.registry)
        if route.page is None:
            if route.action.startswith("file_"):
                return await serve_file(route, ctx, self.registry)
            if route.form is not None:
                return await standalone_form_route(route, ctx, self.renderer)
            if route.action in {"login", "logout", "csrf"}:
                return await auth_route(ctx, self.renderer, route.action, route.surface)
            if route.action in {"profile", "reset_password"}:
                return await account_route(route, ctx, self.renderer)
            if route.action in ADMIN_PATHS:
                return await administration(route, ctx, self.renderer)
            if route.app is not None:
                return await self.renderer.home(ctx, route)
            return await self.renderer.index(ctx, route.index_view)
        if route.action == "history" and not route.custom:
            return await history_route(route, ctx, self.renderer)
        resolve_relation = partial(self.registry.resolve_relation, ctx=ctx, surface=route.surface)
        prepare_write = None
        if self.registry.history_enabled or self.registry.comments_enabled:
            prepare_write = partial(self.prepare_record_write, route, request_id)
        records = Records(
            Fields(ctx, resolve_relation, public=route.public), route.page.resource, prepare_write
        )
        if route.surface == "api":
            if route.method not in {"GET", "HEAD"} and route.action != "query":
                csrf_check(ctx.csrf_token, ctx.request.headers.get("X-CSRF-Token", ""))
            return await run_api(route, ctx, records)
        if route.action == "list":
            return await grid_route(route, ctx, self.renderer, records)
        if (
            route.public
            and route.action == "create"
            and route.method == "GET"
            and not ctx.csrf_token
            and self._request_auth is None
        ):
            cookie = Response()
            csrf = await new_session(ctx, cookie, self.config)
            response = await form_route(
                route, replace(ctx, csrf_token=csrf), self.renderer, records
            )
            response.headers["Set-Cookie"] = cookie.headers["Set-Cookie"]
            return response
        return await form_route(route, ctx, self.renderer, records)

    async def prepare_record_write(
        self, route: Route, request_id: str, records: Records, action: str, item: Base | None
    ) -> tuple[Base | None, FinishWrite | None]:
        if action == "delete" and self.registry.comments_enabled:
            assert item is not None
            record = str(getattr(item, records.resource.pk.name))
            if self.engine.dialect.name == "postgresql":
                item = await records.get(record, lock=True)
            await remove_discussions(
                records.ctx, records.resource, record, files=self.registry.files_enabled
            )
        if self.registry.history_enabled:
            origin = HistoryOrigin(
                request_id, "public" if route.public else "api" if route.surface == "api" else "ui"
            )
            return await prepare_history(records, action, item, origin=origin)
        return item, None
