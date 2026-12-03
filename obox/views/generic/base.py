"""Per-request class-based views over native Starlette requests."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, NamedTuple, cast

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.params import Depends as Dependency
from fastapi.responses import HTMLResponse, Response
from markupsafe import escape
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.types import Message, Receive, Scope, Send

from obox.core.async_utils import invoke
from obox.core.exceptions import DomainError, ImproperlyConfigured
from obox.core.principal import Identity, has_permission
from obox.web.i18n import localize, translate
from obox.web.identity import identify
from obox.web.rendering import template_response
from obox.web.routes import MethodRoute, api_problem, authentication_response, error_status

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from obox.components.service import ComponentService


async def _html_error(request: Request, exc: Exception) -> Response:
    from jinja2 import TemplateNotFound

    if request.headers.get("x-obox-request") == "true":
        return await api_problem(request, exc)
    status = error_status(exc)
    if status in {403, 404}:
        try:
            return await template_response(
                request.app.state.obox.templates,
                request=request,
                name=f"{status}.html",
                status_code=status,
                context={
                    **getattr(request.state, "obox_template_context", {}),
                    "principal": request.scope.get("user"),
                },
            )
        except TemplateNotFound:
            pass
    detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
    if isinstance(exc, RequestValidationError):
        detail = "Invalid input."
    return authentication_response(
        request,
        exc,
        HTMLResponse(
            escape(str(detail)), status_code=status, headers=getattr(exc, "headers", None)
        ),
        ui=True,
    )


class HTMLRoute(MethodRoute):
    """Translate failures including function-scoped dependency teardown."""

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        started = False

        async def respond(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "private, no-store"
                headers.add_vary_header("Cookie, Authorization, Accept-Language")
            elif scope["method"] == "HEAD" and message["type"] == "http.response.body":
                message = {**message, "body": b""}
            await send(message)

        try:
            await super().handle(scope, receive, respond)
        except (DomainError, HTTPException, RequestValidationError) as exc:
            if started:
                raise
            response = await _html_error(Request(scope, receive), exc)
            await response(scope, receive, respond)


class _ViewLink(NamedTuple):
    route: str
    title: str
    permission: str


class View:
    name: str | None = None
    title: str | None = None
    template_name: str | None = None
    session: AsyncSession
    principal: Identity
    dependencies: ClassVar[Sequence[Dependency]] = ()
    extra_context: dict[str, Any] | None = None
    csrf_protect = True
    request: Request
    kwargs: dict[str, Any]
    http_method_names: Sequence[str] = ("get", "post", "put", "patch", "delete", "head", "options")
    _saved_view_links: tuple[_ViewLink, ...] = ()
    _active_view_route: str | None = None

    def __init__(self, **kwargs: Any) -> None:
        for key, value in kwargs.items():
            setattr(self, key, value)

    def check(self) -> None:
        """Validate effective configuration before accepting requests."""

    @classmethod
    def as_route(
        cls,
        router: APIRouter,
        path: str,
        *,
        name: str,
        initkwargs: dict[str, Any] | None = None,
        dependencies: Sequence[Dependency] = (),
    ) -> None:
        endpoint = cls.as_view(**(initkwargs or {}))
        methods = [method.upper() for method in cls.http_method_names if hasattr(cls, method)]
        if "GET" in methods and "HEAD" not in methods:
            methods.append("HEAD")
        router.add_api_route(
            path,
            endpoint,
            name=name,
            methods=methods,
            dependencies=[*cls.dependencies, *dependencies],
            response_model=None,
            include_in_schema=False,
            route_class_override=HTMLRoute,
        )

    def reverse(self, name: str, **params: Any) -> str:
        path = str(self.request.app.url_path_for(name, **params))
        return str(self.request.scope.get("root_path", "")).rstrip("/") + path

    @classmethod
    def as_view(cls, **initkwargs: Any) -> Callable[..., Awaitable[Response]]:
        for key in initkwargs:
            if key in cls.http_method_names or not any(
                key in vars(base) or key in getattr(base, "__annotations__", {})
                for base in cls.__mro__
            ):
                raise TypeError(f"{cls.__name__}.as_view() received an invalid keyword {key!r}.")

        cls(**initkwargs).check()

        async def view(
            request: Request, principal: Annotated[Identity, Depends(identify)]
        ) -> Response:
            from obox.middleware.csrf import check_csrf
            from obox.web.ui import template_context

            self = cls(**initkwargs)
            self.request, self.kwargs = request, request.path_params
            runtime = request.app.state.obox
            try:
                async with runtime.uow(
                    principal=principal, request=request, source="ui"
                ) as context:
                    self.session, self.principal = context.session, principal
                    request.state.obox_context = context
                    request.state.obox_template_context = await template_context(
                        runtime, request, context
                    )
                    if self.csrf_protect and not getattr(request.state, "_obox_html_csrf", False):
                        await check_csrf(request)
                    method = request.method.lower()
                    if method == "head" and not hasattr(self, "head"):
                        method = "get"
                    if method not in self.http_method_names or not hasattr(self, method):
                        raise HTTPException(405)
                    return cast(
                        Response, await invoke(getattr(self, method), request, **self.kwargs)
                    )
            except (DomainError, HTTPException, RequestValidationError) as exc:
                return await _html_error(request, exc)
            finally:
                await request.close()

        return view

    def get_context_data(self, **kwargs: Any) -> Any:
        if self._saved_view_links:
            kwargs["saved_views"] = [
                {
                    "title": translate(self.request, link.title),
                    "url": localize(self.request, self.reverse(link.route), rooted=True),
                    "active": link.route == self._active_view_route,
                }
                for link in self._saved_view_links
                if has_permission(self.principal, link.permission)
            ]
        return {
            "view": self,
            "principal": getattr(self, "principal", None),
            **kwargs,
            **(self.extra_context or {}),
        }

    def get_template_names(self) -> list[str]:
        if not self.template_name:
            raise ImproperlyConfigured("Define template_name or override get_template_names().")
        return [self.template_name]

    def render_to_response(self, context: dict[str, Any], **response_kwargs: Any) -> Response:
        runtime = self.request.app.state.obox
        templates = runtime.templates
        names = self.get_template_names()
        template = templates.env.select_template(names)
        return cast(
            Response,
            templates.TemplateResponse(
                request=self.request,
                name=template.name or names[0],
                context={**self.request.state.obox_template_context, **context},
                **response_kwargs,
            ),
        )

    async def _render_to_response(
        self, context: dict[str, Any], **response_kwargs: Any
    ) -> Response:
        renderer = self.render_to_response
        if type(self).render_to_response is View.render_to_response:
            return cast(Response, await run_in_threadpool(renderer, context, **response_kwargs))
        return cast(Response, await invoke(renderer, context, **response_kwargs))


class TemplateView(View):
    component_names: Sequence[str] = ()
    components: Sequence[ComponentService] = ()

    def check(self) -> None:
        super().check()
        if type(self).get_template_names is View.get_template_names:
            self.get_template_names()

    async def get(self, request: Request, **kwargs: Any) -> Response:
        from obox.components.ui import render_components

        if self.title:
            kwargs["title"] = translate(request, self.title)
        if self.components:
            kwargs.update(
                await render_components(
                    request.app.state.obox, self.components, request, request.state.obox_context
                )
            )
        return await self._render_to_response(await invoke(self.get_context_data, **kwargs))
