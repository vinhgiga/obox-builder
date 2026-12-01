"""Django-style password reset views."""

from __future__ import annotations

import base64
import binascii
import ipaddress
import logging
import re
import unicodedata
from collections.abc import Mapping
from inspect import isawaitable, iscoroutinefunction
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import StatementError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData

from obox.contrib.auth.mail import send_mail
from obox.contrib.auth.tokens import PasswordResetTokenGenerator
from obox.core.exceptions import BuilderValidationError, ImproperlyConfigured
from obox.core.principal import ANONYMOUS
from obox.middleware.csrf import check_csrf, get_token
from obox.web.http import read_form
from obox.web.i18n import N_, context, translate
from obox.web.rendering import render_template, template_response
from obox.web.routes import OboxRoute

if TYPE_CHECKING:
    from obox.contrib.auth.apps import Auth
    from obox.runtime.runtime import _Runtime


logger = logging.getLogger("obox.contrib.auth")
RESET_URL_TOKEN = "set-password"  # noqa: S105
_EMAIL_USER_RE = re.compile(
    r'(^[-!#$%&\'*+/=?^_`{}|~0-9A-Z]+(\.[-!#$%&\'*+/=?^_`{}|~0-9A-Z]+)*\Z'
    r'|^"([\001-\010\013\014\016-\037!#-\[\]-\177]|'
    r'\\[\001-\011\013\014-\177])*"\Z)',
    re.IGNORECASE,
)
_EMAIL_DOMAIN_RE = re.compile(
    r"^[a-z\u00a1-\uffff0-9](?:[a-z\u00a1-\uffff0-9-]{0,61}[a-z\u00a1-\uffff0-9])?"
    r"(?:\.(?!-)[a-z\u00a1-\uffff0-9-]{1,63}(?<!-))*"
    r"\.(?!-)(?:[a-z\u00a1-\uffff-]{2,63}|xn--[a-z0-9]{1,59})(?<!-)\Z",
    re.IGNORECASE,
)
_EMAIL_LITERAL_RE = re.compile(r"\[([A-F0-9:.]+)\]\Z", re.IGNORECASE)


def _token_generator(app: _Runtime, auth: Auth) -> PasswordResetTokenGenerator:
    secret = auth._secret or app.settings.secret_key
    if not secret:
        raise ImproperlyConfigured("Configure SECRET_KEY before using password reset.")
    return PasswordResetTokenGenerator(
        secret,
        secret_fallbacks=auth.secret_key_fallbacks,
        timeout=auth.password_reset_timeout,
    )


def _decode_uid(user_model: type[Any], uidb64: str) -> Any:
    padding = "=" * (-len(uidb64) % 4)
    raw = base64.b64decode(uidb64 + padding, altchars=b"-_", validate=True).decode()
    pk_type = inspect(user_model).primary_key[0].type.python_type
    return raw if pk_type is str else pk_type(raw)


async def _load_user(auth: Auth, user_model: type[Any], uidb64: str) -> Any | None:
    factory = getattr(auth.backend, "session_factory", None)
    if factory is None:
        return None
    try:
        user_id = _decode_uid(user_model, uidb64)
        async with factory() as db:
            return await db.get(user_model, user_id)
    except (
        ValueError,
        TypeError,
        OverflowError,
        UnicodeDecodeError,
        binascii.Error,
        StatementError,
        NotImplementedError,
    ):
        return None


def _usable_password(user: Any) -> bool:
    has_usable_password = getattr(user, "has_usable_password", None)
    if callable(has_usable_password):
        return bool(has_usable_password())
    password = getattr(user, "password_hash", getattr(user, "password", None))
    return isinstance(password, str) and bool(password) and not password.startswith("!")


def _unicode_ci_compare(left: str, right: str) -> bool:
    return unicodedata.normalize("NFKC", left).casefold() == unicodedata.normalize(
        "NFKC", right
    ).casefold()


def _valid_email(email: str) -> bool:
    if not email or "@" not in email or len(email) > 254:
        return False
    username, domain = email.rsplit("@", 1)
    if not _EMAIL_USER_RE.match(username):
        return False
    if domain == "localhost" or _EMAIL_DOMAIN_RE.match(domain):
        return True
    literal = _EMAIL_LITERAL_RE.fullmatch(domain)
    if literal:
        try:
            ipaddress.ip_address(literal[1])
            return True
        except ValueError:
            pass
    return False


def _reset_link(request: Request, auth: Auth, uid: str, token: str) -> tuple[str, str, str]:
    route_url = request.url_for(auth.password_reset_confirm_route, uidb64=uid, token=token)
    route_path = route_url.path
    if auth.password_reset_base_url:
        try:
            base = urlsplit(auth.password_reset_base_url)
            base_port = base.port
        except ValueError as error:
            raise ImproperlyConfigured(
                "PASSWORD_RESET_BASE_URL must be an absolute HTTP(S) origin."
            ) from error
        if (
            base.scheme not in {"http", "https"}
            or not base.netloc
            or base.hostname is None
            or (base_port is not None and not 1 <= base_port <= 65535)
            or base.username is not None
            or base.password is not None
            or base.path not in {"", "/"}
            or base.query
            or base.fragment
        ):
            raise ImproperlyConfigured(
                "PASSWORD_RESET_BASE_URL must be an absolute HTTP(S) origin."
            )
        if auth.secure and base.scheme != "https":
            raise ImproperlyConfigured(
                "PASSWORD_RESET_BASE_URL must use HTTPS when secure auth is enabled."
            )
        url = urlunsplit((base.scheme, base.netloc, route_path, "", ""))
    else:
        url = str(route_url)
    parts = urlsplit(url)
    return url, parts.scheme, parts.netloc


async def _send_reset_emails(
    app: _Runtime, auth: Auth, request: Request, email: str
) -> None:
    backend = auth.backend
    user_model = getattr(backend, "user_model", None)
    factory = getattr(backend, "session_factory", None)
    if user_model is None or factory is None:
        return
    email_field = str(getattr(user_model, "EMAIL_FIELD", "email"))
    email_column = getattr(user_model, email_field, None)
    active_column = getattr(user_model, "is_active", None)
    if email_column is None or active_column is None:
        return

    async with factory() as db:
        users = (
            await db.scalars(
                select(user_model).where(
                    func.lower(email_column) == email.lower(),
                    active_column.is_(True),
                )
            )
        ).all()

    token_generator = _token_generator(app, auth)
    for user in users:
        user_email = getattr(user, email_field, None)
        if (
            not isinstance(user_email, str)
            or not _unicode_ci_compare(email, user_email)
            or not _usable_password(user)
        ):
            continue
        identity = inspect(user).identity
        user_id = identity[0] if identity else getattr(user, "id", None)
        uid = base64.urlsafe_b64encode(str(user_id).encode()).rstrip(b"=").decode()
        token = token_generator.make_token(user)
        try:
            reset_url, protocol, domain = _reset_link(request, auth, uid, token)
            values = {
                "email": user_email,
                "domain": domain,
                "site_name": app.app.title,
                "uid": uid,
                "user": user,
                "username": str(getattr(user, getattr(backend, "username_field", "username"), "")),
                "token": token,
                "protocol": protocol,
                "reset_url": reset_url,
            }
            render_context = {**context(request), **values}
            subject = await render_template(
                app.templates.env, auth.password_reset_subject_template, render_context
            )
            message = await render_template(
                app.templates.env, auth.password_reset_email_template, render_context
            )
            if auth.email_sender is None:
                await run_in_threadpool(
                    send_mail,
                    subject,
                    message,
                    auth.default_from_email,
                    [user_email],
                    host=auth.email_host,
                    port=auth.email_port,
                    username=auth.email_host_user,
                    password=auth.email_host_password,
                    use_tls=auth.email_use_tls,
                    use_ssl=auth.email_use_ssl,
                )
            elif iscoroutinefunction(auth.email_sender):
                await auth.email_sender(subject, message, auth.default_from_email, [user_email])
            else:
                result = await run_in_threadpool(
                    auth.email_sender, subject, message, auth.default_from_email, [user_email]
                )
                if isawaitable(result):
                    await result
        except Exception:
            logger.exception("Failed to send password reset email to user %s", user_id)


async def _render(
    app: _Runtime,
    auth: Auth,
    request: Request,
    template: str,
    *,
    title: str,
    csrf: str = "",
    errors: Mapping[str, list[str]] | None = None,
    email: str = "",
    validlink: bool = False,
) -> HTMLResponse:
    return cast(
        HTMLResponse,
        await template_response(
            app.templates,
            request=request,
            name=template,
            context={
                **context(request),
                "title": translate(request, title),
                "site_title": app.app.title,
                "navigation": [],
                "principal": ANONYMOUS,
                "auth": auth,
                "csrf": csrf,
                "errors": dict(errors or {}),
                "email": email,
                "validlink": validlink,
                "login_url": auth.login_url(request),
                "password_reset_url": auth.password_reset_url(request),
            },
            headers={"cache-control": "no-store"},
        ),
    )


def router(app: _Runtime, auth: Auth) -> APIRouter:
    routes = APIRouter(route_class=OboxRoute)

    async def password_reset(request: Request) -> Response:
        errors: dict[str, list[str]] = {}
        email = ""
        if request.method == "POST":
            await check_csrf(request)
            form = await read_form(request)
            if any(len(form.getlist(key)) != 1 for key in form):
                raise BuilderValidationError(
                    {"__all__": [N_("Duplicate form fields are not permitted.")]}
                )
            email = str(form.get("email", "")).strip()
            if not email:
                errors["email"] = [N_("This field is required.")]
            elif not _valid_email(email):
                errors["email"] = [N_("Enter a valid email address.")]
            if not errors:
                await _send_reset_emails(app, auth, request, email)
                return RedirectResponse(auth.password_reset_done_url(request), status_code=303)

        return await _render(
            app,
            auth,
            request,
            "obox/auth/password_reset_form.html",
            title="Password reset",
            csrf=get_token(request),
            errors=errors,
            email=email,
        )

    async def password_reset_done(request: Request) -> HTMLResponse:
        return await _render(
            app,
            auth,
            request,
            "obox/auth/password_reset_done.html",
            title="Password reset sent",
        )

    async def password_reset_confirm(request: Request, uidb64: str, token: str) -> Response:
        form: FormData | None = None
        if request.method == "POST":
            await check_csrf(request)
            form = await read_form(request)
        if form is not None and any(len(form.getlist(key)) != 1 for key in form):
            raise BuilderValidationError(
                {"__all__": [N_("Duplicate form fields are not permitted.")]}
            )

        backend = auth.backend
        user_model = getattr(backend, "user_model", None)
        user = await _load_user(auth, user_model, uidb64) if user_model is not None else None
        submitted_token = (
            request.cookies.get(auth.password_reset_cookie, "")
            if token == RESET_URL_TOKEN
            else token
        )
        validlink = user is not None and _token_generator(app, auth).check_token(
            user, submitted_token
        )

        if validlink and token != RESET_URL_TOKEN:
            redirect_url = request.url_for(
                auth.password_reset_confirm_route,
                uidb64=uidb64,
                token=RESET_URL_TOKEN,
            )
            redirect = RedirectResponse(str(redirect_url), status_code=302)
            auth.set_cookie(
                redirect,
                auth.password_reset_cookie,
                submitted_token,
                max(auth.password_reset_timeout, 1),
            )
            redirect.headers["cache-control"] = "no-store"
            return redirect

        errors: dict[str, list[str]] = {}
        if validlink and form is not None:
            if user_model is None:
                raise ImproperlyConfigured("The auth backend does not expose a user model.")
            password1 = str(form.get("new_password1", ""))
            password2 = str(form.get("new_password2", ""))
            if not password1:
                errors["new_password1"] = [N_("This field is required.")]
            elif len(password1) > 1024:
                errors["new_password1"] = [N_("Use at most 1024 characters.")]
            if not password2:
                errors["new_password2"] = [N_("This field is required.")]
            if password1 and password2 and password1 != password2:
                errors["new_password2"] = [N_("The two password fields did not match.")]
            encoded = None
            if password1 and password1 == password2 and not errors:
                hash_password = getattr(backend, "hash_password", None)
                if not callable(hash_password):
                    raise ImproperlyConfigured("The auth backend does not support password resets.")
                try:
                    encoded = await hash_password(password1, user=user)
                except BuilderValidationError as error:
                    errors.setdefault("new_password2", []).extend(
                        error.errors.get("password", [])
                    )
            if not errors and encoded is not None:
                factory = getattr(backend, "session_factory", None)
                if factory is None:
                    raise ImproperlyConfigured(
                        "The auth backend does not expose a session factory."
                    )
                try:
                    user_id = _decode_uid(user_model, uidb64)
                    async with factory.begin() as db:
                        current_user = await db.get(user_model, user_id)
                        if current_user is None or not _token_generator(app, auth).check_token(
                            current_user, submitted_token
                        ):
                            validlink = False
                        else:
                            current_user.password_hash = encoded
                except (
                    ValueError,
                    TypeError,
                    OverflowError,
                    UnicodeDecodeError,
                    binascii.Error,
                    StatementError,
                ):
                    validlink = False
                if validlink:
                    response = RedirectResponse(
                        auth.password_reset_complete_url(request), status_code=303
                    )
                    auth.set_cookie(response, auth.password_reset_cookie, "", 0)
                    response.headers["cache-control"] = "no-store"
                    return response

        return await _render(
            app,
            auth,
            request,
            "obox/auth/password_reset_confirm.html",
            title="Enter new password" if validlink else "Password reset unsuccessful",
            csrf=get_token(request) if validlink else "",
            errors=errors,
            validlink=validlink,
        )

    async def password_reset_complete(request: Request) -> HTMLResponse:
        return await _render(
            app,
            auth,
            request,
            "obox/auth/password_reset_complete.html",
            title="Password reset complete",
        )

    routes.add_api_route(
        "/password_reset/",
        password_reset,
        methods=["GET", "POST"],
        name=auth.password_reset_route,
        include_in_schema=False,
    )
    routes.add_api_route(
        "/password_reset/done/",
        password_reset_done,
        methods=["GET"],
        name=auth.password_reset_done_route,
        include_in_schema=False,
    )
    routes.add_api_route(
        "/reset/{uidb64}/{token}/",
        password_reset_confirm,
        methods=["GET", "POST"],
        name=auth.password_reset_confirm_route,
        include_in_schema=False,
    )
    routes.add_api_route(
        "/reset/done/",
        password_reset_complete,
        methods=["GET"],
        name=auth.password_reset_complete_route,
        include_in_schema=False,
    )
    return routes
