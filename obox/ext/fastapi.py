"""FastAPI integration reusing Obox Context, RBAC, Bearer/Session auth, and CSRF (§29)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Annotated, Any, ClassVar, cast

from fastapi import APIRouter as FastAPIRouter
from fastapi import Depends
from fastapi.routing import APIRoute
from starlette.requests import Request
from starlette.responses import Response

from obox.core.context import Context
from obox.core.pipeline import LOGIN, SAFE_METHODS, Endpoint, execute_request
from obox.core.plugins import codes
from obox.core.registry import Registry
from obox.infra.runtime import current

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
    ctx = Context(reg, None, request)
    token = current.set(ctx)
    try:
        async with ctx.unit_of_work():
            if request.method not in SAFE_METHODS:
                ctx.db.info["written"] = True
            await ctx.authenticate()
            yield ctx
    finally:
        current.reset(token)


CurrentContext = Annotated[Context, Depends(get_context)]


def require(perm: object = LOGIN) -> Callable[[CurrentContext], None]:
    list(codes(perm))

    def check(ctx: CurrentContext) -> None:
        ctx.require(perm, api=True)

    return check


class OboxRoute(APIRoute):
    """FastAPI APIRoute delegating to Obox's single execution pipeline."""

    perm: ClassVar[object] = LOGIN
    csrf: ClassVar[bool] = True
    api: ClassVar[bool] = True

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()
        ep = Endpoint(
            path=self.path,
            name=self.name,
            methods=tuple(self.methods or ()),
            handler=lambda ctx: original(ctx.request),
            perm=self.perm,
            csrf=self.csrf,
            api=self.api,
        )

        async def handler(request: Request) -> Response:
            return await execute_request(request, ep)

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
