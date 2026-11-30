"""CSRF tokens for native request and response objects."""

from __future__ import annotations

import secrets
import string
from hmac import compare_digest
from typing import Any
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from obox.conf import global_settings, settings
from obox.core.exceptions import PermissionDenied
from obox.web.http import form_media_type

_CHARS = string.ascii_letters + string.digits


def _secret(value: str) -> str | None:
    if len(value) not in (32, 64) or any(char not in _CHARS for char in value):
        return None
    if len(value) == 32:
        return value
    mask, cipher = value[:32], value[32:]
    return "".join(
        _CHARS[(_CHARS.index(right) - _CHARS.index(left)) % len(_CHARS)]
        for left, right in zip(mask, cipher, strict=True)
    )


def _new_secret() -> str:
    return "".join(secrets.choice(_CHARS) for _ in range(32))


def _cookie_secret(request: Request) -> str | None:
    config = settings if settings.configured else global_settings
    return _secret(request.cookies.get(config.CSRF_COOKIE_NAME, ""))


def rotate_token(request: Request) -> None:
    request.scope.setdefault("_obox_csrf", {})["secret"] = _new_secret()


def get_token(request: Request) -> str:
    state = request.scope.setdefault("_obox_csrf", {})
    secret = state.get("secret") or _cookie_secret(request) or _new_secret()
    state["secret"] = secret
    mask = "".join(secrets.choice(_CHARS) for _ in range(32))
    cipher = "".join(
        _CHARS[(_CHARS.index(left) + _CHARS.index(right)) % len(_CHARS)]
        for left, right in zip(mask, secret, strict=True)
    )
    return mask + cipher


async def check_csrf(request: Request, *, form: bool = True) -> None:
    if request.method in ("GET", "HEAD", "OPTIONS", "TRACE"):
        return
    config = settings if settings.configured else global_settings
    target = f"{request.url.scheme}://{request.url.netloc}"
    origin = request.headers.get("origin")
    if origin is not None and origin != target and origin not in config.CSRF_TRUSTED_ORIGINS:
        raise PermissionDenied("Origin checking failed.")
    if origin is None and request.url.scheme == "https":
        try:
            referer = urlsplit(request.headers.get("referer", ""))
        except ValueError as exc:
            raise PermissionDenied("Referer checking failed.") from exc
        source = f"{referer.scheme}://{referer.netloc}"
        if referer.scheme != "https" or (
            source != target and source not in config.CSRF_TRUSTED_ORIGINS
        ):
            raise PermissionDenied("Referer checking failed.")
    expected = _cookie_secret(request)
    if expected is None:
        raise PermissionDenied("CSRF verification failed.")
    provided = request.headers.get("x-csrftoken", "")
    if (
        form
        and request.method == "POST"
        and form_media_type(request)
        in {
            "application/x-www-form-urlencoded",
            "multipart/form-data",
        }
    ):
        token = (await request.form()).get("csrfmiddlewaretoken")
        if isinstance(token, str) and token:
            provided = token
    actual = _secret(provided)
    if actual is None or not compare_digest(expected, actual):
        raise PermissionDenied("CSRF verification failed.")


async def check_api_csrf(request: Request, principal: Any) -> None:
    if request.cookies and getattr(request.state, "obox_bearer_principal", None) is not principal:
        await check_csrf(request, form=False)


class CsrfCookieMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # Routers copy the scope before dispatching, so share a request-local container.
        state: dict[str, str] = {}
        scope["_obox_csrf"] = state

        async def send_with_cookie(message: Message) -> None:
            if message["type"] == "http.response.start" and (secret := state.get("secret")):
                config = settings if settings.configured else global_settings
                response = Response()
                response.raw_headers = list(message.get("headers", ()))
                response.set_cookie(
                    config.CSRF_COOKIE_NAME,
                    secret,
                    max_age=config.CSRF_COOKIE_AGE,
                    path=config.CSRF_COOKIE_PATH,
                    domain=config.CSRF_COOKIE_DOMAIN,
                    httponly=config.CSRF_COOKIE_HTTPONLY,
                    samesite=config.CSRF_COOKIE_SAMESITE,
                    secure=config.CSRF_COOKIE_SECURE,
                )
                vary = response.headers.get("Vary", "").lower().split(",")
                if "cookie" not in (name.strip() for name in vary):
                    response.headers.add_vary_header("Cookie")
                message["headers"] = response.raw_headers
            await send(message)

        await self.app(scope, receive, send_with_cookie)
