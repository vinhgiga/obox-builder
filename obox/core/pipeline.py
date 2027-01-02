"""Single execution pipeline and Routable extension contract (§3.2, §3.3)."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, cast, runtime_checkable

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

from obox.core.plugins import LOGIN, PUBLIC
from obox.infra.runtime import DomainError, LoginRequired, UnitOfWork

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Endpoint:
    path: str
    name: str
    methods: tuple[str, ...]
    handler: Callable[[Any], Awaitable[object]]
    perm: object = LOGIN
    csrf: bool = True
    api: bool = False


@runtime_checkable
class Routable(Protocol):
    def endpoints(self, reg: Any) -> Iterable[Endpoint]: ...


@dataclass(frozen=True)
class StaticRoutable:
    items: tuple[Endpoint, ...]

    def endpoints(self, reg: Any) -> Iterable[Endpoint]:
        return self.items


def endpoint(
    method: str | Sequence[str],
    subpath: str,
    *,
    name: str | None = None,
    perm: object = LOGIN,
    csrf: bool = True,
    api: bool = False,
) -> Callable[[Any], Any]:
    """Escape Hatch Level 4: attach an extra endpoint directly to a View class (§5)."""
    methods = (method.upper(),) if isinstance(method, str) else tuple(m.upper() for m in method)

    def decorator[F: Callable[..., Any]](fn: F) -> F:
        vars(fn)["_obox_endpoint"] = (methods, subpath, name or fn.__name__, perm, csrf, api)
        return fn

    return decorator


def is_safe_redirect(url: str) -> bool:
    return bool(url) and url.startswith("/") and not url.startswith("//") and "\\" not in url


def throttle(ctx: Any, key: Any, limit: int, *, user: bool = False) -> None:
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


def wants_json(request: Request) -> bool:
    if getattr(request.state, "obox_api", False) or getattr(request.state, "is_bearer", False):
        return True
    accept = request.headers.get("accept", "").lower()
    return "application/json" in accept and "text/html" not in accept


def to_response(result: Any) -> Response:
    if isinstance(result, Response):
        return result
    if result is None:
        return Response(status_code=204)
    if isinstance(result, str):
        return HTMLResponse(result)
    if isinstance(result, (dict, list)):
        return JSONResponse(result)
    raise TypeError(f"Unsupported route return value: {type(result).__name__}")


_EXPECTED = (HTTPException, IntegrityError, StaleDataError, DomainError)


async def execute(ctx: Any, ep: Endpoint) -> Response:
    """Single HTTP execution pipeline: UoW -> auth -> perm -> CSRF -> handler -> commit."""
    if ep.api and ctx.has_request:
        ctx.request.state.obox_api = True
    async with ctx.unit_of_work() as uow:
        try:
            if ctx.has_request and ctx.request.method not in SAFE_METHODS:
                ctx.db.info["written"] = True
            await ctx.authenticate()
            ctx.require(ep.perm)
            await ctx.verify_csrf(ep)
            return await uow.finish(to_response(await ep.handler(ctx)))
        except LoginRequired:
            return ctx.redirect(ctx.url("login", next=ctx.request.url.path))
        except _EXPECTED:
            await uow.rollback()
            raise
        except Exception:
            await uow.rollback()
            logger.exception("Request failed for %s", ep.name)
            raise


async def execute_request(request: Request, ep: Endpoint) -> Response:
    reg = request.app.state.registry
    existing = cast("Any", getattr(request.state, "obox_ctx", None))
    if existing is not None:
        existing.bind_request(request)
        return await execute(existing, ep)
    with reg.bind_request_context(request) as ctx:
        return await execute(ctx, ep)


__all__ = [
    "LOGIN",
    "PUBLIC",
    "SAFE_METHODS",
    "DomainError",
    "Endpoint",
    "LoginRequired",
    "Routable",
    "StaticRoutable",
    "UnitOfWork",
    "endpoint",
    "execute",
    "execute_request",
    "is_safe_redirect",
    "throttle",
    "to_response",
    "wants_json",
]
