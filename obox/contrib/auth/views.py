"""Login, logout, account landing, and self-service profile screens."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from obox.contrib.auth.password_reset import router as password_reset_router
from obox.core.exceptions import BuilderValidationError, PermissionDenied
from obox.middleware.csrf import check_csrf, get_token, rotate_token
from obox.web.dependencies import _RoutePermission
from obox.web.http import read_form
from obox.web.i18n import N_, context, translate
from obox.web.navigation import navigation
from obox.web.rendering import template_response
from obox.web.routes import OboxRoute, authentication_challenge

if TYPE_CHECKING:
    from obox.contrib.auth.apps import Auth
    from obox.runtime.context import Context
    from obox.runtime.runtime import _Runtime


def safe_redirect_url(request: Request, target: str) -> str | None:
    target = target.strip()
    if (
        not target
        or len(target) > 2048
        or "\\" in target
        or target.startswith("///")
        or any(ord(character) < 32 or ord(character) == 127 for character in target)
    ):
        return None
    try:
        url = urlsplit(target)
    except ValueError:
        return None
    if url.scheme and url.scheme.lower() not in {"http", "https"}:
        return None
    if url.scheme and not url.netloc:
        return None
    if url.netloc and url.netloc.casefold() != request.url.netloc.casefold():
        return None
    if request.url.scheme == "https" and url.scheme.lower() == "http":
        return None
    return target


def router(app: _Runtime, auth: Auth) -> APIRouter:
    routes = APIRouter(prefix=auth.prefix, route_class=OboxRoute)

    async def login(request: Request) -> Response:
        error, status = "", 200
        redirect_to = request.query_params.get(auth.redirect_field_name, "")
        if request.method == "POST":
            form = await read_form(request)
            redirect_to = str(form.get(auth.redirect_field_name, redirect_to))
            if any(len(form.getlist(key)) != 1 for key in form):
                raise PermissionDenied("Invalid login form.")
            await check_csrf(request)
            token = await auth.login(
                str(form.get("username", "")),
                str(form.get("password", "")),
                previous=auth.get_token(request),
                request=request,
            )
            if token:
                target = safe_redirect_url(request, redirect_to)
                principal = (
                    await auth.backend.resolve(token, request=request)
                    if target is None and auth.login_redirect is not None
                    else None
                )
                response = RedirectResponse(
                    target or await auth.get_login_redirect_url(request, principal),
                    status_code=303,
                )
                auth.set_cookie(response, auth.cookie_name, token, auth.max_age)
                rotate_token(request)
                response.headers["cache-control"] = "no-store"
                return response
            error, status = N_("Invalid username or password."), 401
        rendered = await template_response(
            app.templates,
            request=request,
            name=auth.login_template,
            context={
                **context(request),
                "title": translate(request, "Sign in"),
                "site_title": app.app.title,
                "navigation": [],
                "error": error,
                "login_label": auth.login_label,
                "redirect_field_name": auth.redirect_field_name,
                "redirect_to": redirect_to,
                "csrf_token": get_token(request),
                "password_reset_url": auth.password_reset_url(request),
            },
            status_code=status,
            headers={"cache-control": "no-store"},
        )
        if status == 401:
            rendered.headers["WWW-Authenticate"] = authentication_challenge(request, auth)
        return rendered

    async def logout(request: Request) -> Response:
        await read_form(request)
        await check_csrf(request)
        await auth.logout(auth.get_token(request), request=request)
        response = RedirectResponse(auth.login_url(request), status_code=303)
        auth.set_cookie(response, auth.cookie_name, "", 0)
        response.headers["cache-control"] = "no-store"
        return response

    async def profile(request: Request) -> Response:
        principal = await auth.principal(request)
        if not principal.is_authenticated:
            return RedirectResponse(auth.login_url(request), status_code=303)
        backend = auth.backend
        user_model = getattr(backend, "user_model", None)
        load_user = getattr(backend, "get_user", None)
        hash_password = getattr(backend, "hash_password", None)
        verify_password = getattr(backend, "verify_password", None)
        can_change_password = (
            user_model is not None and callable(hash_password) and callable(verify_password)
        )
        username_field = str(getattr(backend, "username_field", "username"))

        async def render(
            ctx: Context,
            user: Any | None,
            *,
            status: int = 200,
            errors: Mapping[str, list[str]] | None = None,
        ) -> HTMLResponse:
            def value(name: str) -> str:
                if user is None:
                    return ""
                return str(getattr(user, name, "") or "")

            return cast(
                HTMLResponse,
                await template_response(
                    app.templates,
                    request=request,
                    name="obox/profile.html",
                    context={
                        **context(request),
                        "title": translate(request, "Account"),
                        "site_title": app.app.title,
                        "navigation": await navigation(app, request, ctx),
                        "principal": ctx.principal,
                        "auth": auth,
                        "csrf_token": get_token(request),
                        "profile": {
                            "username": value(username_field) or principal.username,
                            "email": value("email"),
                            "first_name": value("first_name"),
                            "last_name": value("last_name"),
                            "department": value("department"),
                            "is_active": bool(getattr(user, "is_active", principal.is_active)),
                            "is_superuser": bool(
                                getattr(
                                    user,
                                    "is_superuser",
                                    getattr(principal, "is_superuser", False),
                                )
                            ),
                            "roles": sorted(str(role) for role in getattr(principal, "roles", ())),
                        },
                        "can_change_password": can_change_password,
                        "errors": dict(errors or {}),
                        "saved": request.query_params.get("saved") == "1",
                        "profile_url": auth.profile_url(request),
                    },
                    status_code=status,
                    headers={"cache-control": "no-store"},
                ),
            )

        new_password = ""
        username = principal.username
        async with app.uow(principal=principal, request=request, source="ui") as ctx:
            user = None
            if user_model is not None:
                if callable(load_user):
                    user = await cast(Any, load_user)(ctx.session, principal.id, request=request)
                else:
                    user = await ctx.session.get(user_model, principal.id)
                if user is None:
                    return RedirectResponse(auth.login_url(request), status_code=303)

            if request.method == "GET":
                return await render(ctx, user)

            if not can_change_password:
                raise PermissionDenied(N_("Password changes are not supported by this backend."))
            form = await read_form(request)
            await check_csrf(request)
            if any(len(form.getlist(key)) != 1 for key in form):
                raise BuilderValidationError(
                    {"__all__": [N_("Duplicate form fields are not permitted.")]}
                )
            current_password = str(form.get("current_password", ""))
            new_password = str(form.get("password", ""))
            confirmation = str(form.get("confirm_password", ""))
            errors: dict[str, list[str]] = {}
            if not current_password:
                errors["current_password"] = [N_("This field is required.")]
            elif len(current_password) > 1024:
                errors["current_password"] = [N_("Use at most 1024 characters.")]
            elif not await cast(Any, verify_password)(
                current_password, getattr(user, "password_hash", None)
            ):
                errors["current_password"] = [N_("Current password is incorrect.")]
            if not new_password:
                errors["password"] = [N_("This field is required.")]
            elif new_password != confirmation:
                errors["confirm_password"] = [N_("Passwords do not match.")]
            encoded = None
            if new_password:
                try:
                    encoded = await cast(Any, hash_password)(new_password, user=user)
                except BuilderValidationError as error:
                    errors.setdefault("password", []).extend(error.errors.get("password", []))
            if errors:
                return await render(ctx, user, status=422, errors=errors)
            if encoded is None or user is None:
                raise PermissionDenied(N_("Password changes are not supported by this backend."))
            user.password_hash = encoded
            username = str(getattr(user, username_field, principal.username))

        token = await auth.login(
            username,
            new_password,
            previous=auth.get_token(request),
            request=request,
        )
        if token is None:
            response = RedirectResponse(auth.login_url(request), status_code=303)
            auth.set_cookie(response, auth.cookie_name, "", 0)
        else:
            response = RedirectResponse(f"{auth.profile_url(request)}?saved=1", status_code=303)
            auth.set_cookie(response, auth.cookie_name, token, auth.max_age)
            rotate_token(request)
        response.headers["cache-control"] = "no-store"
        return response

    account_policy = (
        [Depends(_RoutePermission("auth.use_account", True, False))]
        if app._enforce_permissions
        else None
    )
    routes.add_api_route(
        "/profile",
        profile,
        methods=["GET", "POST"],
        name=auth.profile_route,
        dependencies=account_policy,
        include_in_schema=False,
    )
    routes.add_api_route(
        "/login", login, methods=["GET", "POST"], name=auth.login_route, include_in_schema=False
    )
    routes.add_api_route(
        "/logout", logout, methods=["POST"], name=auth.logout_route, include_in_schema=False
    )
    routes.include_router(password_reset_router(app, auth))
    return routes
