"""HTML views registered as native FastAPI endpoints."""

from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.params import Depends as Dependency
from fastapi.responses import Response

from obox.core.exceptions import ImproperlyConfigured
from obox.middleware.csrf import check_csrf
from obox.runtime.context import Context
from obox.web.dependencies import request_context
from obox.web.rendering import template_response
from obox.web.routes import HTMLRoute
from obox.web.ui import template_context

_request_context = request_context("ui")


async def ui_context(
    request: Request, ctx: Annotated[Context, Depends(_request_context, scope="function")]
) -> AsyncIterator[Context]:
    try:
        request.state.obox_context = ctx
        if not getattr(request.state, "_obox_html_csrf", False):
            await check_csrf(request)
        yield ctx
    finally:
        await request.close()


class TemplateView:
    template_name: str
    ctx: Context

    @classmethod
    def as_router(
        cls, path: str, *, name: str | None = None, dependencies: Sequence[Dependency] = ()
    ) -> APIRouter:
        router = APIRouter()
        add_view(router, path, cls, name=name or cls.__name__, dependencies=dependencies)
        return router

    async def get(self, request: Request) -> Response:
        return await self.render(request)

    async def render(self, request: Request, *, status_code: int = 200, **context: Any) -> Response:
        runtime = request.app.state.obox
        shared = await template_context(runtime, request, self.ctx)
        request.state.obox_template_context = shared
        return await template_response(
            runtime.templates,
            request=request,
            name=self.template_name,
            context={**shared, **context},
            status_code=status_code,
        )


def add_view(
    router: APIRouter,
    path: str,
    factory: Callable[[], TemplateView],
    *,
    name: str,
    dependencies: Sequence[Dependency] = (),
) -> None:
    view = factory()
    if not getattr(view, "template_name", None):
        raise ImproperlyConfigured(f"Define template_name on {type(view).__name__}.")

    def endpoint(
        handler: Callable[[TemplateView, Request], Awaitable[Response]],
    ) -> Callable[..., Any]:
        async def handle(
            request: Request, ctx: Annotated[Context, Depends(ui_context, scope="function")]
        ) -> Response:
            instance = factory()
            instance.ctx = ctx
            return await handler(instance, request)

        return handle

    handlers = [(type(view).get, ["GET", "HEAD"])]
    if post := getattr(type(view), "post", None):
        handlers.append((post, ["POST"]))
    for handler, methods in handlers:
        router.add_api_route(
            path,
            endpoint(handler),
            name=name,
            methods=methods,
            dependencies=list(dependencies),
            include_in_schema=False,
            route_class_override=HTMLRoute,
        )
