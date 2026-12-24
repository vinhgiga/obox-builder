from __future__ import annotations

from types import ModuleType
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from fastapi import FastAPI, Request

    from .core import Context, Registry, Settings
    from .views import RouteSpec
import json
import re
import secrets
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi import HTTPException as APIException
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from sqlalchemy import Index, Table, UniqueConstraint, event, select
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException
from starlette.middleware.sessions import SessionMiddleware

from .assets import Assets, mount_assets, route_url, static_url
from .auth import LOGIN, Permission, RolePermission, User, UserRole
from .core import Context, Registry, current
from .db import utcnow
from .files import Attachment
from .i18n import gettext_noop


def redirect(ctx: Context, url: str):
    if ctx.hx and not ctx.request.headers.get("HX-Boosted"):
        return HTMLResponse("", headers={"HX-Redirect": url})
    return RedirectResponse(url, 303)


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
        user = await ctx.db.get(ctx.reg.user_model, s["uid"])
        if user and user.is_active and user.session_version == s["version"]:
            ctx.user = user
            ctx.grants = set(
                await ctx.db.scalars(
                    select(Permission.code)
                    .join(RolePermission)
                    .join(UserRole, UserRole.role_id == RolePermission.role_id)
                    .where(UserRole.user_id == user.id)
                )
            )


async def account(ctx: Context, name: str):
    s = ctx.request.session
    if name == "login":
        if ctx.form:
            username = ctx.text("username")
            throttle(ctx, username, 8)
            user = await ctx.reg.auth_backend.authenticate(ctx, username, ctx.text("password"))
            if not user or not user.is_active:
                raise HTTPException(422, gettext_noop("Invalid username or password"))
            user.last_login_at = utcnow()
            s.clear()
            s.update(
                uid=user.id,
                version=user.session_version,
                start=time.time(),
                csrf=secrets.token_urlsafe(),
            )
            target = ctx.params.get("next", "")
            if (
                not target.startswith("/")
                or target.startswith("//")
                or "\\" in target
                or urlsplit(target).netloc
            ):
                target = ctx.url("home")
            return redirect(ctx, target)
    elif name == "logout":
        s.clear()
        return redirect(ctx, ctx.url("login"))
    elif name == "password":
        backend = ctx.reg.auth_backend
        if not backend.can_change_password:
            raise HTTPException(404)
        if ctx.form:
            throttle(ctx, "password", 8)
            if not isinstance(ctx.user, User):
                raise HTTPException(404)
            user = ctx.user
            if not await backend.authenticate(ctx, user.username, ctx.text("old")):
                raise HTTPException(422, gettext_noop("Current password is incorrect"))
            password = ctx.text("password")
            errors = await ctx.check_password(password, user)
            if errors:
                raise HTTPException(422, " ".join(errors))
            await backend.set_password(ctx, user, password)
            user.session_version += 1
            s.clear()
            return redirect(ctx, ctx.url("login"))
    elif name == "profile":
        return HTMLResponse(ctx.render("profile.html"))
    return HTMLResponse(ctx.render("account.html", login=name == "login"))


def throttle(ctx: Context, key: Any, limit: int):
    ip = ctx.request.client.host if ctx.request.client else ""
    hits = ctx.request.app.state.hits[ip, key]
    now = time.monotonic()
    while hits and hits[0] < now - 60:
        hits.popleft()
    if len(hits) >= limit:
        raise HTTPException(429)
    hits.append(now)


async def download(ctx: Context):
    file = await ctx.db.get(Attachment, ctx.request.path_params["id"])
    if not file:
        raise HTTPException(404)
    model = ctx.database.models[file.root_table]
    spec = ctx.reg.find(model, "read")
    if not spec:
        raise HTTPException(403)
    ctx.require(spec.perm)
    if not await ctx.db.scalar(ctx.q(model).where(model.id == file.root_id)):
        raise HTTPException(404)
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
                ctx.reg.routes[name]
                for name in tab.routes
                if ctx.reg.routes[name].action in ("list", "calendar", "view")
                and ctx.has_perm(ctx.reg.routes[name].perm)
            ]
            if links:
                tabs.append((tab.title, links))
        if tabs:
            ctx.tabs[app] = tabs


async def dispatch(ctx: Context, name: str, spec: RouteSpec | None):
    from .screens import screen

    req = ctx.request
    if req.method == "POST":
        ctx.db.info["written"] = True
    await identify(ctx)
    if req.method == "POST":
        ctx.form = await req.form()
        token = req.headers.get("X-CSRF-Token") or ctx.form.get("csrf", "")
        if not isinstance(token, str) or not secrets.compare_digest(
            token.encode(), req.session["csrf"].encode()
        ):
            raise HTTPException(403, gettext_noop("Invalid request token"))
    perm = spec.perm if spec else None if name == "login" else LOGIN
    if not ctx.has_perm(perm):
        if not ctx.user.id:
            return redirect(ctx, ctx.url("login", next=req.url.path))
        raise HTTPException(403)
    navigation(ctx)
    if spec:
        ctx.spec = spec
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
    app.state.hits = defaultdict(deque)
    app.add_middleware(
        SessionMiddleware,
        secret_key=reg.settings.SECRET_KEY,
        max_age=reg.settings.SESSION_IDLE,
        https_only=not reg.settings.DEBUG,
    )
    mount_assets(app, reg.settings.DEBUG, reg.settings.STATIC_BASE_URL)

    def mount(
        path: str, name: str, methods: list[str] | tuple[str, ...], spec: RouteSpec | None = None
    ):
        async def endpoint(request: Request):
            async with reg.database.session() as db:
                ctx = Context(reg, db, request)
                event.listen(db.sync_session, "after_flush", ctx.collect)
                token = current.set(ctx)
                try:
                    response = await dispatch(ctx, name, spec)
                    if response.status_code >= 400:
                        await db.rollback()
                        return response
                    await db.commit()
                except BaseException:
                    await db.rollback()
                    for f in ctx.created:
                        f.unlink(missing_ok=True)
                    raise
                finally:
                    current.reset(token)
                    await request.close()
                for f in ctx.removed:
                    f.unlink(missing_ok=True)
                if ctx.events:
                    topics = await ctx.notify()
                    response.headers["HX-Trigger"] = json.dumps(topics)
                if reg.settings.DEBUG:
                    response.headers["X-Obox-Queries"] = str(ctx.queries)
                response.headers["Cache-Control"] = "no-store"
                return response

        app.add_api_route(
            path, endpoint, methods=list(methods), name=name, response_class=HTMLResponse
        )

    mount("/", "home", ["GET"])
    mount("/auth/login", "login", ["GET", "POST"])
    mount("/auth/logout", "logout", ["POST"])
    mount("/auth/password", "password", ["GET", "POST"])
    mount("/auth/profile", "profile", ["GET"])
    mount("/_files/{id:int}", "obox.files.read", ["GET"])
    for label in reg.apps:
        mount("/" + label, label, ["GET"])
    for spec in sorted(reg.routes.values(), key=lambda s: "{" in s.path):
        path = spec.path.replace("{id}", "{id:int}")
        mount(path, spec.name, spec.methods, spec)
        if nodes := reg.nodes[spec.view]:
            methods = ["GET"]
            if any(getattr(c, "onclick", None) for c in nodes.values()):
                methods.append("POST")
            mount(path + "/_c/{component}", spec.name + ".component", methods, spec)
            mount(path + "/_c/{component}/options", spec.name + ".options", ["GET"], spec)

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

        def url_for(name: str, **kw: str):
            return route_url(request, name, str(app.url_path_for(name, **kw)))

        html = reg.env.get_template("error.html").render(
            locale=locale,
            _=locale.gettext,
            status=exc.status_code,
            message=message,
            field=field,
            fragment=request.headers.get("HX-Request"),
            favicon=static_url(request, reg.settings.FAVICON or ""),
            url_for=url_for,
        )
        return HTMLResponse(html, exc.status_code, headers=exc.headers)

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
