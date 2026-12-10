from dataclasses import replace
from typing import Any

from fastapi import Response
from sqlalchemy import delete, insert, select
from starlette.responses import JSONResponse

from obox.apps.registry import HOME_PATH, Route
from obox.conf import Settings
from obox.contrib.auth import (
    authenticate,
    create_user,
    csrf_check,
    issue_session,
    passwords,
    read_session,
    revoke_session,
)
from obox.contrib.auth.models import LoginSession, Role, User, role_permissions, user_roles
from obox.core.callbacks import invoke
from obox.core.errors import RequestError, not_found
from obox.core.principal import SUPERUSER_PERMISSION
from obox.query.state import Json, is_object
from obox.web.context import Context
from obox.web.http import body, navigate
from obox.web.render import Renderer

COOKIE = "obox_session"


async def authenticate_request(ctx: Context) -> Context:
    principal, csrf = await read_session(ctx.session, ctx.request.cookies.get(COOKIE))
    return replace(ctx, user=principal, csrf_token=csrf)


async def new_session(
    ctx: Context, response: Response, settings: Settings, user: User | None = None
) -> str:
    await revoke_session(ctx.session, ctx.request.cookies.get(COOKIE))
    ttl = settings.session_seconds if user is not None else min(900, settings.session_seconds)
    token, csrf = issue_session(ctx.session, ttl, user)
    response.set_cookie(
        COOKIE,
        token,
        max_age=ttl,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        path=ctx.path_prefix or "/",
    )
    return csrf


async def auth_route(ctx: Context, renderer: Renderer, action: str, surface: str) -> Response:
    request = ctx.request
    settings = renderer.registry.settings
    api = surface == "api"
    if action == "csrf" or (action == "login" and request.method == "GET"):
        response = Response()
        token = ctx.csrf_token or await new_session(ctx, response, settings)
        output = (
            JSONResponse({"csrfToken": token})
            if api
            else await renderer.page(
                ctx,
                "obox/login.html",
                ctx.locale.gettext("Sign in"),
                csrf=token,
            )
        )
        if cookie := response.headers.get("set-cookie"):
            output.headers["set-cookie"] = cookie
        output.headers["Cache-Control"] = "no-store"
        return output
    if api:
        csrf_check(ctx.csrf_token, request.headers.get("X-CSRF-Token", ""))
        raw: object = await body(request) if action == "login" else {}
        if not is_object(raw):
            raise RequestError(422, "INVALID_INPUT", "Expected an object")
        data: Json = raw
    else:
        form = await request.form()
        csrf_check(ctx.csrf_token, str(form.get("_csrf", "")))
        data = dict(form)
    if action == "logout":
        await revoke_session(ctx.session, request.cookies.get(COOKIE))
        response = (
            Response(status_code=204) if api else navigate(request, ctx.url("/obox/auth/login"))
        )
        response.delete_cookie(
            COOKIE,
            path=ctx.path_prefix or "/",
            secure=settings.secure_cookies,
            httponly=True,
            samesite="lax",
        )
        return response
    username, password = data.get("username"), data.get("password")
    if not isinstance(username, str) or not isinstance(password, str):
        raise RequestError(422, "INVALID_INPUT", "Username and password are required")
    try:
        user = await authenticate(ctx.session, username, password)
    except RequestError as error:
        if api:
            raise
        return await renderer.page(
            ctx, "obox/login.html", ctx.locale.gettext("Sign in"), error=str(error), status=401
        )
    response = Response(status_code=204) if api else navigate(request, ctx.url(HOME_PATH))
    await new_session(ctx, response, settings, user)
    return response


async def administration(route: Route, ctx: Context, renderer: Renderer) -> Response:
    session = ctx.session
    user_page = route.action == "admin_user"
    permissions = renderer.registry.permissions - {SUPERUSER_PERMISSION}
    if ctx.request.method == "POST":
        form = await ctx.request.form()
        csrf_check(ctx.csrf_token, str(form.get("_csrf", "")))
        action = form.get("action")
        name = str(form.get("name", "")).strip()

        async def lookup(model: Any, key: str) -> Any:
            value = str(form.get(key, ""))
            if not value.isdecimal() or not (record := await session.get(model, int(value))):
                raise not_found()
            return record

        if user_page and action == "user-create":
            await create_user(session, name, str(form.get("password", "")))
        elif user_page and action in {"user-active", "user-password", "user-role"}:
            user = await lookup(User, "user")
            if user.superuser:
                raise RequestError(403, "FORBIDDEN", "Use the CLI to manage superusers")
            if action == "user-role":
                role_ids = {
                    int(value)
                    for value in form.getlist("roles")
                    if isinstance(value, str) and value.isdecimal()
                }
                if role_ids:
                    valid = set(
                        (await session.scalars(select(Role.id).where(Role.id.in_(role_ids)))).all()
                    )
                    if valid != role_ids:
                        raise not_found()
                await session.execute(delete(user_roles).where(user_roles.c.user_id == user.id))
                if role_ids:
                    await session.execute(
                        insert(user_roles),
                        [{"user_id": user.id, "role_id": role_id} for role_id in role_ids],
                    )
            else:
                if action == "user-active":
                    user.active = not user.active
                else:
                    password = str(form.get("password", ""))
                    if not 8 <= len(password) <= 1024:
                        raise RequestError(
                            422, "INVALID_INPUT", "Enter a password of 8-1024 characters"
                        )
                    user.password_hash = await invoke(passwords.hash, password)
                await session.execute(delete(LoginSession).where(LoginSession.user_id == user.id))
        elif not user_page and action in {"role-create", "role-save", "role-delete"}:
            if action == "role-delete":
                await session.delete(await lookup(Role, "role"))
            else:
                if not name or len(name) > 150:
                    raise RequestError(
                        422, "INVALID_INPUT", "Enter a role name of 1-150 characters"
                    )
                grants = {str(value) for value in form.getlist("permissions")}
                if grants - permissions:
                    raise RequestError(422, "INVALID_INPUT", "Unknown permission")
                role = Role(name=name) if action == "role-create" else await lookup(Role, "role")
                role.name = name
                session.add(role)
                await session.flush()
                await session.execute(
                    delete(role_permissions).where(role_permissions.c.role_id == role.id)
                )
                if grants:
                    await session.execute(
                        insert(role_permissions),
                        [{"role_id": role.id, "permission": permission} for permission in grants],
                    )
        else:
            raise RequestError(422, "INVALID_INPUT", "Unknown administration action")
        return navigate(ctx.request, ctx.url(route.path))

    roles = (await session.scalars(select(Role).order_by(Role.name))).all()
    if user_page:
        return await renderer.page(
            ctx,
            "obox/admin.html",
            ctx.locale.gettext("Users"),
            user_page=True,
            roles=roles,
            users=(await session.scalars(select(User).order_by(User.username))).all(),
            memberships=(await session.execute(select(user_roles))).all(),
        )
    return await renderer.page(
        ctx,
        "obox/admin.html",
        ctx.locale.gettext("Roles"),
        user_page=False,
        roles=roles,
        permissions=sorted(permissions),
        grants=(await session.execute(select(role_permissions))).all(),
    )
