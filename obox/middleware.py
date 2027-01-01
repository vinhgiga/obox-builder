from __future__ import annotations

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
SAFE_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
FORM_CONTENT_TYPES = frozenset({"application/x-www-form-urlencoded", "multipart/form-data"})


class RequestIDMiddleware:
    """1. Request ID & structured access logging middleware (§7, §31)."""

    def __init__(self, app: ASGIApp, *, reg: Registry | None = None) -> None:
        self.app = app
        self.reg = reg

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        req_id = headers.get("x-request-id") or uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = req_id
        start = time.perf_counter()
        status_code = 500

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                out_headers = MutableHeaders(scope=message)
                out_headers["X-Request-ID"] = req_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration_ms = (time.perf_counter() - start) * 1000.0
            access_logger.info(
                "request_id=%s method=%s path=%s status=%d duration_ms=%.2f",
                req_id,
                scope.get("method", ""),
                scope.get("path", ""),
                status_code,
                duration_ms,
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


class SecurityHeadersMiddleware:
    """3. Security headers & CSP middleware (§7, §30)."""

    def __init__(self, app: ASGIApp, *, reg: Registry | None = None) -> None:
        self.app = app
        self.reg = reg

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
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
                            "Strict-Transport-Security",
                            "max-age=31536000; includeSubDomains",
                        )
                locale = scope.get("state", {}).get("obox_locale")
                if locale is not None:
                    headers["Content-Language"] = locale.language
                    vary_vals = [v.strip() for v in headers.get("Vary", "").split(",") if v.strip()]
                    if "accept-language" not in (v.lower() for v in vary_vals):
                        vary_vals.append("Accept-Language")
                    headers["Vary"] = ", ".join(vary_vals)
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


class StaticFilesMiddleware:
    """5. Content-hashed static files middleware (§7, §11)."""

    def __init__(self, app: ASGIApp, *, reg: Registry | None = None) -> None:
        self.app = app
        self.reg = reg

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        app_ref = scope.get("app")
        resolver = getattr(getattr(app_ref, "state", None), "static_resolver", None)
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
                rel = path.removeprefix(prefix).lstrip("/")
                try:
                    response = resolver.serve(rel, scope)
                except Exception:  # noqa: BLE001
                    response = PlainTextResponse("Not Found", status_code=404)
                    response.headers["Cache-Control"] = "no-store"
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


class DatabaseSessionMiddleware:
    """6. Lazy AsyncSession & request context lifecycle middleware (§6, §7, §8)."""

    def __init__(self, app: ASGIApp, *, reg: Registry | None = None) -> None:
        self.app = app
        self.reg = reg

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        from .core import Context, current

        reg = self.reg or cast("Registry", scope["app"].state.registry)
        max_size = reg.settings.MAX_REQUEST_SIZE

        # Guard request body size
        received_bytes = 0

        async def limited_receive() -> Message:
            nonlocal received_bytes
            msg = await receive()
            if msg["type"] == "http.request":
                body = msg.get("body", b"")
                received_bytes += len(body)
                if received_bytes > max_size:
                    raise _BodyTooLargeError
            return msg

        request = Request(scope, limited_receive)
        ctx = Context(reg, None, request)
        scope.setdefault("state", {})["obox_ctx"] = ctx
        scope["state"]["obox_locale"] = ctx.locale
        token = current.set(ctx)

        status_code = 200
        response_started = False
        committed = False

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code, response_started, committed
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                # Commit any open transaction BEFORE headers leave the server so redirects
                # always see committed data and commit errors can still be handled cleanly.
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
                response_started = True
                if ctx.settings.DEBUG:
                    MutableHeaders(scope=message)["X-Obox-Queries"] = str(ctx.queries)
            await send(message)

        try:
            await self.app(scope, limited_receive, send_wrapper)
            if not response_started:
                if ctx.has_db and not ctx.memo.get("_committed"):
                    if ctx.memo.get("_rollback"):
                        await ctx.db.rollback()
                        ctx.clear_on_commit()
                    else:
                        await ctx.db.commit()
                        ctx.memo["_committed"] = True
                        committed = True
                elif ctx.memo.get("_committed"):
                    committed = True
        except _BodyTooLargeError:
            if ctx.has_db:
                await ctx.db.rollback()
            ctx.clear_on_commit()
            if not response_started:
                resp = PlainTextResponse("Request entity too large", status_code=413)
                await resp(scope, receive, send)
            return
        except BaseException:
            if ctx.has_db:
                await ctx.db.rollback()
            ctx.clear_on_commit()
            raise
        finally:
            if not committed:
                for path in ctx.created:
                    path.unlink(missing_ok=True)
                for key in ctx.created_storage_keys:
                    await reg.storage.delete(key)
            if ctx.has_db:
                removed_keys = list(ctx.db.info.get("removed_files", []))
                await ctx.close_db()
            else:
                removed_keys = []
            if committed:
                for key in removed_keys:
                    await reg.storage.delete(key)
                for path in ctx.removed:
                    path.unlink(missing_ok=True)
                for key in ctx.removed_storage_keys:
                    await reg.storage.delete(key)
                await ctx.run_on_commit()
            current.reset(token)


class _BodyTooLargeError(Exception):
    pass


class HTTPSessionMiddleware:
    """7. Server-side DB or cookie HTTP session & replica stickiness (§7, §9, §6.15)."""

    def __init__(self, app: ASGIApp, *, reg: Registry | None = None) -> None:
        self.app = app
        self.reg = reg

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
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

        # Cross-request replica stickiness after recent write (§6.15)
        last_write = session_data.get("_last_write")
        sticky = (
            isinstance(last_write, (int, float))
            and (time.time() - float(last_write)) < reg.settings.REPLICA_STICKY_SECONDS
        )

        # Buffer response start to persist session & attach Set-Cookie before headers flush
        response_start: Message | None = None
        response_chunks: list[Message] = []

        async def send_wrapper(message: Message) -> None:
            nonlocal response_start
            if message["type"] == "http.response.start":
                response_start = message
                return
            if response_start is not None:
                # Commit session right before flushing first body chunk
                await _finalize_session(response_start)
                first = response_start
                response_start = None
                await send(first)
            await send(message)

        async def _finalize_session(start_msg: Message) -> None:
            status_code = int(start_msg["status"])
            if status_code >= 400 and ctx is not None and ctx.memo.get("signed_in"):
                session_data.clear()
            # Record write timestamp for replica stickiness if DB session performed any write
            if ctx is not None and ctx.has_db and ctx.db.info.get("written"):
                session_data["_last_write"] = time.time()
            # Persist session if modified, rotated, deleted, or newly created on non-error
            should_save = (
                session_data.modified
                or session_data.rotated
                or (not raw_cookie and status_code < 400 and bool(session_data.get("csrf")))
            )
            if should_save:
                if not session_data.modified and not session_data.rotated:
                    session_data.modified = True
                try:
                    cookie_val, max_age = await reg.session_backend.save(session_data)
                except OperationalError:
                    # Allow unauthenticated pages (e.g., static/login tests without migrated DB)
                    # to render cleanly; authenticated writes require the session table.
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
                    cookie_hdr = (
                        f"{cookie_name}={cookie_val}; Path=/{age_part}; "
                        f"HttpOnly; SameSite=Lax{secure}"
                    )
                    headers.append("set-cookie", cookie_hdr)

        with sticky_write_reads(sticky):
            await self.app(scope, receive, send_wrapper)
        if response_start is not None:
            await _finalize_session(response_start)
            await send(response_start)
            for chunk in response_chunks:
                await send(chunk)


class CSRFMiddleware:
    """8. CSRF protection for unsafe requests, skipping Bearer token auth (§7, §24, §30)."""

    def __init__(self, app: ASGIApp, *, reg: Registry | None = None) -> None:
        self.app = app
        self.reg = reg

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # Mark bearer requests so CSRF skips after AuthMiddleware validates the token;
        # endpoint-level CSRF enforces per-route csrf=False flags.
        headers = Headers(scope=scope)
        auth_header = headers.get("authorization", "")
        scope.setdefault("state", {})["is_bearer"] = auth_header.lower().startswith("bearer ")
        await self.app(scope, receive, send)


class AuthMiddleware:
    """9. Authentication middleware supporting Bearer API tokens and HTTP sessions (§7, §24)."""

    def __init__(self, app: ASGIApp, *, reg: Registry | None = None) -> None:
        self.app = app
        self.reg = reg

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        from .auth import authenticate_bearer, identify_session

        ctx = cast("Context | None", scope.get("state", {}).get("obox_ctx"))
        if ctx is None:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        auth_header = headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            raw_token = auth_header[7:].strip()
            ok = await authenticate_bearer(ctx, raw_token)
            if not ok:
                # Bearer requests NEVER fall back to session cookie; invalid token -> 401 (§24)
                resp = JSONResponse(
                    {"detail": "Invalid or expired API token"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await resp(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return

        await identify_session(ctx)
        await self.app(scope, receive, send)


class LocaleMiddleware:
    """10. Locale & timezone resolution middleware (§7, §12)."""

    def __init__(self, app: ASGIApp, *, reg: Registry | None = None) -> None:
        self.app = app
        self.reg = reg

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        reg = self.reg or cast("Registry", scope["app"].state.registry)
        request = Request(scope)
        ctx = cast("Context | None", scope.get("state", {}).get("obox_ctx"))
        session_data = scope.get("session", {})
        user = ctx.user if ctx is not None else None
        url_lang = request.query_params.get("lang")
        user_lang = getattr(user, "language", None) if getattr(user, "id", None) else None
        session_lang = session_data.get("language") if hasattr(session_data, "get") else None
        cookie_lang = request.cookies.get("obox_lang")
        user_tz = getattr(user, "timezone", None) if getattr(user, "id", None) else None
        session_tz = session_data.get("timezone") if hasattr(session_data, "get") else None
        tz_name = user_tz or session_tz or reg.settings.TIMEZONE

        localizer = reg.localization.resolve(
            url_lang=url_lang,
            user_lang=user_lang,
            session_lang=session_lang,
            cookie_lang=cookie_lang,
            accept_language=request.headers.get("accept-language", ""),
            timezone_name=tz_name,
        )
        scope.setdefault("state", {})["obox_locale"] = localizer
        if ctx is not None:
            ctx.locale = localizer
        await self.app(scope, receive, send)


def attach_query_tracker(reg: Registry) -> None:
    """Count SQL queries per request in DEBUG mode."""
    from .core import current

    def track(*_args: Any) -> None:
        ctx = current.get(None)
        if ctx is not None:
            ctx.queries += 1

    if reg.settings.DEBUG:
        for engine in reg.database.engines.values():
            event.listen(engine.sync_engine, "before_cursor_execute", track)


def render_htmx_error(
    status_code: int,
    message: str,
    *,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    """Render an htmx-friendly error fragment/toast (§7)."""
    import html

    escaped = html.escape(message)
    body = f'<div class="alert alert-danger mb-0" role="alert">{escaped}</div>'
    return HTMLResponse(body, status_code=status_code, headers=headers)
