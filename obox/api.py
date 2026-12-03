"""Typed model routes for native FastAPI applications."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import partial, update_wrapper
from inspect import Parameter, isfunction, signature
from types import GenericAlias
from typing import (
    Annotated,
    Any,
    ClassVar,
    Generic,
    Literal,
    ParamSpec,
    TypeVar,
    cast,
    get_type_hints,
)
from urllib.parse import quote

from fastapi import APIRouter, Path, Query, Request, Response
from fastapi.params import Depends as Dependency
from fastapi.responses import JSONResponse
from fastapi.routing import RouteContext, iter_route_contexts
from pydantic import BaseModel, ConfigDict, Field, SkipValidation, create_model
from pydantic.alias_generators import to_camel
from starlette.routing import compile_path

from obox.core.exceptions import ImproperlyConfigured, InvalidQuery
from obox.db.fields import normalize, schema
from obox.db.filters import MAX_FILTER_LENGTH
from obox.db.identity import model_permission
from obox.resources import ModelResource, _ResourceApi
from obox.runtime.context import Context
from obox.web.dependencies import (
    PUBLIC,
    READ_METHODS,
    PermissionPolicy,
    api_context,
    permission_names,
)
from obox.web.query import invalid, parameters
from obox.web.routes import ApiRoute
from obox.web.schemas import ApiRequest, ApiResponse

ModelT = TypeVar("ModelT")
P = ParamSpec("P")
R = TypeVar("R")
_CrudAction = Literal["list", "retrieve", "create", "put", "patch", "delete"]

__all__ = [
    "PUBLIC",
    "ApiRequest",
    "ApiResponse",
    "BaseApi",
    "Context",
    "ModelApi",
    "action",
    "api_context",
]

_ROUTES: dict[_CrudAction, tuple[str, str, int, str]] = {
    "list": ("GET", "", 200, "list"),
    "retrieve": ("GET", "/{id}", 200, "read"),
    "create": ("POST", "", 201, "create"),
    "put": ("PUT", "/{id}", 200, "update"),
    "patch": ("PATCH", "/{id}", 200, "patch"),
    "delete": ("DELETE", "/{id}", 204, "delete"),
}


class _ModelRoute(ApiRoute):
    """Identify model routes during collision and shadowing checks."""


class _CustomModelRoute(_ModelRoute):
    record_contract = False


@dataclass(frozen=True)
class _Action:
    method: str
    path: str
    permission: PermissionPolicy
    options: dict[str, Any]


def action(
    method: str, path: str, *, permission: PermissionPolicy, **options: Any
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    if not isinstance(method, str) or method.upper() not in {
        "GET",
        "POST",
        "PUT",
        "PATCH",
        "DELETE",
    }:
        raise ImproperlyConfigured("Choose a supported HTTP method for @action.")
    method = method.upper()
    permission_names(permission, allow_public=method in READ_METHODS)
    if (
        not isinstance(path, str)
        or (path and not path.startswith("/"))
        or any(char in path for char in "?#\\")
    ):
        raise ImproperlyConfigured("Provide an API route path relative to its prefix.")
    try:
        _, path_format, converters = compile_path(path)
    except (AssertionError, ValueError) as exc:
        raise ImproperlyConfigured(f"Invalid API route path: {path}.") from exc
    for name in converters:
        path_format = path_format.replace(f"{{{name}}}", "", 1)
    if "{" in path_format or "}" in path_format:
        raise ImproperlyConfigured(f"Invalid API route path: {path}.")
    if {"methods", "route_class_override"} & options.keys():
        raise ImproperlyConfigured("@action selects the method and route class.")

    def decorate(handler: Callable[P, R]) -> Callable[P, R]:
        if not isfunction(handler) or "__obox_action__" in vars(handler):
            raise ImproperlyConfigured("Use one @action per BaseApi instance method.")
        vars(handler)["__obox_action__"] = _Action(method, path, permission, options)
        return handler

    return decorate


def _custom_endpoint(
    method: Callable[..., Any], owner: type[Any], dependency: Dependency
) -> Callable[..., Any]:
    try:
        hints = get_type_hints(method, localns=dict(vars(owner)), include_extras=True)
    except NameError as exc:
        raise ImproperlyConfigured(
            f"Cannot resolve annotations for {method.__qualname__}."
        ) from exc
    original = signature(method)
    params = []
    for parameter in original.parameters.values():
        annotation = hints.get(parameter.name, parameter.annotation)
        if annotation is Context and parameter.default is Parameter.empty:
            annotation = Annotated[Context, dependency]
        params.append(parameter.replace(annotation=annotation))
    endpoint = update_wrapper(partial(method), method)
    vars(endpoint)["__signature__"] = original.replace(
        parameters=params, return_annotation=hints.get("return", original.return_annotation)
    )
    return endpoint


class _CollectionParams(ApiRequest):
    model_config = ConfigDict(extra="ignore")
    q: str = ""
    filter: str = Field(default="", max_length=MAX_FILTER_LENGTH)
    limit: int | None = Field(default=None, ge=1)
    offset: int = Field(default=0, ge=0, le=2**31 - 1)
    include_total: bool = False


class _ListParams(_CollectionParams):
    ordering: str = ""
    fields: str | None = Field(default=None, max_length=4096)


class _GroupParams(_CollectionParams):
    group: str = Field(description="One to three group fields.")


class _Page(ApiResponse):
    limit: int
    offset: int
    has_more: bool
    total: int | None


class _Group(ApiResponse):
    key: dict[str, Any]
    count: int


class _Groups(_Page):
    by: list[str]
    total: int | None = None
    items: list[_Group]


def _body_schema(
    resource: ModelResource[Any], definition: type[BaseModel], operation: _CrudAction
) -> type[ApiRequest]:
    fields: dict[str, Any] = {}
    for name, info in definition.model_fields.items():
        if name in resource.writable:
            required = operation == "put" or (operation == "create" and info.is_required())
            fields[name] = (
                Annotated[info.rebuild_annotation(), SkipValidation],
                ... if required else None,
            )
    return create_model(
        f"{resource.model.__name__}{operation.title()}", __base__=ApiRequest, **fields
    )


def _read_models(
    resource: ModelResource[Any], definition: type[BaseModel] | None
) -> tuple[type[BaseModel], type[BaseModel]]:
    name = resource.model.__name__
    if definition is None:
        return (
            schema(f"{name}Read", resource.specs, resource.readable, base=ApiResponse),
            schema(
                f"{name}ListItem", resource.specs, resource.readable, partial=True, base=ApiResponse
            ),
        )
    normalize(definition.model_fields, resource.model, dict.fromkeys(resource.readable))
    read = (
        definition
        if issubclass(definition, ApiResponse)
        else create_model(f"{definition.__name__}Response", __base__=(definition, ApiResponse))
    )
    fields: dict[str, Any] = {
        key: (info.rebuild_annotation(), Field(None, serialization_alias=info.serialization_alias))
        for key, info in read.model_fields.items()
    }
    return read, create_model(f"{read.__name__}ListItem", __base__=ApiResponse, **fields)


def _route_key(method: str, path: str) -> tuple[str, str]:
    return method, re.sub(r"\{[^}]+\}", "{}", path)


def check_route_conflicts(routes: Iterable[RouteContext], *, generated_only: bool = False) -> None:
    registered: dict[tuple[str, str], bool] = {}
    for route in routes:
        if route.path is None:
            continue
        generated = isinstance(route.original_route, _ModelRoute)
        for method in route.methods or ():
            key = _route_key(method, route.path)
            if key in registered and (not generated_only or generated or registered[key]):
                raise ImproperlyConfigured(f"Duplicate API route: {method} {route.path}.")
            registered[key] = generated


class ModelApi:
    name: str
    apis: Sequence[type[BaseApi[Any]] | _ResourceApi] = ()


class BaseApi(Generic[ModelT]):
    """Declare REST actions and optionally select generated resource operations."""

    resource: type[ModelResource[ModelT]]
    operations: Sequence[_CrudAction] = ()
    read_schema: type[BaseModel] | None = None
    create_schema: type[BaseModel] | None = None
    update_schema: type[BaseModel] | None = None
    _custom_actions: ClassVar[tuple[tuple[str, type[Any], _Action], ...]] = ()

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if (
            not isinstance(cls.operations, Sequence)
            or isinstance(cls.operations, (str, bytes))
            or any(
                not isinstance(operation, str) or operation not in _ROUTES
                for operation in cls.operations
            )
        ):
            raise ImproperlyConfigured("BaseApi.operations must contain resource operations.")
        members = {
            name: (owner, member)
            for owner in reversed(cls.__mro__)
            for name, member in vars(owner).items()
        }
        removed = members.keys() & {
            "prefix",
            "actions",
            "permissions",
            "default_limit",
            "max_limit",
            "dependencies",
            "principal_dependency",
            "tags",
            "error_status_overrides",
        }
        if removed:
            raise ImproperlyConfigured(f"Removed BaseApi options: {', '.join(sorted(removed))}.")
        for field in ("read_schema", "create_schema", "update_schema"):
            definition = getattr(cls, field)
            if definition is not None and (
                not isinstance(definition, type) or not issubclass(definition, BaseModel)
            ):
                raise ImproperlyConfigured(f"BaseApi.{field} must be a Pydantic model.")
        if reserved := _ROUTES.keys() & members.keys():
            raise ImproperlyConfigured(
                f"Reserved BaseApi action names: {', '.join(sorted(reserved))}."
            )
        custom = []
        for name, (owner, member) in members.items():
            spec = getattr(getattr(member, "__func__", member), "__obox_action__", None)
            if spec is not None:
                if not isfunction(member):
                    raise ImproperlyConfigured("@action must decorate a BaseApi instance method.")
                custom.append((name, owner, spec))
        cls._custom_actions = tuple(custom)

    @classmethod
    def as_router(cls, prefix: str) -> APIRouter:
        api = cls()
        resource = getattr(cls, "resource", None)
        if isinstance(resource, type) and issubclass(resource, ModelResource):
            return api.build_resource_router(prefix, resource())
        if cls.operations or not cls._custom_actions:
            raise ImproperlyConfigured("Define a ModelResource class.")
        router = _api_router(prefix)
        api._add_actions(router, prefix)
        check_route_conflicts(iter_route_contexts(router.routes))
        return router

    def build_resource_router(
        self,
        prefix: str,
        resource: ModelResource[ModelT],
        *,
        permission_prefix: str | None = None,
    ) -> APIRouter:
        router = _api_router(prefix)
        self._add_actions(router, prefix)
        self._add_crud(
            router, prefix, resource, self.operations or tuple(_ROUTES), permission_prefix
        )
        check_route_conflicts(iter_route_contexts(router.routes))
        return router

    def _add_actions(self, router: APIRouter, prefix: str) -> None:
        for name, owner, spec in self._custom_actions:
            dependency = Dependency(api_context(permission=spec.permission, csrf=True))
            options = spec.options.copy()
            options.setdefault("name", f"obox:api:{prefix}:custom:{name}")
            options["dependencies"] = [dependency, *(options.get("dependencies") or ())]
            router.add_api_route(
                spec.path,
                _custom_endpoint(getattr(self, name), owner, dependency),
                methods=[spec.method],
                route_class_override=_CustomModelRoute,
                **options,
            )

    def _add_crud(
        self,
        router: APIRouter,
        prefix: str,
        resource: ModelResource[ModelT],
        operations: Sequence[_CrudAction],
        permission_prefix: str | None = None,
    ) -> None:
        if "create" in operations:
            resource.check_create()
        for definition in (self.create_schema, self.update_schema):
            if definition is not None:
                normalize(definition.model_fields, resource.model, dict.fromkeys(resource.writable))
        custom_read = self.read_schema or resource.schema
        read, projected = _read_models(resource, custom_read)
        for operation in operations:
            verb, path, status, permission_action = _ROUTES[operation]
            permission = (
                f"{permission_prefix}.{permission_action}"
                if permission_prefix is not None
                else model_permission(resource.model, permission_action)
            )
            dependency = Dependency(api_context(permission=permission, csrf=True))
            name = f"obox:api:{prefix}:{operation}"
            response_model: Any = read
            if operation == "delete":
                response_model = None
            elif operation == "list":
                response_model = create_model(
                    f"{resource.model.__name__}Page",
                    __base__=_Page,
                    items=(cast("type[Any]", GenericAlias(list, projected)), ...),
                )
            router.add_api_route(
                path,
                self._endpoint(resource, operation, dependency, read, custom_read is not None),
                methods=[verb],
                status_code=status,
                response_model=response_model,
                response_model_exclude_unset=operation == "list",
                name=name,
            )
            if operation == "list":
                self._add_groups(router, prefix, resource, dependency)

    def _add_groups(
        self,
        router: APIRouter,
        prefix: str,
        resource: ModelResource[ModelT],
        dependency: Dependency,
    ) -> None:
        if resource.query_fields["group"]:
            router.add_api_route(
                ":groups",
                self._group_endpoint(resource, dependency),
                methods=["GET"],
                response_model=_Groups,
                response_model_exclude_unset=True,
                name=f"obox:api:{prefix}:groups",
            )

    @staticmethod
    async def _project(
        resource: ModelResource[ModelT], obj: ModelT, fields: Sequence[str] | None = None
    ) -> dict[str, Any]:
        names = resource.readable if fields is None else fields
        await resource.ensure_loaded(obj, names)
        return {name: resource.specs[name].serialize(getattr(obj, name)) for name in names}

    def _limit(self, params: _CollectionParams) -> int:
        return min(params.limit or 50, 100)

    def _endpoint(
        self,
        definition: ModelResource[ModelT],
        operation: _CrudAction,
        dependency: Any,
        read: type[BaseModel],
        custom_read: bool,
    ) -> Callable[..., Any]:
        lookup_name = definition.lookup_name
        annotation = definition.specs[lookup_name].annotation
        key_type: Any = Annotated[annotation, Path()]
        read_fields = tuple(read.model_fields)
        if operation == "list":
            aliases = {
                field.serialization_alias or to_camel(name): name
                for name, field in read.model_fields.items()
            }

            async def list_rows(
                request: Request, params: Annotated[_ListParams, Query()], ctx: Context = dependency
            ) -> dict[str, Any] | JSONResponse:
                raw = parameters(
                    request.query_params.multi_items(),
                    {"q", "filter", "ordering", "limit", "offset", "includeTotal", "fields"},
                )
                names: Sequence[str] = read_fields
                if params.fields is not None:
                    selected = params.fields.split(",")
                    if len(selected) != len(set(selected)) or any(
                        name not in aliases for name in selected
                    ):
                        raise invalid("fields", "Choose unique, readable fields.")
                    names = [aliases[name] for name in selected]
                resource = definition.bind(ctx.session, ctx.principal)
                result = await resource.list(
                    collection=resource.collection(raw),
                    limit=self._limit(params),
                    offset=params.offset,
                    include_total=params.include_total,
                )
                pagination = {
                    "limit": result.limit,
                    "offset": result.offset,
                    "has_more": result.has_more,
                    "total": result.total,
                }
                if custom_read:
                    items = []
                    for row in result.items:
                        record = read.model_validate(
                            await self._project(resource, row, read_fields), by_name=True
                        )
                        items.append(
                            record.model_dump(mode="json", by_alias=True, include=set(names))
                        )
                    return JSONResponse(
                        {
                            "items": items,
                            **{to_camel(key): value for key, value in pagination.items()},
                        }
                    )
                return {
                    "items": [await self._project(resource, row, names) for row in result.items],
                    **pagination,
                }

            return list_rows

        if operation in {"create", "put", "patch"}:
            override = self.create_schema if operation == "create" else self.update_schema
            body = _body_schema(definition, override or definition.input_schema, operation)

            async def create_row(
                request: Request, response: Response, data: ApiRequest, ctx: Context = dependency
            ) -> dict[str, Any]:
                resource = definition.bind(ctx.session, ctx.principal)
                resource._request_schema = override
                obj = await resource.create(data)
                await resource.ensure_loaded(obj, (lookup_name,))
                identity = quote(str(getattr(obj, lookup_name)), safe="")
                response.headers["Location"] = f"{request.url.path.rstrip('/')}/{identity}"
                return await self._project(resource, obj, read_fields)

            async def change_row(
                id: Any, data: ApiRequest, ctx: Context = dependency
            ) -> dict[str, Any]:
                resource = definition.bind(ctx.session, ctx.principal)
                resource._request_schema = override
                obj = await resource.get_object(id, action=None)
                return await self._project(resource, await resource.update(obj, data), read_fields)

            if operation == "create":
                create_row.__annotations__["data"] = body
                return create_row
            change_row.__annotations__.update(id=key_type, data=body)
            return change_row

        if operation == "delete":

            async def delete_row(id: Any, ctx: Context = dependency) -> Response:
                resource = definition.bind(ctx.session, ctx.principal)
                await resource.destroy(await resource.get_object(id, action=None))
                return Response(status_code=204)

            delete_row.__annotations__["id"] = key_type
            return delete_row

        async def read_row(request: Request, id: Any, ctx: Context = dependency) -> dict[str, Any]:
            parameters(request.query_params.multi_items())
            resource = definition.bind(ctx.session, ctx.principal)
            return await self._project(resource, await resource.get_object(id), read_fields)

        read_row.__annotations__["id"] = key_type
        return read_row

    def _group_endpoint(
        self, definition: ModelResource[ModelT], dependency: Any
    ) -> Callable[..., Any]:
        async def list_groups(
            request: Request, params: Annotated[_GroupParams, Query()], ctx: Context = dependency
        ) -> dict[str, Any]:
            raw = parameters(
                request.query_params.multi_items(),
                {"group", "q", "filter", "limit", "offset", "includeTotal"},
            )
            resource = definition.bind(ctx.session, ctx.principal)
            state = resource.collection(raw)
            if not state.group:
                raise InvalidQuery("Choose at least one group field.")
            by = [to_camel(term["field"]) for term in state.group]
            result = await resource.groups(
                state,
                limit=self._limit(params),
                offset=params.offset,
                include_total=params.include_total,
            )
            return {
                "by": by,
                "items": [
                    {"key": dict(zip(by, row[:-1], strict=True)), "count": row[-1]}
                    for row in result.items
                ],
                "limit": result.limit,
                "offset": result.offset,
                "has_more": result.has_more,
                **({"total": result.total} if params.include_total else {}),
            }

        return list_groups


def _api_router(prefix: str) -> APIRouter:
    if not isinstance(prefix, str) or not re.fullmatch(
        r"/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*", prefix
    ):
        raise ImproperlyConfigured("Provide an absolute API prefix.")
    return APIRouter(prefix=prefix, tags=[prefix.rsplit("/", 1)[-1]], route_class=_ModelRoute)


def _build_api_router(
    prefix: str, apis: Sequence[type[BaseApi[Any]] | _ResourceApi], *, permission_prefix: str
) -> APIRouter:
    defaults = [api for api in apis if isinstance(api, _ResourceApi)]
    if len(defaults) > 1:
        raise ImproperlyConfigured("Declare one ModelResource.as_api() per ModelApi.")
    resource = defaults[0].resource() if defaults else None
    router = _api_router(prefix)
    for declaration in apis:
        if isinstance(declaration, _ResourceApi):
            continue
        if not isinstance(declaration, type) or not issubclass(declaration, BaseApi):
            raise ImproperlyConfigured("Use BaseApi classes or ModelResource.as_api().")
        api = declaration()
        api._add_actions(router, prefix)
        if api.operations:
            definition = getattr(api, "resource", type(resource) if resource else None)
            if not isinstance(definition, type) or not issubclass(definition, ModelResource):
                raise ImproperlyConfigured("Define a ModelResource for BaseApi.operations.")
            explicit = (
                resource if resource is not None and type(resource) is definition else definition()
            )
            api._add_crud(router, prefix, explicit, api.operations, permission_prefix)
    if resource is not None:
        keys = {
            _route_key(method, route.path.removeprefix(prefix))
            for route in iter_route_contexts(router.routes)
            if route.path is not None
            for method in route.methods or ()
        }
        operations = [
            operation
            for operation, (method, path, _, _) in _ROUTES.items()
            if _route_key(method, path) not in keys
        ]
        fallback = BaseApi[Any]()
        if operations:
            fallback._add_crud(router, prefix, resource, operations, permission_prefix)
        if "list" not in operations and ("GET", ":groups") not in keys:
            dependency = Dependency(api_context(permission=f"{permission_prefix}.list", csrf=True))
            fallback._add_groups(router, prefix, resource, dependency)
    router.routes.sort(key=lambda route: "{" in getattr(route, "path", ""))
    check_route_conflicts(iter_route_contexts(router.routes))
    return router
