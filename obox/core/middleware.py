from __future__ import annotations

import logging
import secrets
import time
import uuid
from typing import Any, cast

from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware as StarletteTrustedHost
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from obox.data.model import sticky_write_reads
from obox.infra.i18n import gettext_noop
from obox.infra.runtime import current
from obox.infra.sessions import SessionData

access_logger = logging.getLogger("obox.access")
FORM_TYPES = ("application/x-www-form-urlencoded", "multipart/form-data")


class _HttpMiddleware:
    def __init__(self, app: ASGIApp, *, reg: Any = None) -> None:
        self.app, self.reg = app, reg

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        await self.handle(scope, receive, send)

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.app(scope, receive, send)


class RequestIDMiddleware(_HttpMiddleware):
    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        req_id = Headers(scope=scope).get("x-request-id") or uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = req_id
        start, status_code = time.perf_counter(), 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                MutableHeaders(scope=message)["X-Request-ID"] = req_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            access_logger.info(
                "request_id=%s method=%s path=%s status=%d duration_ms=%.2f",
                req_id,
                scope.get("method", ""),
                scope.get("path", ""),
                status_code,
                (time.perf_counter() - start) * 1000.0,
            )


class TrustedHostMiddleware:
    def __init__(self, app: ASGIApp, *, reg: Any = None) -> None:
        allowed = list(reg.settings.ALLOWED_HOSTS) if reg is not None else ["*"]
        if reg is not None and reg.settings.DEBUG and "*" not in allowed:
            for dev_host in ("localhost", "127.0.0.1", "test", "testserver"):
                if dev_host not in allowed:
                    allowed.append(dev_host)
        self.inner = StarletteTrustedHost(app, allowed_hosts=allowed)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.inner(scope, receive, send)


def _apply_security_headers(headers: MutableHeaders, scope: Scope, reg: Any) -> None:
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("Referrer-Policy", "same-origin")
    headers.setdefault("X-Frame-Options", "DENY")
    if reg is not None:
        if reg.settings.CSP_POLICY:
            headers.setdefault("Content-Security-Policy", reg.settings.CSP_POLICY)
        if not reg.settings.DEBUG:
            headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if (locale := scope.get("state", {}).get("obox_locale")) is not None:
        headers["Content-Language"] = locale.language
        vary = [v.strip() for v in headers.get("Vary", "").split(",") if v.strip()]
        if "accept-language" not in (v.lower() for v in vary):
            vary.append("Accept-Language")
        headers["Vary"] = ", ".join(vary)
    if headers.get("content-type", "").startswith("text/html"):
        headers.setdefault("Cache-Control", "private, no-cache")


class SecurityHeadersMiddleware(_HttpMiddleware):
    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        reg = self.reg

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                _apply_security_headers(MutableHeaders(scope=message), scope, reg)
            await send(message)

        await self.app(scope, receive, send_wrapper)


class CompressionMiddleware:
    def __init__(self, app: ASGIApp, *, reg: Any = None) -> None:
        self.inner = GZipMiddleware(app, minimum_size=500)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.inner(scope, receive, send)


class StaticFilesMiddleware(_HttpMiddleware):
    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        resolver = getattr(getattr(scope.get("app"), "state", None), "static_resolver", None)
        if resolver is None:
            await self.app(scope, receive, send)
            return
        prefix = resolver.static_url_prefix
        root_path, raw_path = scope.get("root_path", ""), scope.get("path", "")
        path = (
            raw_path.removeprefix(root_path)
            if root_path and raw_path.startswith(root_path + "/")
            else raw_path
        )
        if path == prefix or path.startswith(prefix + "/"):
            if scope.get("method", "GET") not in ("GET", "HEAD"):
                response: Response = PlainTextResponse("Method Not Allowed", status_code=405)
            else:
                try:
                    response = resolver.serve(path.removeprefix(prefix).lstrip("/"), scope)
                except Exception:  # noqa: BLE001
                    response = PlainTextResponse("Not Found", status_code=404)
                    response.headers["Cache-Control"] = "no-store"
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


class _BodyTooLargeError(Exception):
    pass


def _limited_receive(receive: Receive, max_size: int) -> Receive:
    received_bytes = 0

    async def wrapper() -> Message:
        nonlocal received_bytes
        msg = await receive()
        if msg["type"] == "http.request":
            received_bytes += len(msg.get("body", b""))
            if received_bytes > max_size:
                raise _BodyTooLargeError
        return msg

    return wrapper


class DatabaseSessionMiddleware(_HttpMiddleware):
    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        reg = self.reg or scope["app"].state.registry
        limited = _limited_receive(receive, reg.settings.MAX_REQUEST_SIZE)
        response_started = False
        with reg.bind_request_context(Request(scope, limited)) as ctx:
            scope.setdefault("state", {})["obox_ctx"] = ctx
            scope["state"]["obox_locale"] = ctx.locale
            async with ctx.unit_of_work() as uow:

                async def send_wrapper(message: Message) -> None:
                    nonlocal response_started
                    if message["type"] == "http.response.start":
                        await uow.finish_status(int(message["status"]))
                        response_started = True
                        if ctx.settings.DEBUG:
                            MutableHeaders(scope=message)["X-Obox-Queries"] = str(ctx.queries)
                    await send(message)

                try:
                    await self.app(scope, limited, send_wrapper)
                    if not response_started:
                        await uow.finish_status(200)
                except _BodyTooLargeError:
                    await uow.rollback()
                    if not response_started:
                        await PlainTextResponse("Request entity too large", status_code=413)(
                            scope, receive, send
                        )


async def _load_session(reg: Any, raw_cookie: str | None) -> SessionData:
    try:
        session_data = await reg.session_backend.load(raw_cookie)
    except OperationalError:
        session_data = SessionData()
    session_data.setdefault("csrf", secrets.token_urlsafe(32))
    return cast("SessionData", session_data)


async def _write_session_cookie(
    reg: Any, session_data: SessionData, raw_cookie: str | None, ctx: Any, start_msg: Message
) -> None:
    status_code = int(start_msg["status"])
    if status_code >= 400 and ctx is not None and ctx.memo.get("signed_in"):
        session_data.clear()
    if ctx is not None and ctx.has_db and ctx.db.info.get("written"):
        session_data["_last_write"] = time.time()
    should_save = (
        session_data.modified
        or session_data.rotated
        or (not raw_cookie and status_code < 400 and bool(session_data.get("csrf")))
    )
    if not should_save:
        return
    if not session_data.modified and not session_data.rotated:
        session_data.modified = True
    try:
        cookie_val, max_age = await reg.session_backend.save(session_data)
    except OperationalError:
        if session_data.get("uid") is not None:
            raise
        return
    if cookie_val is None and not session_data.deleted:
        return
    val_str, age_part = (
        ("", "; Max-Age=0")
        if cookie_val is None
        else (cookie_val, f"; Max-Age={max_age}" if max_age is not None else "")
    )
    secure = "; Secure" if not reg.settings.DEBUG else ""
    cookie_name = reg.settings.SESSION_COOKIE_NAME
    MutableHeaders(scope=start_msg).append(
        "set-cookie",
        f"{cookie_name}={val_str}; Path=/{age_part}; HttpOnly; SameSite=Lax{secure}",
    )


class HTTPSessionMiddleware(_HttpMiddleware):
    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        reg = self.reg or scope["app"].state.registry
        request = Request(scope)
        raw_cookie = request.cookies.get(reg.settings.SESSION_COOKIE_NAME) or request.cookies.get(
            "session"
        )
        session_data = await _load_session(reg, raw_cookie)
        scope["session"] = session_data
        ctx = scope.get("state", {}).get("obox_ctx")
        if ctx is not None:
            ctx.session = session_data
        last_write = session_data.get("_last_write")
        sticky = (
            isinstance(last_write, (int, float))
            and (time.time() - float(last_write)) < reg.settings.REPLICA_STICKY_SECONDS
        )
        response_start: Message | None = None

        async def send_wrapper(message: Message) -> None:
            nonlocal response_start
            if message["type"] == "http.response.start":
                response_start = message
                return
            if response_start is not None:
                await _write_session_cookie(reg, session_data, raw_cookie, ctx, response_start)
                first, response_start = response_start, None
                await send(first)
            await send(message)

        with sticky_write_reads(sticky):
            await self.app(scope, receive, send_wrapper)
        if response_start is not None:
            await _write_session_cookie(reg, session_data, raw_cookie, ctx, response_start)
            await send(response_start)


class CSRFMiddleware(_HttpMiddleware):
    @staticmethod
    async def verify(ctx: Any, *, required: bool = True) -> None:
        req = ctx.request
        auth_header = req.headers.get("authorization", "")
        is_bearer = getattr(req.state, "is_bearer", False) or auth_header.lower().startswith(
            "bearer "
        )
        req.state.is_bearer = is_bearer
        content_type = req.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        is_form = not content_type or content_type in FORM_TYPES
        if is_form:
            ctx.form = await req.form()
        if not required or (is_bearer and ctx.api_token is not None):
            return
        token: object = req.headers.get("X-CSRF-Token") or (
            ctx.form.get("csrf", "") if is_form else ""
        )
        expected = ctx.csrf_token()
        if (
            not expected
            or not isinstance(token, str)
            or not secrets.compare_digest(token.encode(), expected.encode())
        ):
            raise HTTPException(403, gettext_noop("Invalid request token"))

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        auth_header = Headers(scope=scope).get("authorization", "")
        scope.setdefault("state", {})["is_bearer"] = auth_header.lower().startswith("bearer ")
        await self.app(scope, receive, send)


class AuthMiddleware(_HttpMiddleware):
    @staticmethod
    async def authenticate(ctx: Any) -> None:
        if ctx.memo.get("_authed") or not ctx.has_request:
            return
        if hook := getattr(ctx.reg, "authenticate_request", None):
            await hook(ctx)
        ctx.memo["_authed"] = True

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        ctx = scope.get("state", {}).get("obox_ctx")
        if ctx is None:
            await self.app(scope, receive, send)
            return
        try:
            await self.authenticate(ctx)
        except HTTPException as exc:
            await JSONResponse(
                {"detail": str(exc.detail)},
                status_code=exc.status_code,
                headers=dict(exc.headers) if exc.headers else None,
            )(scope, receive, send)
            return
        await self.app(scope, receive, send)


class LocaleMiddleware(_HttpMiddleware):
    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        reg = self.reg or scope["app"].state.registry
        request = Request(scope)
        ctx = scope.get("state", {}).get("obox_ctx")
        session_data = scope.get("session", {})
        user = ctx.user if ctx is not None else None
        has_user = bool(getattr(user, "id", None))
        localizer = reg.localization.resolve(
            url_lang=request.query_params.get("lang"),
            user_lang=getattr(user, "language", None) if has_user else None,
            session_lang=session_data.get("language") if hasattr(session_data, "get") else None,
            cookie_lang=request.cookies.get("obox_lang"),
            accept_language=request.headers.get("accept-language", ""),
            timezone_name=(
                (getattr(user, "timezone", None) if has_user else None)
                or (session_data.get("timezone") if hasattr(session_data, "get") else None)
                or reg.settings.TIMEZONE
            ),
        )
        scope.setdefault("state", {})["obox_locale"] = localizer
        if ctx is not None:
            ctx.locale = localizer
        await self.app(scope, receive, send)


def attach_query_tracker(reg: Any) -> None:
    def track(*_args: Any) -> None:
        if (ctx := current.get(None)) is not None:
            ctx.queries += 1

    if reg.settings.DEBUG:
        for engine in reg.database.engines.values():
            event.listen(engine.sync_engine, "before_cursor_execute", track)
