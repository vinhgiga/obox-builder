"""Discover registered API resources within the caller's permissions."""

from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic.alias_generators import to_camel
from sqlalchemy import Enum

from obox.core.principal import Identity, has_permission
from obox.resources import ModelResource
from obox.web.dependencies import login_required
from obox.web.routes import ApiRoute
from obox.web.schemas import ApiResponse


@dataclass(frozen=True)
class ResourceMetadata:
    path: str
    resource: ModelResource[Any]
    permissions: tuple[str, ...]


class _Field(ApiResponse):
    name: str
    type: str
    nullable: bool
    required_on_create: bool
    read_only: bool
    relation: str | None
    choices: list[str]


class _Resource(ApiResponse):
    path: str
    fields: list[_Field]


class _Catalog(ApiResponse):
    resources: list[_Resource]


def metadata_router(prefix: str, definitions: list[ResourceMetadata]) -> APIRouter:
    router = APIRouter(prefix=prefix, route_class=ApiRoute)

    @router.get("/meta", name="obox:api:metadata")
    async def metadata(actor: Annotated[Identity, Depends(login_required())]) -> _Catalog:
        visible = [
            entry
            for entry in definitions
            if all(has_permission(actor, permission) for permission in entry.permissions)
        ]
        paths = {entry.resource.pk.table: entry.path for entry in visible}
        resources = []
        for entry in visible:
            resource = entry.resource
            fields = []
            for name in resource.readable:
                column = resource.specs[name].column
                field = resource.input_schema.model_fields.get(name)
                choices = list(column.type.enums) if isinstance(column.type, Enum) else []
                relation = next(
                    (
                        paths[fk.column.table]
                        for fk in column.foreign_keys
                        if fk.column.table in paths
                    ),
                    None,
                )
                fields.append(
                    _Field(
                        name=to_camel(name),
                        type="enum" if choices else column.type.python_type.__name__,
                        nullable=bool(column.nullable),
                        required_on_create=field is not None and field.is_required(),
                        read_only=name not in resource.writable,
                        relation=relation,
                        choices=choices,
                    )
                )
            resources.append(_Resource(path=entry.path, fields=fields))
        return _Catalog(resources=resources)

    return router
