from __future__ import annotations

import json
import logging
import re
import secrets
import time
from collections import defaultdict, deque
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Coroutine, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import ModuleType
from typing import Annotated, Any, ClassVar, cast

from fastapi import APIRouter as FastAPIRouter
from fastapi import Depends, FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy import Index, Table, UniqueConstraint, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    Response,
)
from starlette.routing import Mount, Route

from .assets import route_url, static_url
from .auth import (
    LOGIN,
    APIToken,
    AuthRoute,
    User,
    audit_log,
    authenticate_bearer,
    authenticate_user,
    complete_password_reset,
    create_api_token,
    identify_session,
    is_safe_redirect,
    login,
    request_password_reset,
    revoke_api_token,
)
from .comments import add_comment, delete_comment, edit_comment
from .core import (
    ConflictError,
    Context,
    Registry,
    ValidationError,
    call,
    codes,
    current,
    menu_groups,
)
from .files import Attachment
from .i18n import gettext_noop
from .middleware import attach_query_tracker
from .query import FilterError
from .services import ProtectedDeleteError
from .sessions import revoke_user_sessions
from .settings import Settings, import_string
from .tasks import TaskRecord, WorkerRecord, retry_task, revoke_task
from .views import SAFE_METHODS, GridPreference, RouteSpec, field_names

__all__ = [
    "APIRouter",
    "CurrentContext",
    "OboxApp",
    "OboxRoute",
    "create_app",
    "get_context",
    "redirect",
    "require",
]

FORM_TYPES = ("application/x-www-form-urlencoded", "multipart/form-data")
_UNSET: Any = object()


def redirect(ctx: Context, url: str) -> HTMLResponse | Response:
    return ctx.redirect(url)


def _wants_json(request: Request) -> bool:
    if getattr(request.state, "obox_api", False):
        return True
    if getattr(request.state, "is_bearer", False):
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
    out_fields: list[str] = []
    for table_name, column_name in columns:
        model = reg.database.models.get(table_name)
        if model and column_name in model.__table__.columns:
            out_fields.append(column_name)
    return list(dict.fromkeys(out_fields)) if len(out_fields) == len(columns) else []


def _account_error(ctx: Context, name: str, message: str, **context: Any) -> Response:
    if _wants_json(ctx.request) or ctx.hx:
        raise HTTPException(422, message)
    return HTMLResponse(
        ctx.render(name + ".html", error=ctx.locale.gettext(message), **context),
        422,
    )


async def account(ctx: Context, name: str) -> Response:
    s = ctx.session
    if name == "login":
        if ctx.request.method == "POST":
            if not any(b.password_form for b in ctx.reg.auth_backends):
                raise HTTPException(403)
            username = ctx.text("username")
            throttle(ctx, ("login", username), 8)
            throttle(ctx, "login_ip", 30)
            remember_me = ctx.text("remember_me") in ("1", "on", "true")
            user = await authenticate_user(ctx, username, ctx.text("password"))
            if not user or not user.is_active:
                await audit_log(ctx, "login_failure", username=username)
                return _account_error(
                    ctx,
                    name,
                    gettext_noop("Invalid username or password"),
                    username=username,
                )
            return await login(ctx, user, ctx.params.get("next", ""), remember_me=remember_me)
        return HTMLResponse(ctx.render("login.html", error=None, username=""))

    if name == "logout":
        if getattr(ctx.user, "id", None):
            await audit_log(ctx, "logout", user=ctx.user)
            ctx.user.session_version += 1
        if s is not None:
            s.clear()
        return redirect(ctx, ctx.url("login"))

    if name == "password":
        backend = next((b for b in ctx.reg.auth_backends if b.can_change_password), None)
        if backend is None or not ctx.user.has_password:
            raise HTTPException(404)
        if ctx.request.method == "POST":
            if not isinstance(ctx.user, User):
                raise HTTPException(404)
            throttle(ctx, "password", 8, user=True)
            user = ctx.user
            if not await backend.authenticate(ctx, user.username, ctx.text("old")):
                return _account_error(ctx, name, gettext_noop("Current password is incorrect"))
            password = ctx.text("password")
            errors = await ctx.check_password(password, user)
            if errors:
                return _account_error(ctx, name, " ".join(errors))
            await backend.set_password(ctx, user, password)
            user.session_version += 1
            await revoke_user_sessions(ctx.db, user.id)
            await audit_log(ctx, "password_change", user=user)
            if s is not None:
                s.clear()
            return redirect(ctx, ctx.url("login"))
        return HTMLResponse(ctx.render("password.html", error=None))

    if name == "forgot_password":
        if ctx.request.method == "POST":
            throttle(ctx, "forgot_password", 8)
            identifier = ctx.text("identifier") or ctx.text("email")
            await request_password_reset(ctx, identifier)
            # Identical message regardless of whether account exists (UC24.2)
            msg = ctx.locale.gettext(
                "If an account matches that address, a password reset link has been sent."
            )
            if _wants_json(ctx.request):
                return JSONResponse({"detail": msg})
            return HTMLResponse(ctx.render("forgot_password.html", sent=True, message=msg))
        return HTMLResponse(ctx.render("forgot_password.html", sent=False, message=None))

    if name == "reset_password":
        raw_token = ctx.params.get("token", "") or ctx.text("token")
        if ctx.request.method == "POST":
            new_pw = ctx.text("password")
            confirm_pw = ctx.text("confirm_password")
            if confirm_pw and new_pw != confirm_pw:
                return _account_error(
                    ctx,
                    "reset_password",
                    gettext_noop("Passwords do not match"),
                    token=raw_token,
                )
            ok, errors = await complete_password_reset(ctx, raw_token, new_pw)
            if not ok:
                return _account_error(ctx, "reset_password", " ".join(errors), token=raw_token)
            ctx.add_message("success", gettext_noop("Password reset successfully. Please sign in."))
            return redirect(ctx, ctx.url("login"))
        return HTMLResponse(ctx.render("reset_password.html", token=raw_token, error=None))

    if name == "profile":
        if ctx.request.method == "POST" and isinstance(ctx.user, User):
            lang = ctx.text("language").strip()
            tz = ctx.text("timezone").strip()
            if lang and ctx.reg.localization.get(lang):
                ctx.user.language = lang
            elif lang == "":
                ctx.user.language = None
            if tz:
                ctx.user.timezone = tz
            ctx.add_message("success", gettext_noop("Profile updated."))
            return redirect(ctx, ctx.url("profile"))
        tokens = list(
            await ctx.db.scalars(
                select(APIToken)
                .where(APIToken.user_id == ctx.user.id, APIToken.revoked_at.is_(None))
                .order_by(APIToken.created_at.desc())
            )
        )
        return HTMLResponse(
            ctx.render(
                "profile.html",
                tokens=tokens,
                locales=list(ctx.reg.localization.locales.keys()),
            )
        )

    if name == "tokens":
        user = ctx.require_user()
        created_raw: str | None = None
        if ctx.request.method == "POST":
            token_name = ctx.text("name").strip()
            if not token_name:
                raise HTTPException(422, gettext_noop("Token name is required."))
            expires_days = ctx.text("expires_days").strip()
            expires_at = (
                datetime.now(UTC) + timedelta(days=int(expires_days))
                if expires_days.isdecimal() and int(expires_days) > 0
                else None
            )
            raw_perms = [p for p in ctx.form.getlist("permissions") if isinstance(p, str) and p]
            token_obj, created_raw = await create_api_token(
                ctx,
                user,
                token_name,
                expires_at=expires_at,
                permissions=raw_perms or None,
            )
            if _wants_json(ctx.request):
                return JSONResponse(
                    {
                        "id": token_obj.id,
                        "name": token_obj.name,
                        "prefix": token_obj.prefix,
                        "token": created_raw,
                        "expires_at": token_obj.expires_at.isoformat()
                        if token_obj.expires_at
                        else None,
                    },
                    status_code=201,
                )
        tokens = list(
            await ctx.db.scalars(
                select(APIToken)
                .where(APIToken.user_id == user.id)
                .order_by(APIToken.created_at.desc())
            )
        )
        if _wants_json(ctx.request):
            return JSONResponse(
                [
                    {
                        "id": t.id,
                        "name": t.name,
                        "prefix": t.prefix,
                        "revoked": t.is_revoked,
                        "last_used_at": t.last_used_at.isoformat() if t.last_used_at else None,
                        "expires_at": t.expires_at.isoformat() if t.expires_at else None,
                    }
                    for t in tokens
                ]
            )
        return HTMLResponse(
            ctx.render(
                "tokens.html",
                tokens=tokens,
                created_token=created_raw,
                available_permissions=sorted(ctx.reg.permissions),
            )
        )

    if name == "token_revoke":
        user = ctx.require_user()
        token_id = int(ctx.request.path_params["id"])
        ok = await revoke_api_token(ctx, token_id, user=user)
        if not ok:
            raise HTTPException(404)
        if _wants_json(ctx.request):
            return JSONResponse({"revoked": True})
        return redirect(ctx, ctx.url("tokens"))

    return HTMLResponse(ctx.render(name + ".html"))


def throttle(ctx: Context, key: Any, limit: int, *, user: bool = False) -> None:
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


async def download(ctx: Context) -> Response:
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
            spec.action not in ("detail", "update")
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

    is_preview = "preview" in ctx.request.query_params and file.preview_kind is not None
    media_type = file.mime_type if is_preview else "application/octet-stream"
    disposition = "inline" if is_preview else "attachment"
    local_file = ctx.reg.storage.local_path(file.storage_key)
    if local_file is not None:
        return FileResponse(
            local_file,
            filename=file.filename,
            media_type=media_type,
            content_disposition_type=disposition,
            headers={"X-Content-Type-Options": "nosniff"},
        )
    raw = await ctx.reg.storage.read(file.storage_key)
    return Response(
        raw,
        media_type=media_type,
        headers={
            "Content-Disposition": f'{disposition}; filename="{file.filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


def navigation(ctx: Context) -> None:
    """Build per-request cached navigation menus hiding unpermitted items (UC3.3)."""
    if "navigation_built" in ctx.memo:
        return
    ctx.tabs = {}
    for app, config in ctx.reg.apps.items():
        groups: list[tuple[str, list[RouteSpec]]] = []
        for menu_group in menu_groups(config):
            links = [
                spec
                for name in menu_group.routes
                if name in ctx.reg.routes
                and (
                    (spec := ctx.reg.routes[name]).action
                    in ("grid", "calendar", "analytics", "view")
                    or (spec.handler is not None and "GET" in spec.methods and "{" not in spec.path)
                )
                and ctx.has_perm(spec.perm)
            ]
            if links:
                groups.append((menu_group.title, links))
        if groups:
            ctx.tabs[app] = groups
    ctx.memo["navigation_built"] = True


async def _verify_csrf(ctx: Context) -> None:
    req = ctx.request
    # Bearer API token requests skip CSRF (§24, §30)
    if getattr(req.state, "is_bearer", False) and ctx.api_token is not None:
        return
    content_type = req.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    is_form = not content_type or content_type in FORM_TYPES
    if is_form:
        ctx.form = await req.form()
    token: object = req.headers.get("X-CSRF-Token") or (ctx.form.get("csrf", "") if is_form else "")
    expected = ""
    if ctx.session is not None:
        expected = str(ctx.session.get("csrf", ""))
    elif isinstance(req.scope.get("session"), dict):
        expected = str(req.scope["session"].get("csrf", ""))
    if (
        not expected
        or not isinstance(token, str)
        or not secrets.compare_digest(token.encode(), expected.encode())
    ):
        raise HTTPException(403, gettext_noop("Invalid request token"))


async def _run_request(
    request: Request,
    action: Callable[[Context], Awaitable[Response]],
    *,
    name: str,
    api: bool = False,
) -> Response:
    if api:
        request.state.obox_api = True
    reg: Registry = request.app.state.registry
    existing_ctx = cast("Context | None", getattr(request.state, "obox_ctx", None))
    owns_ctx = existing_ctx is None
    if existing_ctx is not None:
        existing_ctx.bind_request(request)
        ctx = existing_ctx
    else:
        ctx = Context(reg, None, request)
    token = current.set(ctx) if owns_ctx else None

    try:
        response = await action(ctx)
        if response.status_code >= 400:
            ctx.memo["_rollback"] = True
            if ctx.has_db:
                await ctx.db.rollback()
            ctx.clear_on_commit()
            if api:
                response.headers.setdefault("Cache-Control", "no-store")
            return response
        # Commit BEFORE returning response so commit errors (IntegrityError/StaleDataError)
        # are caught by exception handlers and redirects see committed data.
        if ctx.has_db and not ctx.memo.get("_rollback"):
            await ctx.db.commit()
            ctx.memo["_committed"] = True
            if owns_ctx:
                await ctx.run_on_commit()
    except (
        HTTPException,
        IntegrityError,
        StaleDataError,
        ValidationError,
        ConflictError,
        FilterError,
        ProtectedDeleteError,
    ):
        ctx.memo["_rollback"] = True
        if ctx.has_db:
            await ctx.db.rollback()
        ctx.clear_on_commit()
        raise
    except Exception:
        ctx.memo["_rollback"] = True
        if ctx.has_db:
            await ctx.db.rollback()
        ctx.clear_on_commit()
        logging.getLogger(__name__).exception("Request failed for %s", name)
        raise
    finally:
        if owns_ctx:
            if ctx.has_db:
                await ctx.close_db()
            if token is not None:
                current.reset(token)

    if ctx.events:
        topics = await ctx.notify()
        if topics:
            response.headers["HX-Trigger"] = json.dumps(topics)
    if ctx.settings.DEBUG:
        response.headers["X-Obox-Queries"] = str(ctx.queries)
    response.headers.setdefault("Cache-Control", "no-store")
    return response


async def _set_language_endpoint(ctx: Context) -> Response:
    lang = ctx.text("language").strip() or ctx.params.get("lang", "").strip()
    next_url = ctx.text("next").strip() or ctx.params.get("next", "").strip()
    if lang and ctx.reg.localization.get(lang):
        if ctx.session is not None:
            ctx.session["language"] = lang
        if isinstance(ctx.user, User) and ctx.user.id:
            ctx.user.language = lang
    target = next_url if is_safe_redirect(next_url) else "/"
    resp = redirect(ctx, target)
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


async def _js_catalog_endpoint(ctx: Context) -> Response:
    data = ctx.locale.catalog_dict()
    payload = f"window.OBOX_I18N = {json.dumps(data, ensure_ascii=False)};"
    return Response(payload, media_type="application/javascript; charset=utf-8")


async def _comments_endpoint(ctx: Context) -> Response:
    table = ctx.request.path_params["table"]
    record_id = ctx.request.path_params["record_id"]
    model = ctx.database.models.get(table)
    if model is None or not model.__comments__:
        raise HTTPException(404)
    # Require view permission on the parent record's model (§27)
    detail_spec = ctx.reg.find(model, "detail") or ctx.reg.find(model, "grid")
    if detail_spec is not None and not ctx.has_perm(detail_spec.perm):
        raise HTTPException(403)
    obj = await ctx.db.scalar(ctx.q(model).where(model.id == int(record_id)))
    if obj is None:
        raise HTTPException(404)
    if ctx.request.method == "POST":
        body = ctx.text("body")
        record_link = (
            ctx.url(detail_spec.name, id=obj.id)
            if detail_spec and detail_spec.action == "detail"
            else ""
        )
        comment = await add_comment(ctx, model, obj.id, body, link=record_link)
        if _wants_json(ctx.request):
            return JSONResponse(
                {"id": comment.id, "body": comment.body, "author_id": comment.author_id},
                status_code=201,
            )
        return redirect(ctx, record_link or ctx.request.headers.get("referer") or "/")
    from .comments import list_comments

    comments = await list_comments(ctx.db, model, obj.id)
    return JSONResponse(
        [
            {
                "id": c.id,
                "author": str(c.author) if c.author else "",
                "body": c.body,
                "created_at": c.created_at.isoformat(),
            }
            for c in comments
        ]
    )


async def _comment_edit_endpoint(ctx: Context) -> Response:
    cid = int(ctx.request.path_params["id"])
    comment = await edit_comment(ctx, cid, ctx.text("body"))
    if _wants_json(ctx.request):
        return JSONResponse({"id": comment.id, "body": comment.body})
    return HTMLResponse("", 204)


async def _comment_delete_endpoint(ctx: Context) -> Response:
    cid = int(ctx.request.path_params["id"])
    await delete_comment(ctx, cid)
    if _wants_json(ctx.request):
        return JSONResponse({"deleted": True})
    return HTMLResponse("", 204)


async def _grid_prefs_endpoint(ctx: Context, *, reset: bool = False) -> Response:
    user = ctx.require_user()
    grid_name = ctx.request.path_params["name"]
    existing = await ctx.db.scalar(
        select(GridPreference).where(
            GridPreference.user_id == user.id,
            GridPreference.grid_name == grid_name,
        )
    )
    if reset:
        if existing is not None:
            await ctx.db.delete(existing)
            await ctx.db.flush()
        return JSONResponse({"reset": True})
    raw_body = await ctx.request.body()
    try:
        raw_payload: Any = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except ValueError as exc:
        raise HTTPException(400, gettext_noop("Invalid preferences payload")) from exc
    if not isinstance(raw_payload, dict):
        raise HTTPException(400, gettext_noop("Invalid preferences payload"))
    payload = cast("dict[str, Any]", raw_payload)
    allowed_keys = {"order", "widths", "hidden", "pinned", "row_height"}
    cleaned: dict[str, Any] = {str(k): v for k, v in payload.items() if k in allowed_keys}
    encoded = json.dumps(cleaned)
    if existing is None:
        ctx.db.add(GridPreference(user_id=user.id, grid_name=grid_name, prefs_json=encoded))
    else:
        existing.prefs_json = encoded
    await ctx.db.flush()
    return JSONResponse(cleaned)


async def _tasks_ui_endpoint(ctx: Context, action: str = "list") -> Response:
    if not (ctx.user.is_superuser or ctx.has_perm("obox.task.view")):
        raise HTTPException(403)
    if action == "retry":
        tid = ctx.request.path_params["task_id"]
        rec = await retry_task(ctx.db, tid)
        if rec is None:
            raise HTTPException(404)
        return (
            JSONResponse({"task_id": rec.task_id, "state": rec.state})
            if _wants_json(ctx.request)
            else redirect(ctx, "/tasks")
        )
    if action == "revoke":
        tid = ctx.request.path_params["task_id"]
        rec = await revoke_task(ctx.db, tid)
        if rec is None:
            raise HTTPException(404)
        return (
            JSONResponse({"task_id": rec.task_id, "state": rec.state})
            if _wants_json(ctx.request)
            else redirect(ctx, "/tasks")
        )
    tasks_list = list(
        await ctx.db.scalars(select(TaskRecord).order_by(TaskRecord.created_at.desc()).limit(100))
    )
    workers_list = list(
        await ctx.db.scalars(select(WorkerRecord).order_by(WorkerRecord.last_heartbeat.desc()))
    )
    if _wants_json(ctx.request):
        return JSONResponse(
            {
                "tasks": [
                    {
                        "task_id": t.task_id,
                        "name": t.name,
                        "queue": t.queue,
                        "state": t.state,
                        "progress": t.progress,
                        "attempts": t.attempts,
                        "error": t.error,
                    }
                    for t in tasks_list
                ],
                "workers": [
                    {
                        "worker_id": w.worker_id,
                        "hostname": w.hostname,
                        "queues": w.queues,
                        "status": w.status,
                    }
                    for w in workers_list
                ],
            }
        )
    return HTMLResponse(ctx.render("tasks.html", tasks=tasks_list, workers=workers_list))


async def dispatch(
    ctx: Context,
    name: str,
    spec: RouteSpec | None,
    route: AuthRoute | None = None,
) -> Response:
    from .screens import calendar_move, screen

    req = ctx.request
    unsafe = req.method not in SAFE_METHODS
    if unsafe or route:
        ctx.db.info["written"] = True
    # Ensure auth is loaded even if AuthMiddleware was replaced/omitted in custom middleware
    if not getattr(ctx.user, "id", None) and not getattr(req.state, "is_bearer", False):
        await identify_session(ctx)

    public_names = {"login", "forgot_password", "reset_password", "js_catalog", "set_language"}
    perm = spec.perm if spec else None if (name in public_names or route) else LOGIN
    if not ctx.has_perm(perm):
        if not getattr(ctx.user, "id", None):
            if _wants_json(req):
                raise HTTPException(401, gettext_noop("Authentication required"))
            return redirect(ctx, ctx.url("login", next=req.url.path))
        raise HTTPException(403)

    check_csrf = route.csrf if route else spec.csrf if spec else True
    if unsafe:
        if check_csrf:
            await _verify_csrf(ctx)
        else:
            content_type = req.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if not content_type or content_type in FORM_TYPES:
                ctx.form = await req.form()

    if route:
        return await route.handler(ctx)
    navigation(ctx)

    if spec:
        ctx.spec = spec
        if name.endswith(".move"):
            return await calendar_move(ctx)
        if spec.handler is not None:
            return _coerce_response(await call(spec.handler, ctx))
        if perm is None and ctx.form:
            throttle(ctx, spec.name, getattr(spec.view, "rate_limit", 5))
            if ctx.form.get("website"):
                raise HTTPException(422)
        return await screen(ctx)

    if name in (
        "login",
        "logout",
        "password",
        "profile",
        "forgot_password",
        "reset_password",
        "tokens",
        "token_revoke",
    ):
        return await account(ctx, name)
    if name == "set_language":
        return await _set_language_endpoint(ctx)
    if name == "js_catalog":
        return await _js_catalog_endpoint(ctx)
    if name == "obox.files.read":
        return await download(ctx)
    if name == "obox.comments":
        return await _comments_endpoint(ctx)
    if name == "obox.comments.edit":
        return await _comment_edit_endpoint(ctx)
    if name == "obox.comments.delete":
        return await _comment_delete_endpoint(ctx)
    if name == "obox.grid.prefs":
        return await _grid_prefs_endpoint(ctx, reset=False)
    if name == "obox.grid.prefs.reset":
        return await _grid_prefs_endpoint(ctx, reset=True)
    if name == "obox.tasks":
        return await _tasks_ui_endpoint(ctx, "list")
    if name == "obox.tasks.retry":
        return await _tasks_ui_endpoint(ctx, "retry")
    if name == "obox.tasks.revoke":
        return await _tasks_ui_endpoint(ctx, "revoke")
    if name == "home":
        apps = [
            (
                app,
                ctx.reg.apps[app].label or ctx.reg.apps[app].name or app.replace("_", " ").title(),
            )
            for app in ctx.tabs
        ]
        return HTMLResponse(ctx.render("index.html", apps=apps))
    for app, tabs in ctx.tabs.items():
        if name == app:
            return redirect(ctx, ctx.url(tabs[0][1][0].name))
    raise HTTPException(403)


# ---------------------------------------------------------------------------
# FastAPI integration helpers (§29)
# ---------------------------------------------------------------------------


async def get_context(request: Request) -> AsyncIterator[Context]:
    """FastAPI dependency providing the active Obox Context (DB, auth, perms, services) (§29)."""
    existing = cast("Context | None", getattr(request.state, "obox_ctx", None))
    if existing is not None:
        existing.bind_request(request)
        if request.method not in SAFE_METHODS:
            existing.db.info["written"] = True
        yield existing
        return
    reg: Registry = request.app.state.registry
    async with reg.database.session() as db:
        ctx = Context(reg, db, request)
        if request.method not in SAFE_METHODS:
            db.info["written"] = True
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            if not await authenticate_bearer(ctx, auth_header[7:].strip()):
                raise HTTPException(401, gettext_noop("Invalid or expired API token"))
        else:
            await identify_session(ctx)
        token = current.set(ctx)
        try:
            yield ctx
            if not ctx.memo.get("_rollback"):
                await db.commit()
                await ctx.run_on_commit()
        except BaseException:
            await db.rollback()
            ctx.clear_on_commit()
            raise
        finally:
            current.reset(token)


CurrentContext = Annotated[Context, Depends(get_context)]


def require(perm: object = LOGIN) -> Callable[[CurrentContext], None]:
    list(codes(perm))

    def check(ctx: CurrentContext) -> None:
        if not ctx.has_perm(perm):
            if not getattr(ctx.user, "id", None):
                raise HTTPException(401, gettext_noop("Authentication required"))
            raise HTTPException(403)

    return check


class OboxRoute(APIRoute):
    """FastAPI APIRoute reusing Obox transactional Context, RBAC, Bearer/Session auth, and CSRF."""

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
                auth_header = request.headers.get("authorization", "")
                if auth_header.lower().startswith("bearer "):
                    if ctx.api_token is None and not await authenticate_bearer(
                        ctx, auth_header[7:].strip()
                    ):
                        raise HTTPException(401, gettext_noop("Invalid or expired API token"))
                elif not getattr(ctx.user, "id", None):
                    await identify_session(ctx)
                if not ctx.has_perm(perm):
                    if not getattr(ctx.user, "id", None):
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
    """FastAPI APIRouter with Obox Context, RBAC, Bearer auth, CSRF, and JSON errors."""

    def __init__(
        self,
        *,
        perm: object = _UNSET,
        csrf: bool | None = None,
        api: bool | None = None,
        route_class: type[APIRoute] = OboxRoute,
        **kwargs: Any,
    ) -> None:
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


# ---------------------------------------------------------------------------
# Pure Starlette 1.x Application (§0, §7, §29, §31)
# ---------------------------------------------------------------------------


class OboxApp(Starlette):
    """Starlette 1.x app with Obox registry, combined lifespans, and FastAPI mounts (§29)."""

    def __init__(self, registry: Registry, **kwargs: Any) -> None:
        self._mounted_subapps: list[Any] = []
        self.registry = registry

        @asynccontextmanager
        async def combined_lifespan(app: OboxApp) -> AsyncGenerator[None, None]:
            async with AsyncExitStack() as stack:
                for cfg_cls in registry.apps.values():
                    await call(cfg_cls().startup, app)
                for sub_app in self._mounted_subapps:
                    sub_router = getattr(sub_app, "router", None)
                    sub_life = getattr(sub_router, "lifespan_context", None)
                    if sub_life is not None:
                        await stack.enter_async_context(sub_life(sub_app))
                yield
                await registry.database.dispose()

        super().__init__(debug=registry.settings.DEBUG, lifespan=combined_lifespan, **kwargs)
        self.state.registry = registry
        self.state.static_resolver = registry.static_resolver
        self.state.route_params = {}
        self.state.hits = defaultdict(int)
        self.state.expiry = deque()

    def mount_fastapi(self, path: str, api_app: FastAPI, *, name: str | None = None) -> None:
        """Mount a FastAPI sub-app sharing Obox registry/state and combining lifespans (§29)."""
        api_app.state.registry = self.registry
        self._mounted_subapps.append(api_app)
        self.mount(path, api_app, name=name)

    def include_router(self, router: Any, **kwargs: Any) -> None:
        """Convenience helper mounting a FastAPI APIRouter on an internal FastAPI sub-app."""
        from fastapi import FastAPI

        sub = FastAPI(openapi_url=None)
        sub.state.registry = self.registry
        sub.include_router(router, **kwargs)
        self._mounted_subapps.append(sub)
        # Attach routes directly so paths like /api/items resolve at root level
        for r in sub.routes:
            self.router.routes.append(r)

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
    """Apply settings.MIDDLEWARE + plugin middleware in exact top-to-bottom order (§7)."""
    entries: list[Any] = [
        *reg.settings.MIDDLEWARE,
        *(m for p in reg.plugins for m in p.middleware),
    ]
    # Starlette's add_middleware wraps LIFO, so reverse so entries[0] is outermost!
    for entry in reversed(entries):
        if isinstance(entry, tuple):
            cls_spec, opts = cast("tuple[Any, dict[str, Any]]", entry)
        else:
            cls_spec, opts = entry, {}
        mw_cls = import_string(cls_spec) if isinstance(cls_spec, str) else cls_spec
        sig = None
        try:
            import inspect

            sig = inspect.signature(mw_cls.__init__)
        except (ValueError, TypeError):
            sig = None
        kw = dict(opts)
        if sig is not None and "reg" in sig.parameters:
            kw["reg"] = reg
        app.add_middleware(mw_cls, **kw)


def create_app(settings: Settings | ModuleType) -> OboxApp:
    reg = Registry(settings)
    routes: list[Route | Mount] = []

    def add(
        path_str: str,
        name: str,
        methods: Sequence[str],
        spec: RouteSpec | None = None,
        auth_route: AuthRoute | None = None,
    ) -> None:
        async def endpoint(request: Request) -> Response:
            return await _run_request(
                request,
                lambda ctx: dispatch(ctx, name, spec, auth_route),
                name=name,
                api=bool(spec and spec.api),
            )

        routes.append(Route(path_str, endpoint, methods=list(methods), name=name))

    async def health(request: Request) -> Response:
        try:
            async with reg.database.session("default") as db:
                await db.execute(text("SELECT 1"))
            return JSONResponse({"status": "ok"})
        except Exception:  # noqa: BLE001
            return JSONResponse({"status": "error"}, status_code=503)

    routes.append(Route("/health", health, methods=["GET"], name="health"))
    add("/", "home", ["GET"])
    add("/auth/login", "login", ["GET", "POST"])
    add("/auth/logout", "logout", ["POST"])
    add("/auth/password", "password", ["GET", "POST"])
    add("/auth/profile", "profile", ["GET", "POST"])
    add("/auth/forgot-password", "forgot_password", ["GET", "POST"])
    add("/auth/reset-password", "reset_password", ["GET", "POST"])
    add("/auth/tokens", "tokens", ["GET", "POST"])
    add("/auth/tokens/{id:int}/revoke", "token_revoke", ["POST"])
    add("/i18n/set-language", "set_language", ["POST"])
    add("/i18n/catalog.js", "js_catalog", ["GET"])
    add("/_files/{id:int}", "obox.files.read", ["GET"])
    add("/_comments/{id:int}/edit", "obox.comments.edit", ["POST"])
    add("/_comments/{id:int}/delete", "obox.comments.delete", ["POST"])
    add("/_comments/{table}/{record_id}", "obox.comments", ["GET", "POST"])
    add("/_grid/{name}/prefs", "obox.grid.prefs", ["POST"])
    add("/_grid/{name}/prefs/reset", "obox.grid.prefs.reset", ["POST"])
    add("/tasks", "obox.tasks", ["GET"])
    add("/tasks/{task_id}/retry", "obox.tasks.retry", ["POST"])
    add("/tasks/{task_id}/revoke", "obox.tasks.revoke", ["POST"])

    for app_label in reg.apps:
        add("/" + app_label, app_label, ["GET"])

    # Fixed paths beat dynamic paths (§3.6)
    for spec in sorted(
        reg.routes.values(),
        key=lambda s: ("{" in s.path, s.path.count("{"), -s.path.count("/")),
    ):
        route_path = spec.path.replace("{id}", "{id:int}")
        add(route_path, spec.name, spec.methods, spec)
        if spec.handler is None and spec.action == "calendar":
            add(route_path + "/_move", spec.name + ".move", ["POST"], spec)
        if spec.handler is None and (nodes := reg.nodes.get(spec.view)):
            methods = ["GET"]
            if any(getattr(c, "onclick", None) for c in nodes.values()):
                methods.append("POST")
            add(route_path + "/_c/{component}", spec.name + ".component", methods, spec)
            add(route_path + "/_c/{component}/options", spec.name + ".options", ["GET"], spec)
        if spec.handler is None and reg.actions.get(spec.view):
            add(route_path + "/_a/{action}", spec.name + ".action", ["POST"], spec)
        if spec.handler is None and reg.row_actions_map.get(spec.view):
            add(
                route_path + "/{id:int}/_ra/{row_action}",
                spec.name + ".row_action",
                ["POST"],
                spec,
            )

    # Auth backend custom routes
    existing_paths = {getattr(r, "path", None) for r in routes}
    existing_names = {getattr(r, "name", None) for r in routes}
    for backend in reg.auth_backends:
        for auth_route in backend.routes():
            apath = "/auth/" + auth_route.path
            if (
                not all(part and part not in (".", "..") for part in auth_route.path.split("/"))
                or any(c in auth_route.path for c in "?#{}\\")
                or not auth_route.methods
                or not set(auth_route.methods) <= {"GET", "POST"}
                or apath in existing_paths
                or auth_route.name in existing_names
            ):
                raise ValueError(f"Invalid or conflicting auth route: {apath}")
            existing_paths.add(apath)
            existing_names.add(auth_route.name)
            add(apath, auth_route.name, auth_route.methods, auth_route=auth_route)

    # AppConfig custom Starlette routes (UC3.2)
    routes.extend(reg.custom_routes)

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

        def url_for_err(name: str, **kw: Any) -> str:
            if name in ("static", "project_static") and "path" in kw:
                path_arg = str(kw.pop("path"))
                resolved = reg.static_resolver.url(
                    path_arg, root_path=request.scope.get("root_path", "")
                )
                if kw:
                    from urllib.parse import urlencode

                    resolved += ("&" if "?" in resolved else "?") + urlencode(kw, doseq=True)
                return resolved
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

    async def http_exc_handler(request: Request, exc: Exception) -> Response:
        http_exc = cast("HTTPException", exc)
        locale = getattr(request.state, "obox_locale", reg.localization.default)
        detail = cast("str | dict[str, object]", http_exc.detail)
        field_name = None
        if isinstance(detail, dict) and {"field", "message"} <= detail.keys():
            field_name, message = str(detail["field"]), str(detail["message"])
        else:
            message = locale.gettext(str(detail))
        return _render_error(
            request,
            http_exc.status_code,
            message,
            field=field_name,
            headers=dict(http_exc.headers) if http_exc.headers else None,
        )

    async def filter_exc_handler(request: Request, exc: Exception) -> Response:
        filter_exc = cast("FilterError", exc)
        locale = getattr(request.state, "obox_locale", reg.localization.default)
        return _render_error(request, 400, locale.gettext(filter_exc.message, **filter_exc.values))

    async def validation_exc_handler(request: Request, exc: Exception) -> Response:
        val_exc = cast("ValidationError", exc)
        return _render_error(
            request,
            422,
            val_exc.message,
            field=val_exc.field,
            errors=val_exc.errors if len(val_exc.errors) > 1 else None,
        )

    async def conflict_exc_handler(request: Request, exc: Exception) -> Response:
        conf_exc = cast("ConflictError | ProtectedDeleteError", exc)
        return _render_error(request, 409, conf_exc.message)

    async def stale_exc_handler(request: Request, exc: Exception) -> Response:
        locale = getattr(request.state, "obox_locale", reg.localization.default)
        return _render_error(
            request,
            409,
            locale.gettext(
                gettext_noop("This record was modified elsewhere. Please reload and try again.")
            ),
        )

    async def integrity_exc_handler(request: Request, exc: Exception) -> Response:
        int_exc = cast("IntegrityError", exc)
        if dup := duplicate_fields(reg, int_exc):
            locale = getattr(request.state, "obox_locale", reg.localization.default)
            message = locale.gettext(gettext_noop("This value already exists."))
            if len(dup) == 1:
                return _render_error(request, 422, message, field=dup[0])
            return _render_error(request, 422, message)
        locale = getattr(request.state, "obox_locale", reg.localization.default)
        return _render_error(
            request, 422, locale.gettext(gettext_noop("Data already exists or is in use."))
        )

    async def server_exc_handler(request: Request, exc: Exception) -> Response:
        logging.getLogger("obox.error").error("Unhandled server error", exc_info=exc)
        locale = getattr(request.state, "obox_locale", reg.localization.default)
        # Never expose tracebacks or internal details in production (§30)
        msg = (
            f"{type(exc).__name__}: {exc}"
            if reg.settings.DEBUG
            else locale.gettext(gettext_noop("An unexpected error occurred."))
        )
        return _render_error(request, 500, msg)

    async def fastapi_validation_handler(request: Request, exc: Exception) -> Response:
        req_exc = cast("RequestValidationError", exc)
        return JSONResponse(
            {"detail": jsonable_encoder(req_exc.errors())},
            status_code=422,
            headers={"Cache-Control": "no-store"},
        )

    exception_handlers: dict[Any, Any] = {
        HTTPException: http_exc_handler,
        RequestValidationError: fastapi_validation_handler,
        FilterError: filter_exc_handler,
        ValidationError: validation_exc_handler,
        ConflictError: conflict_exc_handler,
        ProtectedDeleteError: conflict_exc_handler,
        StaleDataError: stale_exc_handler,
        IntegrityError: integrity_exc_handler,
        Exception: server_exc_handler,
    }

    app = OboxApp(reg, routes=routes, exception_handlers=exception_handlers)
    attach_query_tracker(reg)
    _apply_middleware(app, reg)
    return app
