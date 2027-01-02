from __future__ import annotations

import html
import logging
import secrets
import time
import uuid
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import event
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware as StarletteTrustedHost
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .db import sticky_write_reads

if TYPE_CHECKING:
    from .core import Context, Registry

__all__ = [
    "AuthMiddleware",
    "CSRFMiddleware",
    "CompressionMiddleware",
    "DatabaseSessionMiddleware",
    "HTTPSessionMiddleware",
    "LocaleMiddleware",
    "RequestIDMiddleware",
    "SecurityHeadersMiddleware",
    "StaticFilesMiddleware",
    "TrustedHostMiddleware",
]

access_logger = logging.getLogger("obox.access")


class _HttpMiddleware:
    def __init__(self, app: ASGIApp, *, reg: Registry | None = None) -> None:
        self.app = app
        self.reg = reg

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        await self.handle(scope, receive, send)

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.app(scope, receive, send)


class RequestIDMiddleware(_HttpMiddleware):
    """1. Request ID & structured access logging middleware (§7, §31)."""

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        req_id = Headers(scope=scope).get("x-request-id") or uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = req_id
        start = time.perf_counter()
        status_code = 500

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
    """2. Trusted host validation middleware (§7, §30)."""

    def __init__(self, app: ASGIApp, *, reg: Registry | None = None) -> None:
        allowed = list(reg.settings.ALLOWED_HOSTS) if reg is not None else ["*"]
        if reg is not None and reg.settings.DEBUG and "*" not in allowed:
            for dev_host in ("localhost", "127.0.0.1", "test", "testserver"):
                if dev_host not in allowed:
                    allowed.append(dev_host)
        self.inner = StarletteTrustedHost(app, allowed_hosts=allowed)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.inner(scope, receive, send)


class SecurityHeadersMiddleware(_HttpMiddleware):
    """3. Security headers & CSP middleware (§7, §30)."""

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        reg = self.reg

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "same-origin")
                headers.setdefault("X-Frame-Options", "DENY")
                if reg is not None:
                    if reg.settings.CSP_POLICY:
                        headers.setdefault("Content-Security-Policy", reg.settings.CSP_POLICY)
                    if not reg.settings.DEBUG:
                        headers.setdefault(
                            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
                        )
                if (locale := scope.get("state", {}).get("obox_locale")) is not None:
                    headers["Content-Language"] = locale.language
                    vary = [v.strip() for v in headers.get("Vary", "").split(",") if v.strip()]
                    if "accept-language" not in (v.lower() for v in vary):
                        vary.append("Accept-Language")
                    headers["Vary"] = ", ".join(vary)
                if headers.get("content-type", "").startswith("text/html"):
                    headers.setdefault("Cache-Control", "private, no-cache")
            await send(message)

        await self.app(scope, receive, send_wrapper)


class CompressionMiddleware:
    """4. GZip compression middleware (§7)."""

    def __init__(self, app: ASGIApp, *, reg: Registry | None = None) -> None:
        self.inner = GZipMiddleware(app, minimum_size=500)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.inner(scope, receive, send)


class StaticFilesMiddleware(_HttpMiddleware):
    """5. Content-hashed static files middleware (§7, §11)."""

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        resolver = getattr(getattr(scope.get("app"), "state", None), "static_resolver", None)
        if resolver is None:
            await self.app(scope, receive, send)
            return
        prefix = resolver.static_url_prefix
        root_path: str = scope.get("root_path", "")
        raw_path: str = scope.get("path", "")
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


class DatabaseSessionMiddleware(_HttpMiddleware):
    """6. Lazy AsyncSession & request context lifecycle middleware (§6, §7, §8)."""

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        from .core import Context, current

        reg = self.reg or cast("Registry", scope["app"].state.registry)
        max_size = reg.settings.MAX_REQUEST_SIZE
        received_bytes = 0

        async def limited_receive() -> Message:
            nonlocal received_bytes
            msg = await receive()
            if msg["type"] == "http.request":
                received_bytes += len(msg.get("body", b""))
                if received_bytes > max_size:
                    raise _BodyTooLargeError
            return msg

        ctx = Context(reg, None, Request(scope, limited_receive))
        scope.setdefault("state", {})["obox_ctx"] = ctx
        scope["state"]["obox_locale"] = ctx.locale
        token = current.set(ctx)
        response_started = False
        committed = False

        async def finalize_tx(status_code: int = 200) -> None:
            nonlocal committed
            if ctx.has_db and not ctx.memo.get("_committed"):
                if status_code >= 400 or ctx.memo.get("_rollback"):
                    await ctx.db.rollback()
                    ctx.clear_on_commit()
                else:
                    await ctx.db.commit()
                    ctx.memo["_committed"] = True
                    committed = True
            elif ctx.memo.get("_committed") or (
                status_code < 400 and not ctx.memo.get("_rollback")
            ):
                committed = True

        async def send_wrapper(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                await finalize_tx(int(message["status"]))
                response_started = True
                if ctx.settings.DEBUG:
                    MutableHeaders(scope=message)["X-Obox-Queries"] = str(ctx.queries)
            await send(message)

        try:
            await self.app(scope, limited_receive, send_wrapper)
            if not response_started:
                await finalize_tx()
        except _BodyTooLargeError:
            if ctx.has_db:
                await ctx.db.rollback()
            ctx.clear_on_commit()
            if not response_started:
                await PlainTextResponse("Request entity too large", status_code=413)(
                    scope, receive, send
                )
            return
        except BaseException:
            if ctx.has_db:
                await ctx.db.rollback()
            ctx.clear_on_commit()
            raise
        finally:
            if not committed:
                for p in ctx.created:
                    p.unlink(missing_ok=True)
                for key in ctx.created_storage_keys:
                    await reg.storage.delete(key)
            removed_keys = list(ctx.db.info.get("removed_files", [])) if ctx.has_db else []
            if ctx.has_db:
                await ctx.close_db()
            if committed:
                for key in (*removed_keys, *ctx.removed_storage_keys):
                    await reg.storage.delete(key)
                for p in ctx.removed:
                    p.unlink(missing_ok=True)
                await ctx.run_on_commit()
            current.reset(token)


class HTTPSessionMiddleware(_HttpMiddleware):
    """7. Server-side DB or cookie HTTP session & replica stickiness (§7, §9, §6.15)."""

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        from sqlalchemy.exc import OperationalError

        reg = self.reg or cast("Registry", scope["app"].state.registry)
        request = Request(scope)
        cookie_name = reg.settings.SESSION_COOKIE_NAME
        raw_cookie = request.cookies.get(cookie_name) or request.cookies.get("session")
        try:
            session_data = await reg.session_backend.load(raw_cookie)
        except OperationalError:
            from .sessions import SessionData

            session_data = SessionData()
        session_data.setdefault("csrf", secrets.token_urlsafe(32))
        scope["session"] = session_data
        ctx = cast("Context | None", scope.get("state", {}).get("obox_ctx"))
        if ctx is not None:
            ctx.session = session_data

        last_write = session_data.get("_last_write")
        sticky = (
            isinstance(last_write, (int, float))
            and (time.time() - float(last_write)) < reg.settings.REPLICA_STICKY_SECONDS
        )
        response_start: Message | None = None

        async def _finalize_session(start_msg: Message) -> None:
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
            headers = MutableHeaders(scope=start_msg)
            secure = "; Secure" if not reg.settings.DEBUG else ""
            if cookie_val is None and session_data.deleted:
                headers.append(
                    "set-cookie",
                    f"{cookie_name}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax{secure}",
                )
            elif cookie_val is not None:
                age_part = f"; Max-Age={max_age}" if max_age is not None else ""
                headers.append(
                    "set-cookie",
                    f"{cookie_name}={cookie_val}; Path=/{age_part}; HttpOnly; SameSite=Lax{secure}",
                )

        async def send_wrapper(message: Message) -> None:
            nonlocal response_start
            if message["type"] == "http.response.start":
                response_start = message
                return
            if response_start is not None:
                await _finalize_session(response_start)
                first = response_start
                response_start = None
                await send(first)
            await send(message)

        with sticky_write_reads(sticky):
            await self.app(scope, receive, send_wrapper)
        if response_start is not None:
            await _finalize_session(response_start)
            await send(response_start)


class CSRFMiddleware(_HttpMiddleware):
    """8. CSRF protection for unsafe requests, skipping Bearer token auth (§7, §24, §30)."""

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        auth_header = Headers(scope=scope).get("authorization", "")
        scope.setdefault("state", {})["is_bearer"] = auth_header.lower().startswith("bearer ")
        await self.app(scope, receive, send)


class AuthMiddleware(_HttpMiddleware):
    """9. Authentication middleware supporting Bearer API tokens and HTTP sessions (§7, §24)."""

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        from .auth import authenticate_bearer, identify_session

        ctx = cast("Context | None", scope.get("state", {}).get("obox_ctx"))
        if ctx is None:
            await self.app(scope, receive, send)
            return
        auth_header = Headers(scope=scope).get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            if not await authenticate_bearer(ctx, auth_header[7:].strip()):
                await JSONResponse(
                    {"detail": "Invalid or expired API token"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return
        await identify_session(ctx)
        await self.app(scope, receive, send)


class LocaleMiddleware(_HttpMiddleware):
    """10. Locale & timezone resolution middleware (§7, §12)."""

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        reg = self.reg or cast("Registry", scope["app"].state.registry)
        request = Request(scope)
        ctx = cast("Context | None", scope.get("state", {}).get("obox_ctx"))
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


def attach_query_tracker(reg: Registry) -> None:
    """Count SQL queries per request in DEBUG mode."""
    from .core import current

    def track(*_args: Any) -> None:
        if (ctx := current.get(None)) is not None:
            ctx.queries += 1

    if reg.settings.DEBUG:
        for engine in reg.database.engines.values():
            event.listen(engine.sync_engine, "before_cursor_execute", track)


def render_htmx_error(
    status_code: int, message: str, *, headers: dict[str, str] | None = None
) -> HTMLResponse:
    """Render an htmx-friendly error fragment/toast (§7)."""
    return HTMLResponse(
        f'<div class="alert alert-danger mb-0" role="alert">{html.escape(message)}</div>',
        status_code=status_code,
        headers=headers,
    )
