"""FastAPI integration reusing Obox Context, RBAC, Bearer/Session auth, and CSRF (§29)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Annotated, Any, ClassVar, cast

from fastapi import APIRouter as FastAPIRouter
from fastapi import Depends
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from obox.auth import LOGIN, authenticate_bearer, identify_session
from obox.core import Context, Registry, codes, current
from obox.i18n import gettext_noop
from obox.views import SAFE_METHODS
from obox.web import redirect, run_request, verify_csrf, wants_json

__all__ = [
    "APIRouter",
    "CurrentContext",
    "OboxRoute",
    "get_context",
    "require",
]

_UNSET: Any = object()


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
                        if wants_json(request):
                            raise HTTPException(401, gettext_noop("Authentication required"))
                        return redirect(ctx, ctx.url("login", next=request.url.path))
                    raise HTTPException(403)
                if unsafe and csrf:
                    await verify_csrf(ctx)
                return await original(request)

            return await run_request(request, run, name=route_name, api=api)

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
            attrs["csrf"] = csrf
        if api is not None:
            attrs["api"] = api
        configured = type(route_class.__name__, (route_class,), attrs) if attrs else route_class
        super().__init__(route_class=configured, **kwargs)
