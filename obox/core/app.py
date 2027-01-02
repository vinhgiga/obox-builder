"""Starlette 1.x ASGI app factory, middleware stack, and error rendering (§3.2, §7, §29)."""

from __future__ import annotations

import inspect
import json
import logging
import re
from collections import defaultdict, deque
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from types import ModuleType
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlencode

from sqlalchemy import Index, Table, UniqueConstraint, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route

from obox.core.context import Context
from obox.core.middleware import attach_query_tracker
from obox.core.pipeline import LOGIN, Endpoint, execute_request, is_safe_redirect, wants_json
from obox.core.registry import Registry
from obox.data.service import ProtectedDeleteError
from obox.infra.assets import route_url, static_url
from obox.infra.i18n import gettext_noop
from obox.infra.runtime import ConflictError, FilterError, ValidationError, call, import_string
from obox.infra.settings import Settings

if TYPE_CHECKING:
    from fastapi import FastAPI


def redirect(ctx: Context, url: str) -> HTMLResponse | Response:
    return ctx.redirect(url)


def duplicate_fields(reg: Registry, exc: IntegrityError) -> list[str]:
    original = exc.orig
    match = re.search(r"UNIQUE constraint failed: (.+)", str(original))
    columns: list[tuple[str, str]] = []
    if match:
        for name in match[1].split(", "):
            table, sep, column = name.rpartition(".")
            if sep:
                columns.append((table.strip('"`[] '), column.strip('"`[] ')))
    else:
        original = getattr(original, "__cause__", None) or original
        diag = getattr(original, "diag", None)
        cname = getattr(original, "constraint_name", None) or getattr(diag, "constraint_name", None)
        tname = getattr(original, "table_name", None) or getattr(diag, "table_name", None)
        for model in reg.database.models.values():
            if tname and model.__tablename__ != tname:
                continue
            table_obj = cast("Table", model.__table__)
            constraints: list[UniqueConstraint | Index] = [
                *[c for c in table_obj.constraints if isinstance(c, UniqueConstraint)],
                *(i for i in table_obj.indexes if i.unique),
            ]
            for c in constraints:
                if c.name == cname:
                    columns.extend((table_obj.name, col.name) for col in c.columns)
                    break
            if columns:
                break
    out = [
        col_name
        for tbl, col_name in columns
        if (m := reg.database.models.get(tbl)) and col_name in m.__table__.columns
    ]
    return list(dict.fromkeys(out)) if len(out) == len(columns) else []


async def _set_language_ep(ctx: Context) -> Response:
    lang = ctx.text("language").strip() or ctx.params.get("lang", "").strip()
    next_url = ctx.text("next").strip() or ctx.params.get("next", "").strip()
    if lang and ctx.reg.localization.get(lang):
        if ctx.session is not None:
            ctx.session["language"] = lang
        if getattr(ctx.user, "id", None) and hasattr(ctx.user, "language"):
            ctx.user.language = lang
    resp = ctx.redirect(next_url if is_safe_redirect(next_url) else "/")
    if lang and ctx.reg.localization.get(lang):
        resp.set_cookie(
            "obox_lang",
            lang,
            max_age=365 * 86400,
            httponly=False,
            samesite="lax",
            secure=not ctx.settings.DEBUG,
        )
    return resp


async def _js_catalog_ep(ctx: Context) -> Response:
    payload = f"window.OBOX_I18N = {json.dumps(ctx.locale.catalog_dict(), ensure_ascii=False)};"
    return Response(payload, media_type="application/javascript; charset=utf-8")


async def _home_ep(ctx: Context) -> Response:
    ctx.build_navigation()
    apps = [
        (app, ctx.reg.apps[app].label or ctx.reg.apps[app].name or app.replace("_", " ").title())
        for app in ctx.tabs
        if app in ctx.reg.apps
    ]
    return HTMLResponse(ctx.render("index.html", apps=apps))


def _app_index_ep(app_label: str) -> Any:
    async def handle(ctx: Context) -> Response:
        ctx.build_navigation()
        if tabs := ctx.tabs.get(app_label):
            return ctx.redirect(ctx.url(tabs[0][1][0].name))
        raise HTTPException(403)

    return handle


class OboxApp(Starlette):
    def __init__(self, registry: Registry, **kwargs: Any) -> None:
        self._mounted_subapps: list[Any] = []
        self.registry = registry

        @asynccontextmanager
        async def combined_lifespan(app: OboxApp) -> AsyncGenerator[None, None]:
            async with AsyncExitStack() as stack:
                for cfg_cls in registry.apps.values():
                    await call(cfg_cls().startup, app)
                for sub in self._mounted_subapps:
                    if sub_life := getattr(getattr(sub, "router", None), "lifespan_context", None):
                        await stack.enter_async_context(sub_life(sub))
                yield
                await registry.database.dispose()

        super().__init__(debug=registry.settings.DEBUG, lifespan=combined_lifespan, **kwargs)
        self.state.registry = registry
        self.state.static_resolver = registry.static_resolver
        self.state.route_params = {}
        self.state.hits = defaultdict(int)
        self.state.expiry = deque()

    def mount_fastapi(self, path: str, api_app: FastAPI, *, name: str | None = None) -> None:
        api_app.state.registry = self.registry
        self._mounted_subapps.append(api_app)
        self.mount(path, api_app, name=name)

    def include_router(self, router: Any, **kwargs: Any) -> None:
        from fastapi import FastAPI

        sub = FastAPI(openapi_url=None)
        sub.state.registry = self.registry
        sub.include_router(router, **kwargs)
        self._mounted_subapps.append(sub)
        self.router.routes.extend(sub.routes)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if (
            self._mounted_subapps
            and scope.get("type") == "http"
            and "fastapi_middleware_astack" not in scope
        ):
            async with AsyncExitStack() as stack:
                scope["fastapi_middleware_astack"] = stack
                await super().__call__(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


def _apply_middleware(app: OboxApp, reg: Registry) -> None:
    entries: list[Any] = [*reg.settings.MIDDLEWARE, *(m for p in reg.plugins for m in p.middleware)]
    for entry in reversed(entries):
        cls_spec, opts = (
            cast("tuple[Any, dict[str, Any]]", entry) if isinstance(entry, tuple) else (entry, {})
        )
        mw_cls = import_string(cls_spec) if isinstance(cls_spec, str) else cls_spec
        kw = dict(opts)
        try:
            if "reg" in inspect.signature(mw_cls.__init__).parameters:
                kw["reg"] = reg
        except (ValueError, TypeError):
            pass
        app.add_middleware(mw_cls, **kw)


def _render_error(
    app: OboxApp,
    reg: Registry,
    request: Request,
    status_code: int,
    message: str,
    *,
    field: str | None = None,
    errors: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> Response:
    locale = getattr(request.state, "obox_locale", reg.localization.default)
    if wants_json(request):
        payload: dict[str, Any] = {"detail": message}
        if field is not None:
            payload["field"] = field
        if errors:
            payload["errors"] = errors
        resp = JSONResponse(payload, status_code, headers=headers)
        resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    def url_for_err(name: str, **kw: Any) -> str:
        if name in ("static", "project_static") and "path" in kw:
            resolved = reg.static_resolver.url(
                str(kw.pop("path")), root_path=request.scope.get("root_path", "")
            )
            return resolved + (
                ("&" if "?" in resolved else "?") + urlencode(kw, doseq=True) if kw else ""
            )
        return route_url(request, name, str(app.url_path_for(name, **kw)))

    html = reg.env.get_template("error.html").render(
        locale=locale,
        _=locale.gettext,
        status=status_code,
        message=message,
        field=field,
        errors=errors or {},
        fragment=bool(request.headers.get("HX-Request")),
        favicon=static_url(request, reg.settings.FAVICON or ""),
        url_for=url_for_err,
    )
    return HTMLResponse(html, status_code, headers=headers)


def _build_exception_handlers(app_ref: list[OboxApp], reg: Registry) -> dict[Any, Any]:
    async def handle_exc(request: Request, exc: Exception) -> Response:
        locale = getattr(request.state, "obox_locale", reg.localization.default)
        app = app_ref[0]
        if isinstance(exc, HTTPException):
            detail = cast("str | dict[str, object]", exc.detail)
            field_name, msg = (
                (str(detail["field"]), str(detail["message"]))
                if isinstance(detail, dict) and {"field", "message"} <= detail.keys()
                else (None, locale.gettext(str(detail)))
            )
            return _render_error(
                app,
                reg,
                request,
                exc.status_code,
                msg,
                field=field_name,
                headers=dict(exc.headers) if exc.headers else None,
            )
        if isinstance(exc, FilterError):
            return _render_error(app, reg, request, 400, locale.gettext(exc.message, **exc.values))
        if isinstance(exc, ValidationError):
            return _render_error(
                app,
                reg,
                request,
                422,
                exc.message,
                field=exc.field,
                errors=exc.errors if len(exc.errors) > 1 else None,
            )
        if isinstance(exc, (ConflictError, ProtectedDeleteError)):
            return _render_error(app, reg, request, 409, exc.message)
        if isinstance(exc, StaleDataError):
            return _render_error(
                app,
                reg,
                request,
                409,
                locale.gettext(
                    gettext_noop("This record was modified elsewhere. Please reload and try again.")
                ),
            )
        if isinstance(exc, IntegrityError):
            if dup := duplicate_fields(reg, exc):
                return _render_error(
                    app,
                    reg,
                    request,
                    422,
                    locale.gettext(gettext_noop("This value already exists.")),
                    field=dup[0] if len(dup) == 1 else None,
                )
            return _render_error(
                app,
                reg,
                request,
                422,
                locale.gettext(gettext_noop("Data already exists or is in use.")),
            )
        logging.getLogger("obox.error").error("Unhandled server error", exc_info=exc)
        msg = (
            f"{type(exc).__name__}: {exc}"
            if reg.settings.DEBUG
            else locale.gettext(gettext_noop("An unexpected error occurred."))
        )
        return _render_error(app, reg, request, 500, msg)

    handlers: dict[Any, Any] = dict.fromkeys(
        (
            HTTPException,
            FilterError,
            ValidationError,
            ConflictError,
            ProtectedDeleteError,
            StaleDataError,
            IntegrityError,
            Exception,
        ),
        handle_exc,
    )
    try:
        from fastapi.encoders import jsonable_encoder
        from fastapi.exceptions import RequestValidationError

        async def fastapi_val(request: Request, exc: Exception) -> Response:
            return JSONResponse(
                {"detail": jsonable_encoder(cast("RequestValidationError", exc).errors())},
                422,
                headers={"Cache-Control": "no-store"},
            )

        handlers[RequestValidationError] = fastapi_val
    except ImportError:
        pass
    return handlers


def create_app(settings: Settings | ModuleType) -> OboxApp:
    reg = Registry(settings)

    async def health(request: Request) -> Response:
        try:
            async with reg.database.session("default") as db:
                await db.execute(text("SELECT 1"))
            return JSONResponse({"status": "ok"})
        except Exception:  # noqa: BLE001
            return JSONResponse({"status": "error"}, status_code=503)

    all_endpoints: list[Endpoint] = [
        Endpoint("/", "home", ("GET",), _home_ep, LOGIN),
        Endpoint("/i18n/set-language", "set_language", ("POST",), _set_language_ep, None),
        Endpoint("/i18n/catalog.js", "js_catalog", ("GET",), _js_catalog_ep, None),
        *(
            Endpoint("/" + app_label, app_label, ("GET",), _app_index_ep(app_label), LOGIN)
            for app_label in reg.apps
        ),
        *reg.endpoints,
    ]
    all_endpoints.sort(key=lambda ep: ("{" in ep.path, ep.path.count("{"), -ep.path.count("/")))

    def _make_route(ep: Endpoint) -> Route:
        async def handle(request: Request) -> Response:
            return await execute_request(request, ep)

        return Route(ep.path, handle, methods=list(ep.methods), name=ep.name)

    routes: list[Route | Mount] = [
        Route("/health", health, methods=["GET"], name="health"),
        *(_make_route(ep) for ep in all_endpoints),
        *reg.custom_routes,
    ]
    app_ref: list[OboxApp] = []
    app = OboxApp(reg, routes=routes, exception_handlers=_build_exception_handlers(app_ref, reg))
    app_ref.append(app)
    attach_query_tracker(reg)
    _apply_middleware(app, reg)
    return app
