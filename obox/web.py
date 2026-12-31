from __future__ import annotations

from types import ModuleType
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, cast

if TYPE_CHECKING:
    from .core import Settings
    from .views import RouteSpec
import json
import logging
import re
import secrets
import time
from collections import defaultdict, deque
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager

from fastapi import APIRouter as FastAPIRouter
from fastapi import Depends, FastAPI, Request
from fastapi import HTTPException as APIException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy import Index, Table, UniqueConstraint, event, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from starlette.exceptions import HTTPException
from starlette.middleware.body_limit import RequestBodyLimitMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import Response

from .assets import Assets, mount_assets, route_url, static_url
from .auth import LOGIN, AuthRoute, Permission, RolePermission, User, UserRole, login
from .core import ConflictError, Context, Registry, ValidationError, call, codes, current
from .files import Attachment
from .i18n import gettext_noop
from .views import SAFE_METHODS, field_names

FORM_TYPES = ("application/x-www-form-urlencoded", "multipart/form-data")
_UNSET: Any = object()


def redirect(ctx: Context, url: str):
    return ctx.redirect(url)


def _wants_json(request: Request) -> bool:
    if getattr(request.state, "obox_api", False):
        return True
    accept = request.headers.get("accept", "").lower()
    return "application/json" in accept and "text/html" not in accept


def _coerce_response(result: Any) -> Response:
    if isinstance(result, Response):
        return result
    if result is None:
        return Response(status_code=204)
    if isinstance(result, str):
        return HTMLResponse(result)
    if isinstance(result, (dict, list)):
        return JSONResponse(result)
    raise TypeError(f"Unsupported route return value: {type(result).__name__}")


def duplicate_fields(reg: Registry, exc: IntegrityError) -> list[str]:
    original = exc.orig
    message = str(original)
    match = re.search(r"UNIQUE constraint failed: (.+)", message)
    columns: list[tuple[str, str]] = []
    if match:
        for name in match[1].split(", "):
            table, separator, column = name.rpartition(".")
            if separator:
                columns.append((table.strip('"`[] '), column.strip('"`[] ')))
    else:
        original = getattr(original, "__cause__", None) or original
        diagnostic = getattr(original, "diag", None)
        constraint_name = getattr(original, "constraint_name", None) or getattr(
            diagnostic, "constraint_name", None
        )
        table_name = getattr(original, "table_name", None) or getattr(
            diagnostic, "table_name", None
        )
        for model in reg.database.models.values():
            if table_name and model.__tablename__ != table_name:
                continue
            table = cast("Table", model.__table__)
            constraints: list[UniqueConstraint | Index] = [
                c for c in table.constraints if isinstance(c, UniqueConstraint)
            ]
            constraints.extend(i for i in table.indexes if i.unique)
            for constraint in constraints:
                if constraint.name == constraint_name:
                    columns.extend((table.name, column.name) for column in constraint.columns)
                    break
            if columns:
                break
    fields: list[str] = []
    for table_name, column_name in columns:
        model = reg.database.models.get(table_name)
        if model and column_name in model.__table__.columns:
            fields.append(column_name)
    return list(dict.fromkeys(fields)) if len(fields) == len(columns) else []


async def identify(ctx: Context):
    s = ctx.request.session
    s.setdefault("csrf", secrets.token_urlsafe())
    if s.get("uid") and time.time() - s["start"] < ctx.settings.SESSION_MAX:
        user = await ctx.db.get(User, s["uid"])
        if user and user.is_active and user.session_version == s["version"]:
            if time.time() - s.get("active", 0) >= ctx.settings.SESSION_IDLE / 2:
                s["active"] = time.time()
            ctx.user = user
            ctx.grants = set(
                await ctx.db.scalars(
                    select(Permission.code)
                    .join(RolePermission)
                    .join(UserRole, UserRole.role_id == RolePermission.role_id)
                    .where(UserRole.user_id == user.id)
                )
            )


def _account_error(ctx: Context, name: str, message: str, **context: Any) -> Response:
    if _wants_json(ctx.request) or ctx.hx:
        raise HTTPException(422, message)
    return HTMLResponse(
        ctx.render(name + ".html", error=ctx.locale.gettext(message), **context),
        422,
    )


async def account(ctx: Context, name: str):
    s = ctx.request.session
    if name == "login":
        if ctx.request.method == "POST":
            if not ctx.reg.auth_backend.password_form:
                raise HTTPException(403)
            username = ctx.text("username")
            throttle(ctx, "login", 30)
            throttle(ctx, ("login", username), 8)
            user = await ctx.reg.auth_backend.authenticate(ctx, username, ctx.text("password"))
            if not user or not user.is_active:
                return _account_error(
                    ctx,
                    name,
                    gettext_noop("Invalid username or password"),
                    username=username,
                )
            return await login(ctx, user, ctx.params.get("next", ""))
        return HTMLResponse(ctx.render("login.html", error=None, username=""))
    if name == "logout":
        ctx.user.session_version += 1
        s.clear()
        return redirect(ctx, ctx.url("login"))
    if name == "password":
        backend = ctx.reg.auth_backend
        if not backend.can_change_password or not ctx.user.has_password:
            raise HTTPException(404)
        if ctx.request.method == "POST":
            throttle(ctx, "password", 8, user=True)
            if not isinstance(ctx.user, User):
                raise HTTPException(404)
            user = ctx.user
            if not await backend.authenticate(ctx, user.username, ctx.text("old")):
                return _account_error(ctx, name, gettext_noop("Current password is incorrect"))
            password = ctx.text("password")
            errors = await ctx.check_password(password, user)
            if errors:
                return _account_error(ctx, name, " ".join(errors))
            await backend.set_password(ctx, user, password)
            user.session_version += 1
            s.clear()
            return redirect(ctx, ctx.url("login"))
        return HTMLResponse(ctx.render("password.html", error=None))
    return HTMLResponse(ctx.render(name + ".html"))


def throttle(ctx: Context, key: Any, limit: int, *, user: bool = False):
    state = ctx.request.app.state
    ip = ctx.request.client.host if ctx.request.client else ""
    bucket = (ctx.user.id if user else ip, key)
    now = time.monotonic()
    while state.expiry and state.expiry[0][0] <= now:
        _, old = state.expiry.popleft()
        state.hits[old] -= 1
        if not state.hits[old]:
            del state.hits[old]
    if state.hits[bucket] >= limit:
        raise HTTPException(429)
    state.hits[bucket] += 1
    state.expiry.append((now + 60, bucket))


async def download(ctx: Context):
    file = await ctx.db.get(Attachment, ctx.request.path_params["id"])
    if not file:
        raise HTTPException(404)
    from .screens import prepare_queryset
    from .uploads import is_attachment

    model = ctx.database.models.get(file.root_table)
    owner = ctx.database.models.get(file.owner_table)
    if not model or not owner or not is_attachment(owner, file.field):
        raise HTTPException(404)
    allowed = False
    for spec in ctx.reg.routes.values():
        view = spec.view
        if (
            spec.action not in ("read", "update")
            or getattr(view, "model", None) is not model
            or not ctx.has_perm(spec.perm)
        ):
            continue
        if (
            owner is model
            and file.owner_id == file.root_id
            and file.field in (field_names(view) or ())
        ):
            test = model.id == file.owner_id
        else:
            relations = [
                getattr(model, i.relation)
                for i in view.inlines
                if file.field in i.fields
                and getattr(model, i.relation).property.mapper.class_ is owner
            ]
            if not relations:
                continue

            test = or_(
                *(rel.any((owner.id == file.owner_id) & ctx.scope(owner)) for rel in relations)
            )
        allowed = True
        ctx.spec = spec
        ctx.request.path_params["id"] = file.root_id
        await prepare_queryset(ctx)
        if await ctx.db.scalar(ctx.queryset.where(model.id == file.root_id, test)):
            break
    else:
        raise HTTPException(404 if allowed else 403)
    preview = file.image_type if "preview" in ctx.request.query_params else None
    return FileResponse(
        ctx.settings.MEDIA_ROOT / file.storage_key,
        filename=file.filename,
        media_type=preview or "application/octet-stream",
        content_disposition_type="inline" if preview else "attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )


def navigation(ctx: Context):
    ctx.tabs = {}
    for app, config in ctx.reg.apps.items():
        tabs: list[tuple[str, list[RouteSpec]]] = []
        for tab in config.tabs:
            links = [
                spec
                for name in tab.routes
                if (
                    (spec := ctx.reg.routes[name]).action in ("list", "calendar", "view")
                    or (
                        spec.handler is not None
                        and "GET" in spec.methods
                        and "{" not in spec.path
                    )
                )
                and ctx.has_perm(spec.perm)
            ]
            if links:
                tabs.append((tab.title, links))
        if tabs:
            ctx.tabs[app] = tabs


async def _verify_csrf(ctx: Context) -> None:
    req = ctx.request
    content_type = req.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    is_form = not content_type or content_type in FORM_TYPES
    if is_form:
        ctx.form = await req.form()
    token: object = req.headers.get("X-CSRF-Token") or (ctx.form.get("csrf", "") if is_form else "")
    if not isinstance(token, str) or not secrets.compare_digest(
        token.encode(), req.session["csrf"].encode()
    ):
        raise HTTPException(403, gettext_noop("Invalid request token"))


@asynccontextmanager
async def _context_scope(request: Request) -> AsyncGenerator[Context, None]:
    reg: Registry = request.app.state.registry
    async with reg.database.session() as db:
        ctx = Context(reg, db, request)
        request.state.obox_ctx = ctx
        event.listen(db.sync_session, "after_flush", ctx.collect)
        token = current.set(ctx)
        committed = False
        try:
            yield ctx
            if not ctx.memo.get("_rollback"):
                await db.commit()
                committed = True
        finally:
            if not committed:
                if ctx.memo.get("signed_in"):
                    request.session.clear()
                await db.rollback()
                for f in ctx.created:
                    f.unlink(missing_ok=True)
            current.reset(token)
            await request.close()
        if committed:
            for key in db.info.get("removed_files", []):
                (ctx.settings.MEDIA_ROOT / key).unlink(missing_ok=True)
            for f in ctx.removed:
                f.unlink(missing_ok=True)


async def _run_request(
    request: Request,
    action: Callable[[Context], Awaitable[Response]],
    *,
    name: str,
    api: bool = False,
) -> Response:
    if api:
        request.state.obox_api = True
    try:
        async with _context_scope(request) as ctx:
            response = await action(ctx)
            if response.status_code >= 400:
                ctx.memo["_rollback"] = True
                if api:
                    response.headers.setdefault("Cache-Control", "no-store")
                return response
    except (
        HTTPException,
        RequestValidationError,
        IntegrityError,
        StaleDataError,
        ValidationError,
        ConflictError,
    ):
        raise
    except Exception:
        logging.getLogger(__name__).exception("Request failed for %s", name)
        raise
    if ctx.events:
        topics = await ctx.notify()
        response.headers["HX-Trigger"] = json.dumps(topics)
    if ctx.settings.DEBUG:
        response.headers["X-Obox-Queries"] = str(ctx.queries)
    response.headers.setdefault("Cache-Control", "no-store")
    return response


async def get_context(request: Request) -> AsyncIterator[Context]:
    existing = cast("Context | None", getattr(request.state, "obox_ctx", None))
    if existing is not None:
        yield existing
        return
    async with _context_scope(request) as ctx:
        if request.method not in SAFE_METHODS:
            ctx.db.info["written"] = True
        await identify(ctx)
        yield ctx
    if ctx.events:
        await ctx.notify()


CurrentContext = Annotated[Context, Depends(get_context)]


def require(perm: object = LOGIN) -> Callable[[CurrentContext], None]:
    list(codes(perm))

    def check(ctx: CurrentContext) -> None:
        if not ctx.has_perm(perm):
            if not ctx.user.id:
                raise HTTPException(401, gettext_noop("Authentication required"))
            raise HTTPException(403)

    return check


class OboxRoute(APIRoute):
    """FastAPI APIRoute with Obox transactional Context, auth, CSRF, and JSON errors."""

    perm: ClassVar[object] = LOGIN
    csrf: ClassVar[bool] = True
    api: ClassVar[bool] = True

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()
        perm = self.perm
        csrf = self.csrf
        api = self.api
        route_name = self.name

        async def handler(request: Request) -> Response:
            async def run(ctx: Context) -> Response:
                unsafe = request.method not in SAFE_METHODS
                if unsafe:
                    ctx.db.info["written"] = True
                await identify(ctx)
                if not ctx.has_perm(perm):
                    if not ctx.user.id:
                        if _wants_json(request):
                            raise HTTPException(401, gettext_noop("Authentication required"))
                        return redirect(ctx, ctx.url("login", next=request.url.path))
                    raise HTTPException(403)
                if unsafe and csrf:
                    await _verify_csrf(ctx)
                return await original(request)

            return await _run_request(request, run, name=route_name, api=api)

        return handler


class APIRouter(FastAPIRouter):
    """FastAPI APIRouter with Obox transactional Context, RBAC, CSRF, and JSON errors."""

    def __init__(
        self,
        *,
        perm: object = _UNSET,
        csrf: bool | None = None,
        api: bool | None = None,
        route_class: type[APIRoute] = OboxRoute,
        **kwargs: Any,
    ):
        if not issubclass(route_class, OboxRoute):
            raise TypeError("route_class must be an OboxRoute subclass")
        attrs: dict[str, Any] = {}
        if perm is not _UNSET:
            list(codes(perm))
            attrs["perm"] = perm
        if csrf is not None:
            if not isinstance(cast("object", csrf), bool):
                raise TypeError("csrf must be a bool")
            attrs["csrf"] = csrf
        if api is not None:
            if not isinstance(cast("object", api), bool):
                raise TypeError("api must be a bool")
            attrs["api"] = api
        configured = type(route_class.__name__, (route_class,), attrs) if attrs else route_class
        super().__init__(route_class=configured, **kwargs)


async def dispatch(ctx: Context, name: str, spec: RouteSpec | None, route: AuthRoute | None = None):
    from .screens import screen

    req = ctx.request
    unsafe = req.method not in SAFE_METHODS
    if unsafe or route:
        ctx.db.info["written"] = True
    await identify(ctx)
    perm = spec.perm if spec else None if name == "login" or route else LOGIN
    if not ctx.has_perm(perm):
        if not ctx.user.id:
            if _wants_json(req):
                raise HTTPException(401, gettext_noop("Authentication required"))
            return redirect(ctx, ctx.url("login", next=req.url.path))
        raise HTTPException(403)
    check_csrf = route.csrf if route else spec.csrf if spec else True
    if unsafe:
        if check_csrf:
            await _verify_csrf(ctx)
        elif route:
            content_type = req.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if not content_type or content_type in FORM_TYPES:
                ctx.form = await req.form()
    if route:
        return await route.handler(ctx)
    navigation(ctx)
    if spec:
        ctx.spec = spec
        if spec.handler is not None:
            return _coerce_response(await call(spec.handler, ctx))
        if perm is None and ctx.form:
            throttle(ctx, spec.name, getattr(spec.view, "rate_limit", 5))
            if ctx.form.get("website"):
                raise HTTPException(422)
        return await screen(ctx)
    if name in ("login", "logout", "password", "profile"):
        return await account(ctx, name)
    if name == "obox.files.read":
        return await download(ctx)
    if name == "home":
        apps = [(app, ctx.reg.apps[app].name or app.replace("_", " ").title()) for app in ctx.tabs]
        return HTMLResponse(ctx.render("index.html", apps=apps))
    for app, tabs in ctx.tabs.items():
        if name == app:
            return redirect(ctx, ctx.url(tabs[0][1][0].name))
    raise HTTPException(403)


def create_app(settings: Settings | ModuleType):
    reg = Registry(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        await reg.database.dispose()

    app = FastAPI(openapi_url=None, lifespan=lifespan)
    app.state.registry = reg
    app.state.route_params = {}

    app.add_middleware(RequestBodyLimitMiddleware, max_body_size=reg.settings.MAX_REQUEST_SIZE)

    @app.middleware("http")
    async def headers(request: Request, call_next: Any):
        locale = reg.localization.select(request.headers.get("Accept-Language", ""))
        request.state.obox_locale = locale
        response = await call_next(request)
        response.headers.update(
            {
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "same-origin",
                "X-Frame-Options": "DENY",
            }
        )
        if isinstance(request.scope.get("endpoint"), Assets):
            response.headers.setdefault("Cache-Control", "no-store")
            return response
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers.setdefault("Cache-Control", "private, no-cache")
        response.headers["Content-Language"] = locale.language
        vary = [value.strip() for value in response.headers.get("Vary", "").split(",") if value]
        if "accept-language" not in (value.lower() for value in vary):
            vary.append("Accept-Language")
        response.headers["Vary"] = ", ".join(vary)
        return response

    def track(*args: Any):
        ctx = current.get(None)
        if ctx:
            ctx.queries += 1

    if reg.settings.DEBUG:
        for engine in reg.database.engines.values():
            event.listen(engine.sync_engine, "before_cursor_execute", track)
    app.state.hits = defaultdict(int)
    app.state.expiry = deque()
    app.add_middleware(
        SessionMiddleware,
        secret_key=reg.settings.SECRET_KEY,
        max_age=reg.settings.SESSION_IDLE,
        https_only=not reg.settings.DEBUG,
    )
    mount_assets(app, reg.settings.DEBUG, reg.settings.STATIC_BASE_URL)

    def mount(
        path: str,
        name: str,
        methods: list[str] | tuple[str, ...],
        spec: RouteSpec | None = None,
        route: AuthRoute | None = None,
    ):
        async def endpoint(request: Request):
            return await _run_request(
                request,
                lambda ctx: dispatch(ctx, name, spec, route),
                name=name,
                api=bool(spec and spec.api),
            )

        app.add_api_route(
            path,
            endpoint,
            methods=list(methods),
            name=name,
            response_class=Response if spec and spec.handler is not None else HTMLResponse,
        )

    mount("/", "home", ["GET"])
    mount("/auth/login", "login", ["GET", "POST"])
    mount("/auth/logout", "logout", ["POST"])
    mount("/auth/password", "password", ["GET", "POST"])
    mount("/auth/profile", "profile", ["GET"])
    mount("/_files/{id:int}", "obox.files.read", ["GET"])
    for label in reg.apps:
        mount("/" + label, label, ["GET"])
    for spec in sorted(
        reg.routes.values(),
        key=lambda s: ("{" in s.path, s.path.count("{"), -s.path.count("/")),
    ):
        path = spec.path.replace("{id}", "{id:int}")
        mount(path, spec.name, spec.methods, spec)
        if spec.handler is None and (nodes := reg.nodes.get(spec.view)):
            methods = ["GET"]
            if any(getattr(c, "onclick", None) for c in nodes.values()):
                methods.append("POST")
            mount(path + "/_c/{component}", spec.name + ".component", methods, spec)
            mount(path + "/_c/{component}/options", spec.name + ".options", ["GET"], spec)
        if spec.handler is None and reg.actions.get(spec.view):
            mount(path + "/_a/{action}", spec.name + ".action", ["POST"], spec)

    for route in reg.auth_backend.routes():
        path = "/auth/" + route.path
        if (
            not all(part and part not in (".", "..") for part in route.path.split("/"))
            or any(c in route.path for c in "?#{}\\")
            or not route.methods
            or not set(route.methods) <= {"GET", "POST"}
            or any(
                getattr(r, "path", None) == path or getattr(r, "name", None) == route.name
                for r in app.routes
            )
        ):
            raise ValueError(f"Invalid or conflicting auth route: {path}")
        mount(path, route.name, route.methods, route=route)

    def _render_error(
        request: Request,
        status_code: int,
        message: str,
        *,
        field: str | None = None,
        errors: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Response:
        locale = getattr(request.state, "obox_locale", reg.localization.default)
        if _wants_json(request):
            payload: dict[str, Any] = {"detail": message}
            if field is not None:
                payload["field"] = field
            if errors:
                payload["errors"] = errors
            response = JSONResponse(payload, status_code, headers=headers)
            response.headers.setdefault("Cache-Control", "no-store")
            return response

        def url_for(name: str, **kw: str):
            return route_url(request, name, str(app.url_path_for(name, **kw)))

        html = reg.env.get_template("error.html").render(
            locale=locale,
            _=locale.gettext,
            status=status_code,
            message=message,
            field=field,
            errors=errors or {},
            fragment=request.headers.get("HX-Request"),
            favicon=static_url(request, reg.settings.FAVICON or ""),
            url_for=url_for,
        )
        return HTMLResponse(html, status_code, headers=headers)

    @app.exception_handler(HTTPException)
    async def error(request: Request, exc: HTTPException):
        if isinstance(request.scope.get("endpoint"), Assets) or request.url.path.startswith(
            request.scope.get("root_path", "") + "/static/v/"
        ):
            response = HTMLResponse("", exc.status_code, headers=exc.headers)
            response.headers["Cache-Control"] = "no-store"
            return response
        locale = getattr(request.state, "obox_locale", reg.localization.default)
        detail = cast("str | dict[str, object]", exc.detail)
        field = None
        if isinstance(detail, dict) and {"field", "message"} <= detail.keys():
            field, message = str(detail["field"]), str(detail["message"])
        else:
            message = locale.gettext(str(detail))
        return _render_error(
            request,
            exc.status_code,
            message,
            field=field,
            headers=dict(exc.headers) if exc.headers else None,
        )

    @app.exception_handler(ValidationError)
    async def validation_error(request: Request, exc: ValidationError):
        return _render_error(
            request,
            422,
            exc.message,
            field=exc.field,
            errors=exc.errors if len(exc.errors) > 1 else None,
        )

    @app.exception_handler(ConflictError)
    async def conflict_error(request: Request, exc: ConflictError):
        return _render_error(request, 409, exc.message)

    @app.exception_handler(StaleDataError)
    async def stale_error(request: Request, exc: StaleDataError):
        locale = getattr(request.state, "obox_locale", reg.localization.default)
        return _render_error(
            request,
            409,
            locale.gettext(
                gettext_noop("This record was modified elsewhere. Please reload and try again.")
            ),
        )

    @app.exception_handler(IntegrityError)
    async def conflict(request: Request, exc: IntegrityError):
        if fields := duplicate_fields(reg, exc):
            locale = getattr(request.state, "obox_locale", reg.localization.default)
            message = locale.gettext(gettext_noop("This value already exists."))
            if len(fields) == 1:
                return await error(
                    request, APIException(422, {"field": fields[0], "message": message})
                )
            return await error(request, HTTPException(422, message))
        return await error(
            request, HTTPException(422, gettext_noop("Data already exists or is in use."))
        )

    return app
