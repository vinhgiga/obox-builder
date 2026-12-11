from collections import defaultdict
from collections.abc import Mapping
from dataclasses import replace
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from fastapi import Response
from sqlalchemy import delete, insert, select
from starlette.responses import JSONResponse

from obox.apps.routes import HOME_ROUTE, Route
from obox.conf import Settings
from obox.contrib.auth import (
    create_user,
    csrf_check,
    issue_session,
    login_user,
    passwords,
    read_session,
    revoke_session,
    revoke_user_sessions,
    set_password,
    user_principal,
)
from obox.contrib.auth.apps import LOGIN_ROUTE, AuthConfig, get_auth_config
from obox.contrib.auth.models import Role, User, role_permissions, user_roles
from obox.core.callbacks import invoke
from obox.core.errors import RequestError, not_found, unauthorized
from obox.core.principal import SUPERUSER_PERMISSION
from obox.query.state import is_object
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


async def login_response(ctx: Context, auth: AuthConfig, user: User) -> Response:
    principal = await user_principal(ctx.session, user)
    destination = await auth.login_destination(ctx.session, principal)
    if destination and destination.startswith("/") and not destination.startswith("//"):
        path = unquote(urlsplit(destination).path)
        if (
            not path.startswith("//")
            and "\\" not in path
            and not {".", ".."}.intersection(path.split("/"))
            and not any(ord(char) < 32 or ord(char) == 127 for char in destination + path)
        ):
            url = quote(destination, safe="/%:?#[]@!$&'()*+,;=")
            return navigate(ctx.request, ctx.url(url))
    return navigate(ctx.request, ctx.url_for(HOME_ROUTE))


async def login_page(
    ctx: Context, renderer: Renderer, auth: AuthConfig, csrf: str, error: RequestError | None = None
) -> Response:
    return await renderer.page(
        ctx,
        auth.login_template,
        ctx.locale.gettext("Sign in"),
        csrf=csrf,
        error=str(error) if error is not None else None,
        status=error.status if error is not None else 200,
        password_login=auth.password_login_enabled,
        login_links=[(label, ctx.url_for(name)) for label, name in auth.login_links],
    )


async def auth_route(ctx: Context, renderer: Renderer, action: str, surface: str) -> Response:
    request = ctx.request
    settings = renderer.registry.settings
    auth = get_auth_config(renderer.registry)
    assert auth is not None
    api = surface == "api"
    if action == "csrf" or (action == "login" and request.method == "GET"):
        response = Response()
        token = ctx.csrf_token
        if not token and auth.request_auth is None and (api or auth.password_login_enabled):
            token = await new_session(ctx, response, settings)
        if api and not token:
            raise RequestError(403, "CSRF_FAILED", "CSRF token missing or invalid")
        output = (
            JSONResponse({"csrfToken": token})
            if api
            else await login_page(ctx, renderer, auth, token)
        )
        if cookie := response.headers.get("set-cookie"):
            output.headers["set-cookie"] = cookie
        output.headers["Cache-Control"] = "no-store"
        return output
    data: Mapping[str, object]
    if api:
        csrf_check(ctx.csrf_token, request.headers.get("X-CSRF-Token", ""))
        raw: object = await body(request) if action == "login" else {}
        if not is_object(raw):
            raise RequestError(422, "INVALID_INPUT", "Expected an object")
        data = raw
    else:
        form = await request.form()
        csrf_check(ctx.csrf_token, str(form.get("_csrf", "")))
        data = {key: value for key, value in form.items() if key != "_csrf"}
    if action == "logout":
        await revoke_session(ctx.session, request.cookies.get(COOKIE))
        response = (
            Response(status_code=204)
            if api
            else navigate(request, ctx.url_for(LOGIN_ROUTE if auth.login_enabled else HOME_ROUTE))
        )
        response.delete_cookie(
            COOKIE,
            path=ctx.path_prefix or "/",
            secure=settings.secure_cookies,
            httponly=True,
            samesite="lax",
        )
        return response
    try:
        verified = await auth.authenticate_credentials(ctx.session, data)
        user = await login_user(ctx.session, verified.id) if verified is not None else None
        if user is None:
            raise RequestError(401, "UNAUTHORIZED", "Invalid username or password")
    except RequestError as error:
        if api or error.status not in {401, 403, 422}:
            raise
        await ctx.session.rollback()
        return await login_page(ctx, renderer, auth, ctx.csrf_token, error)
    response = Response(status_code=204) if api else await login_response(ctx, auth, user)
    await new_session(ctx, response, settings, user)
    return response


async def account_user(ctx: Context, value: str, *, lock: bool = False) -> User:
    if len(value) > 10 or not value.isdecimal() or not 1 <= (user_id := int(value)) < 2**31:
        raise not_found()
    user = await ctx.session.get(User, user_id, populate_existing=lock, with_for_update=lock)
    if user is None:
        raise not_found()
    return user


def require_regular_user(user: User) -> None:
    if user.superuser:
        raise RequestError(403, "FORBIDDEN", "Use the CLI to manage superusers")


async def account_route(route: Route, ctx: Context, renderer: Renderer) -> Response:
    assert ctx.user is not None
    auth = get_auth_config(renderer.registry)
    assert auth is not None
    if route.action == "profile":
        roles = await ctx.session.scalars(
            select(Role.name)
            .join(user_roles, user_roles.c.role_id == Role.id)
            .where(user_roles.c.user_id == ctx.user.id)
            .order_by(Role.name)
        )
        return await renderer.page(
            ctx,
            "obox/profile.html",
            ctx.locale.gettext("Profile"),
            roles=roles.all(),
            password_login=auth.password_login_enabled,
        )

    request = ctx.request
    target = request.path_params.get("user_id")
    form = await request.form() if route.method == "POST" else None
    if form is not None:
        csrf_check(ctx.csrf_token, str(form.get("_csrf", "")))
    user = await account_user(ctx, target or str(ctx.user.id), lock=form is not None)
    if target is not None:
        require_regular_user(user)
    elif not user.active:
        raise unauthorized()

    back = (
        ctx.url_for("obox-admin-user-detail", user_id=user.id)
        if target is not None
        else ctx.url_for("obox-profile")
    )
    error = None
    if form is not None:
        try:
            password = str(form.get("password", ""))
            if password != form.get("confirm_password"):
                raise RequestError(422, "INVALID_INPUT", "Passwords do not match")
            if target is None:
                current = str(form.get("current_password", ""))
                if len(current) > 1024 or not await invoke(
                    passwords.verify, current, user.password_hash
                ):
                    raise RequestError(422, "INVALID_INPUT", "Current password is incorrect")
            await set_password(
                ctx.session, user, password, validate_password=auth.validate_password
            )
        except RequestError as failure:
            error = str(failure)
        else:
            response = navigate(request, back)
            if target is None:
                await new_session(ctx, response, renderer.registry.settings, user)
            return response

    return await renderer.page(
        ctx,
        "obox/reset_password.html",
        ctx.locale.gettext("Reset password")
        if target is not None
        else ctx.locale.gettext("Change password"),
        username=user.username,
        require_current=target is None,
        back=back,
        error=error,
        status=422 if error is not None else 200,
    )


async def administration(route: Route, ctx: Context, renderer: Renderer) -> Response:
    session = ctx.session
    auth = get_auth_config(renderer.registry)
    assert auth is not None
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
            await create_user(
                session,
                name,
                str(form.get("password", "")),
                validate_password=auth.validate_password,
            )
        elif user_page and action in {"user-active", "user-password", "user-role"}:
            user = await account_user(ctx, str(form.get("user", "")), lock=True)
            require_regular_user(user)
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
            elif action == "user-active":
                user.active = not user.active
                await revoke_user_sessions(session, user.id)
            else:
                await set_password(
                    session,
                    user,
                    str(form.get("password", "")),
                    validate_password=auth.validate_password,
                )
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
        return navigate(ctx.request, ctx.url_for(route))

    if user_page:
        if target := ctx.request.path_params.get("user_id"):
            user = await account_user(ctx, target)
            require_regular_user(user)
            assigned = await session.scalars(
                select(user_roles.c.role_id).where(user_roles.c.user_id == user.id)
            )
            return await renderer.page(
                ctx,
                "obox/user.html",
                user.username,
                user=user,
                roles=(await session.scalars(select(Role).order_by(Role.name))).all(),
                assigned=set(assigned),
            )

        memberships: dict[int, list[str]] = defaultdict(list)
        for user_id, role_name in await session.execute(
            select(user_roles.c.user_id, Role.name)
            .join(Role, Role.id == user_roles.c.role_id)
            .order_by(Role.name)
        ):
            memberships[user_id].append(role_name)
        return await renderer.page(
            ctx,
            "obox/users.html",
            ctx.locale.gettext("Users"),
            users=(await session.scalars(select(User).order_by(User.username))).all(),
            memberships=memberships,
        )
    tree: dict[str, dict[str, list[dict[str, str]]]] = {}
    for permission in sorted(permissions):
        app, resource, action = permission.split(".")
        tree.setdefault(app, {}).setdefault(resource, []).append(
            {"label": action, "value": permission, "selected_label": permission}
        )
    grants_by_role: dict[int, list[str]] = defaultdict(list)
    for role_id, permission in await session.execute(select(role_permissions)):
        grants_by_role[role_id].append(permission)
    return await renderer.page(
        ctx,
        "obox/admin.html",
        ctx.locale.gettext("Roles"),
        roles=(await session.scalars(select(Role).order_by(Role.name))).all(),
        permission_tree=[
            {
                "label": app,
                "children": [
                    {"label": resource, "children": actions}
                    for resource, actions in resources.items()
                ],
            }
            for app, resources in tree.items()
        ],
        grants=grants_by_role,
    )
