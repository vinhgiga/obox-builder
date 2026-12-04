"""Compose generated resource operations with native FastAPI routers."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from types import GenericAlias
from typing import Annotated, Any, Literal, Protocol, TypeVar, cast
from urllib.parse import quote

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import iter_route_contexts
from pydantic import BaseModel, ConfigDict, Field, SkipValidation, create_model
from pydantic.alias_generators import to_camel

from obox.core.exceptions import ImproperlyConfigured, InvalidQuery
from obox.db.fields import schema
from obox.db.filters import MAX_FILTER_LENGTH
from obox.db.identity import model_permission
from obox.resources import ModelResource
from obox.runtime.context import Context
from obox.web.dependencies import PUBLIC, api_context
from obox.web.query import invalid, parameters
from obox.web.routes import ApiRoute, check_route_conflicts
from obox.web.schemas import ApiRequest, ApiResponse

__all__ = [
    "PUBLIC",
    "ApiRequest",
    "ApiResponse",
    "Context",
    "CrudApi",
    "ModelApi",
    "action",
    "api_context",
]

ApiOperation = Literal["list", "retrieve", "create", "put", "patch", "delete", "groups"]

_ROUTES: dict[ApiOperation, tuple[str, str, int, str]] = {
    "list": ("GET", "", 200, "list"),
    "retrieve": ("GET", "/{id}", 200, "read"),
    "create": ("POST", "", 201, "create"),
    "put": ("PUT", "/{id}", 200, "update"),
    "patch": ("PATCH", "/{id}", 200, "patch"),
    "delete": ("DELETE", "/{id}", 204, "delete"),
    "groups": ("GET", ":groups", 200, "list"),
}
_WRITES = {"create", "put", "patch"}


_Handler = TypeVar("_Handler", bound=Callable[..., Any])


class _ActionDecorator(Protocol):
    def __call__(self, handler: _Handler, /) -> _Handler: ...


def _action(
    method: str, path: str | None = None, *, permission: str, **options: Any
) -> _ActionDecorator:
    def decorate(handler: _Handler) -> _Handler:
        handler.__dict__["_obox_action"] = method, path, permission, options
        return handler

    return decorate


class _Actions:
    get = staticmethod(partial(_action, "GET"))
    post = staticmethod(partial(_action, "POST"))
    put = staticmethod(partial(_action, "PUT"))
    patch = staticmethod(partial(_action, "PATCH"))
    delete = staticmethod(partial(_action, "DELETE"))


action = _Actions()


class CrudApi:
    """Group stateless action methods under a resource namespace."""

    name: str

    @classmethod
    def as_router(cls, prefix: str, *, permission_prefix: str | None = None) -> APIRouter:
        if not re.fullmatch(r"/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*", prefix):
            raise ImproperlyConfigured("Provide an absolute API prefix.")
        router = APIRouter(prefix=prefix, tags=[prefix.rsplit("/", 1)[-1]])
        instance = cls()
        for name in dir(cls):
            if spec := getattr(getattr(cls, name), "_obox_action", None):
                method, path, permission, options = spec
                if (
                    permission_prefix is None
                    or not isinstance(permission, str)
                    or not permission.isidentifier()
                ):
                    raise ImproperlyConfigured(
                        "Actions require a local permission and a permission namespace."
                    )
                options = dict(options)
                dependencies = [
                    Depends(api_context(permission=f"{permission_prefix}.{permission}", csrf=True))
                ]
                dependencies.extend(options.pop("dependencies", ()))
                router.add_api_route(
                    "/" + name.replace("_", "-") if path is None else path,
                    getattr(instance, name),
                    methods=[method],
                    dependencies=dependencies,
                    **options,
                )
        return router


class ModelApi(CrudApi):
    """Expose selected operations on a shared resource."""

    resource: type[ModelResource[Any]]
    operations: Sequence[ApiOperation]
    return_record: bool | None = None

    @classmethod
    def as_router(cls, prefix: str, *, permission_prefix: str | None = None) -> APIRouter:
        router = super().as_router(prefix, permission_prefix=permission_prefix)
        resource = getattr(cls, "resource", None)
        if not isinstance(resource, type) or not issubclass(resource, ModelResource):
            raise ImproperlyConfigured("ModelApi.resource must be a ModelResource class.")
        if cls.return_record is not None and not isinstance(cls.return_record, bool):
            raise ImproperlyConfigured("return_record must be a boolean.")
        _add_resource(
            router, resource(), getattr(cls, "operations", ()), cls.return_record, permission_prefix
        )
        check_route_conflicts(iter_route_contexts(router.routes))
        return router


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


def _body_schema(resource: ModelResource[Any], operation: ApiOperation) -> type[ApiRequest]:
    fields: dict[str, Any] = {}
    for name in resource.writable:
        info = resource.input_schema.model_fields[name]
        required = operation == "put" or (operation == "create" and info.is_required())
        # The resource validates the canonical input once, after merging PATCH with the record.
        fields[name] = (
            Annotated[info.rebuild_annotation(), SkipValidation],
            Field(... if required else None, validation_alias=info.validation_alias),
        )
    return create_model(
        f"{resource.model.__name__}{operation.title()}", __base__=ApiRequest, **fields
    )


def _read_model(resource: ModelResource[Any]) -> type[BaseModel]:
    definition = resource.schema
    if definition is None:
        return schema(
            f"{resource.model.__name__}Read", resource.specs, resource.readable, base=ApiResponse
        )
    if issubclass(definition, ApiResponse):
        return definition
    return create_model(f"{definition.__name__}Response", __base__=(definition, ApiResponse))


def _page_model(resource: ModelResource[Any], read: type[BaseModel]) -> type[BaseModel]:
    fields: dict[str, Any] = {
        name: (info.rebuild_annotation(), Field(None, serialization_alias=info.serialization_alias))
        for name, info in read.model_fields.items()
    }
    name = resource.model.__name__ if resource.schema is None else read.__name__
    item = create_model(f"{name}ListItem", __base__=ApiResponse, **fields)
    return create_model(
        f"{resource.model.__name__}Page",
        __base__=_Page,
        items=(cast("type[Any]", GenericAlias(list, item)), ...),
    )


async def _project(resource: ModelResource[Any], obj: Any, fields: Sequence[str]) -> dict[str, Any]:
    await resource.ensure_loaded(obj, fields)
    return {name: resource.specs[name].serialize(getattr(obj, name)) for name in fields}


def _list_endpoint(
    definition: ModelResource[Any],
    dependency: Callable[..., Awaitable[Context]],
    read: type[BaseModel],
) -> Callable[..., Any]:
    custom_read = definition.schema is not None
    read_fields = tuple(read.model_fields)
    aliases = {
        field.serialization_alias or to_camel(name): name
        for name, field in read.model_fields.items()
    }

    async def list_rows(
        request: Request,
        params: Annotated[_ListParams, Query()],
        ctx: Context = Depends(dependency),
    ) -> dict[str, Any] | JSONResponse:
        raw = parameters(
            request.query_params.multi_items(),
            {"q", "filter", "ordering", "limit", "offset", "includeTotal", "fields"},
        )
        names: Sequence[str] = read_fields
        if params.fields is not None:
            selected = params.fields.split(",")
            if len(selected) != len(set(selected)) or any(name not in aliases for name in selected):
                raise invalid("fields", "Choose unique, readable fields.")
            names = [aliases[name] for name in selected]
        resource = definition.bind(ctx.session, ctx.principal)
        result = await resource.list(
            collection=resource.collection(raw),
            limit=min(params.limit or 50, 100),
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
                    await _project(resource, row, read_fields), by_name=True
                )
                items.append(record.model_dump(mode="json", by_alias=True, include=set(names)))
            return JSONResponse(
                {
                    "items": items,
                    **{to_camel(key): value for key, value in pagination.items()},
                }
            )
        return {
            "items": [await _project(resource, row, names) for row in result.items],
            **pagination,
        }

    return list_rows


def _group_endpoint(
    definition: ModelResource[Any], dependency: Callable[..., Awaitable[Context]]
) -> Callable[..., Any]:
    async def list_groups(
        request: Request,
        params: Annotated[_GroupParams, Query()],
        ctx: Context = Depends(dependency),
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
            limit=min(params.limit or 50, 100),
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


def _record_endpoint(
    definition: ModelResource[Any],
    operation: ApiOperation,
    dependency: Callable[..., Awaitable[Context]],
    *,
    return_record: bool,
) -> Callable[..., Any]:
    lookup_name = definition.lookup_name
    key_type: Any = Annotated[definition.specs[lookup_name].annotation, Path()]

    async def written(resource: ModelResource[Any], obj: Any) -> dict[str, Any] | Response:
        if not return_record:
            return Response(status_code=204)
        record = await resource.get_object(
            getattr(obj, resource.pk_name), lookup_field=resource.pk_name
        )
        return await _project(resource, record, resource.readable)

    if operation == "create":

        async def create_row(
            request: Request,
            response: Response,
            data: ApiRequest,
            ctx: Context = Depends(dependency),
        ) -> dict[str, Any] | Response:
            resource = definition.bind(ctx.session, ctx.principal)
            obj = await resource.create(data)
            result = await written(resource, obj)
            if return_record:
                identity = quote(str(getattr(obj, lookup_name)), safe="")
                response.headers["Location"] = f"{request.url.path.rstrip('/')}/{identity}"
            return result

        create_row.__annotations__["data"] = _body_schema(definition, operation)
        return create_row

    if operation in {"put", "patch"}:

        async def change_row(
            id: Any, data: ApiRequest, ctx: Context = Depends(dependency)
        ) -> dict[str, Any] | Response:
            resource = definition.bind(ctx.session, ctx.principal)
            obj = await resource.get_object(id, action=None)
            return await written(resource, await resource.update(obj, data))

        change_row.__annotations__.update(id=key_type, data=_body_schema(definition, operation))
        return change_row

    if operation == "delete":

        async def delete_row(id: Any, ctx: Context = Depends(dependency)) -> Response:
            resource = definition.bind(ctx.session, ctx.principal)
            await resource.destroy(await resource.get_object(id, action=None))
            return Response(status_code=204)

        delete_row.__annotations__["id"] = key_type
        return delete_row

    async def read_row(
        request: Request, id: Any, ctx: Context = Depends(dependency)
    ) -> dict[str, Any]:
        parameters(request.query_params.multi_items())
        resource = definition.bind(ctx.session, ctx.principal)
        return await _project(resource, await resource.get_object(id), resource.readable)

    read_row.__annotations__["id"] = key_type
    return read_row


def _add_resource(
    router: APIRouter,
    definition: ModelResource[Any],
    operations: Sequence[ApiOperation],
    return_record: bool | None,
    permission_prefix: str | None,
) -> None:
    if (
        isinstance(operations, str)
        or not isinstance(operations, Sequence)
        or not operations
        or any(not isinstance(op, str) or op not in _ROUTES for op in operations)
    ):
        raise ImproperlyConfigured("Choose valid resource API operations.")
    if "groups" in operations and not definition.query_fields["group"]:
        raise ImproperlyConfigured("Groups require at least one groupable field.")
    if "create" in operations:
        definition.check_create()

    if return_record is None:
        return_record = "retrieve" in operations
    if return_record and "retrieve" not in operations:
        raise ImproperlyConfigured("Returning a written record requires the retrieve operation.")
    read = _read_model(definition) if {"list", "retrieve"}.intersection(operations) else None

    def permission(action: str) -> str:
        if permission_prefix is not None:
            return f"{permission_prefix}.{action}"
        return model_permission(definition.model, action)

    for operation in operations:
        verb, path, status, action = _ROUTES[operation]
        grants: tuple[str, ...] = (permission(action),)
        if operation in _WRITES and return_record:
            grants = tuple(dict.fromkeys((*grants, permission("read"))))
        dependency = api_context(permission=grants, csrf=True)
        response_model = None
        if operation == "list" and read is not None:
            endpoint = _list_endpoint(definition, dependency, read)
            response_model = _page_model(definition, read)
        elif operation == "groups":
            endpoint = _group_endpoint(definition, dependency)
            response_model = _Groups
        else:
            endpoint = _record_endpoint(
                definition, operation, dependency, return_record=return_record
            )
            if operation == "retrieve" or (operation in _WRITES and return_record):
                response_model = read
            elif operation in _WRITES:
                status = 204
        router.add_api_route(
            path,
            endpoint,
            route_class_override=ApiRoute,
            methods=[verb],
            status_code=status,
            response_model=response_model,
            response_model_exclude_unset=operation in {"list", "groups"},
            name=f"obox:api:{router.prefix}:{operation}",
        )
