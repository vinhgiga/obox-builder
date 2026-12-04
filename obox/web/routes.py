"""HTTP error envelopes, read-query headers, and unbounded URL-encoded forms."""

import logging
import re
from collections.abc import Iterable, Mapping
from http import HTTPStatus
from types import MappingProxyType
from typing import Any
from uuid import uuid4

from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute, RouteContext, iter_route_contexts
from pydantic import AliasChoices, AliasPath
from pydantic.alias_generators import to_camel
from starlette._utils import get_route_path
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware.exceptions import ExceptionMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Match, NoMatchFound
from starlette.types import Message, Receive, Scope, Send

from obox.core.exceptions import (
    BuilderValidationError,
    DomainError,
    ImproperlyConfigured,
    InvalidQuery,
    NotAuthenticated,
    NotFound,
    PermissionDenied,
    PreconditionFailed,
    PreconditionRequired,
    ResourceConflict,
    RuleViolation,
)
from obox.web.i18n import negotiate, request_target, translate
from obox.web.query import invalid
from obox.web.schemas import FieldError, Problem


def error_status(exc: Exception) -> int:
    if isinstance(exc, HTTPException):
        return exc.status_code
    if isinstance(
        exc, RequestValidationError | BuilderValidationError | InvalidQuery | RuleViolation
    ):
        return 422
    for error, status in (
        (NotAuthenticated, 401),
        (PermissionDenied, 403),
        (NotFound, 404),
        (ResourceConflict, 409),
        (PreconditionFailed, 412),
        (PreconditionRequired, 428),
    ):
        if isinstance(exc, error):
            return status
    if isinstance(exc, DomainError):
        return 503 if exc.code == "aggregate_timeout" else 400

    return 500


def allow_header(scope: Scope) -> str:
    methods: set[str] = set()
    for route in iter_route_contexts(scope["app"].routes):
        if route.path and route.path_regex.fullmatch(get_route_path(scope)):
            methods.update(route.methods or ())
    if "GET" in methods:
        methods.add("HEAD")
    methods.add("OPTIONS")
    return ", ".join(sorted(methods))


class MethodRoute(APIRoute):
    methods: set[str]

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope.get("method") == "HEAD" and "GET" in self.methods:
            return super().matches({**scope, "method": "GET"})
        return super().matches(scope)

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["method"] == "OPTIONS" and "OPTIONS" not in self.methods:
            await Response(status_code=204, headers={"Allow": allow_header(scope)})(
                scope, receive, send
            )
            return
        if scope["method"] not in self.methods and not (
            scope["method"] == "HEAD" and "GET" in self.methods
        ):
            raise HTTPException(405, "Method Not Allowed", headers={"Allow": allow_header(scope)})
        if scope["method"] == "HEAD" and "GET" in self.methods:
            scope = {**scope, "method": "GET"}
        await super().handle(scope, receive, send)


async def _html_error(request: Request, exc: Exception) -> Response:
    from jinja2 import TemplateNotFound
    from markupsafe import escape

    from obox.web.rendering import template_response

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


class OboxRoute(MethodRoute):
    _html = False

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        handler = _html_error if self._html else api_problem
        handlers = {DomainError: handler, RequestValidationError: handler}
        if self._html:
            handlers[HTTPException] = handler
        middleware = ExceptionMiddleware(super().handle, handlers=handlers)

        async def respond(message: Message) -> None:
            if self._html and message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "private, no-store"
                headers.add_vary_header("Cookie, Authorization, Accept-Language")
            if scope["method"] == "HEAD" and message["type"] == "http.response.body":
                message = {**message, "body": b""}
            await send(message)

        await middleware(dict(scope), receive, respond)


class HTMLRoute(OboxRoute):
    _html = True


def authentication_challenge(request: Request, auth: object | None) -> str:
    if getattr(auth, "api_tokens", False) and "authorization" in request.headers:
        return 'Bearer realm="obox"'
    challenge = 'Cookie realm="obox"'
    cookie_name = getattr(auth, "cookie_name", None)
    if isinstance(cookie_name, str) and cookie_name:
        challenge += f", cookie-name={cookie_name}"
    login_url = getattr(auth, "login_url", None)
    if callable(login_url):
        try:
            url = login_url(request)
        except NoMatchFound:
            pass
        else:
            challenge += f', form-action="{url}"'
    return challenge


def authentication_response(
    request: Request, exc: Exception, response: Response, *, ui: bool = False
) -> Response:
    auth = request.app.state.obox.auth
    if response.status_code == 401 and "WWW-Authenticate" not in response.headers:
        response.headers["WWW-Authenticate"] = authentication_challenge(request, auth)
    if not isinstance(exc, NotAuthenticated) or auth is None:
        return response
    response.headers["Cache-Control"] = "private, no-store"
    response.headers.add_vary_header("X-Obox-Request")
    if getattr(auth, "api_tokens", False) and "authorization" in request.headers:
        return response
    if request.headers.get("x-obox-request") == "true":
        response.headers["X-Obox-Redirect"] = auth.login_url(
            request, next_url=request_target(request)
        )
    elif ui and request.method in {"GET", "HEAD"}:
        return RedirectResponse(
            auth.login_url(request, next_url=request_target(request)),
            status_code=303,
            headers={"Cache-Control": "private, no-store", "Vary": "X-Obox-Request"},
        )
    return response


def accepts_json(value: str, media_type: str = "application/json") -> bool:
    if len(value) > 8192:
        return False
    items = value.split(",")
    if len(items) > 64:
        return False
    matches: list[tuple[int, float]] = []
    for item in items:
        if len(item.strip()) > 256:
            return False
        parts = [part.strip().lower() for part in item.split(";")]
        media = parts[0]
        if not re.fullmatch(r"(?:[a-z0-9!#$&^_.+-]+|\*)/(?:[a-z0-9!#$&^_.+-]+|\*)", media):
            continue
        parameters = [part.partition("=") for part in parts[1:]]
        if any(
            not name.strip() or not separator or not operand.strip()
            for name, separator, operand in parameters
        ):
            continue
        qualities = [operand.strip() for name, _, operand in parameters if name.strip() == "q"]
        if len(qualities) > 1 or any(
            not re.fullmatch(r"(?:0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)", q) for q in qualities
        ):
            continue
        quality = float(qualities[0]) if qualities else 1.0
        if media == media_type:
            matches.append((2, quality))
        elif media == media_type.split("/")[0] + "/*":
            matches.append((1, quality))
        elif media == "*/*":
            matches.append((0, quality))
    return bool(matches) and max(matches)[1] > 0


def _pointer(location: list[str]) -> str:
    return "#" + "".join("/" + part.replace("~", "~0").replace("/", "~1") for part in location)


async def api_problem(request: Request, exc: Exception) -> Response:
    query_body = getattr(request.state, "query_body", False)
    record_write = getattr(request.state, "record_write", False)
    trace_id = getattr(request.state, "trace_id", uuid4().hex)
    overrides = getattr(request.state, "error_status_overrides", {})
    status = next(
        (overrides[cls] for cls in type(exc).__mro__ if cls in overrides), error_status(exc)
    )
    if isinstance(exc, RequestValidationError) and any(
        error["type"] == "json_invalid" for error in exc.errors()
    ):
        status = 400
    code = getattr(exc, "code", None) if isinstance(exc, DomainError) and status != 500 else None
    code = code or {
        400: "malformed_json",
        401: "unauthenticated",
        403: "permission_denied",
        404: "not_found",
        405: "method_not_allowed",
        406: "not_acceptable",
        409: "resource_conflict",
        415: "unsupported_media_type",
        500: "internal_error",
    }.get(status, "validation_error")
    errors: list[FieldError] = []
    if isinstance(exc, BuilderValidationError):
        for name, messages in exc.errors.items():
            location = name.split(".") if name != "__all__" else []
            if record_write and location:
                field = getattr(request.state, "record_fields", {}).get(location[0])
                alias = getattr(field, "validation_alias", None)
                if isinstance(alias, AliasChoices):
                    alias = alias.choices[0]
                if isinstance(alias, AliasPath):
                    location[:1] = [str(part) for part in alias.path]
                else:
                    location[0] = alias or to_camel(location[0])
            pointer = _pointer(location)
            errors.extend(
                FieldError(
                    field=".".join(location) if location else "__all__",
                    pointer="#/query"
                    if query_body
                    else "#"
                    if request.method == "DELETE"
                    else pointer,
                    code=(exc.field_code or code) if record_write else code,
                    detail=translate(request, message),
                )
                for message in messages
            )
    elif isinstance(exc, RequestValidationError):
        for error in exc.errors():
            location = [str(part) for part in error["loc"][1:]]
            message = error["msg"]
            errors.append(
                FieldError(
                    field=".".join(location) if location else "__all__",
                    pointer=_pointer(location),
                    code={"missing": "required", "extra_forbidden": "unknown_field"}.get(
                        error["type"], "invalid_type"
                    ),
                    detail=translate(request, message),
                )
            )
    if status == 500:
        logging.getLogger(__name__).error("ApiOptions request %s failed", trace_id, exc_info=exc)
        detail = translate(request, "Internal server error.")
    elif isinstance(exc, RequestValidationError):
        detail = translate(request, "Invalid input.")
    else:
        detail = translate(request, str(exc.detail) if isinstance(exc, HTTPException) else str(exc))
    try:
        title = "Unprocessable Content" if status == 422 else HTTPStatus(status).phrase
    except ValueError:
        title = "Request failed"
    response = JSONResponse(
        Problem(
            type="urn:obox:problem:" + code,
            title=title,
            status=status,
            code=code,
            detail=detail,
            instance=request.url.path,
            trace_id=trace_id,
            errors=errors,
        ).model_dump(mode="json", exclude_unset=True),
        status_code=status,
        media_type="application/problem+json",
        headers=exc.headers if isinstance(exc, HTTPException) else None,
    )
    runtime = request.app.state.obox
    path = request.scope.get("obox_path", "")
    ui = bool(getattr(request.state, "obox_html_permission", False)) or any(
        path == prefix or path.startswith(prefix + "/") for prefix in runtime.ui_prefixes
    )
    return authentication_response(
        request, exc, response, ui=ui and not isinstance(request.scope.get("route"), ApiRoute)
    )


class ApiRoute(MethodRoute):
    cache_control: str | None = "private, no-store"
    allow_query = True
    binary_upload = False
    download = False
    record_contract = True
    error_status_overrides: Mapping[type[DomainError], int] = MappingProxyType({})

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        responses = {
            status: {
                "content": {
                    "application/problem+json": {"schema": {"$ref": "#/components/schemas/Problem"}}
                }
            }
            for status in sorted(
                {400, 401, 403, 404, 405, 406, 409, 412, 415, 422, 428, 500}
                | set(self.error_status_overrides.values())
            )
        }
        kwargs["responses"] = {**responses, **(kwargs.get("responses") or {})}
        super().__init__(*args, **kwargs)

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope = dict(scope)
        scope["state"] = dict(scope.get("state", {}))
        request = Request(scope)
        request.state.error_status_overrides = self.error_status_overrides
        request.state.query_body = (
            self.record_contract and request.method == "POST" and self.path.endswith(":query")
        )
        request.state.record_write = self.record_contract and (
            request.method in {"POST", "PUT", "PATCH", "DELETE"} and not request.state.query_body
        )
        if request.state.record_write and self.body_field is not None:
            body_type = self.body_field.field_info.annotation
            request.state.record_fields = getattr(body_type, "model_fields", {})
        json_body = not self.binary_upload and (
            request.state.query_body or (request.state.record_write and self.body_field is not None)
        )
        no_store = json_body or request.state.record_write
        provided = request.headers.get("x-request-id", "")
        request.state.trace_id = (
            provided if re.fullmatch(r"[A-Za-z0-9._-]{1,128}", provided) else uuid4().hex
        )
        request.state.language = negotiate(request.headers.get("accept-language", ""))

        async def respond(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request.state.trace_id
                headers["Cache-Control"] = (
                    self.cache_control
                    or headers.get("Cache-Control")
                    or ("private, no-store" if no_store else "private, no-cache")
                )
                headers.add_vary_header("Cookie, Authorization, Accept-Language")
                headers["Content-Language"] = request.state.language
            if request.method == "HEAD" and message["type"] == "http.response.body":
                message = {**message, "body": b""}
            await send(message)

        async def dispatch(scope: Scope, receive: Receive, send: Send) -> None:
            if request.method == "OPTIONS":
                await MethodRoute.handle(self, scope, receive, send)
                return
            if not self.download and not accepts_json(request.headers.get("accept", "*/*")):
                raise HTTPException(406, "Use an application/json response.")
            if self.record_contract and request.method in {"PATCH", "DELETE"}:
                for name in ("If-None-Match", "If-Unmodified-Since"):
                    if name in request.headers:
                        raise invalid(name, "Unsupported precondition.", "unsupported_precondition")
            if json_body and (
                request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                != "application/json"
            ):
                raise HTTPException(415, "Use application/json.")
            if (no_store or not self.allow_query) and request.query_params:
                raise invalid(
                    next(iter(request.query_params)),
                    "Query string must be empty." if no_store else "Unknown query parameter.",
                    "unknown_parameter",
                )
            await MethodRoute.handle(self, scope, receive, send)

        await ExceptionMiddleware(
            dispatch,
            handlers={
                Exception: api_problem,
                HTTPException: api_problem,
                RequestValidationError: api_problem,
            },
        )(scope, receive, respond)


class ModelApiRoute(ApiRoute):
    """The route type used by generated REST operations."""


def is_generated_route(route: RouteContext) -> bool:
    return isinstance(route.original_route, ModelApiRoute) or (route.name or "").startswith(
        "obox:views:"
    )


def _route_key(method: str, path: str) -> tuple[str, str]:
    return method, re.sub(r"\{[^}]+\}", "{}", path)


def check_route_conflicts(
    routes: Iterable[RouteContext], *, generated_only: bool = False, kind: str = "API route"
) -> None:
    registered: dict[tuple[str, str], bool] = {}
    for route in routes:
        if route.path is None:
            continue
        generated = is_generated_route(route)
        for method in route.methods or ():
            key = _route_key(method, route.path)
            if key in registered and (not generated_only or generated or registered[key]):
                raise ImproperlyConfigured(f"Duplicate {kind}: {method} {route.path}.")
            registered[key] = generated
