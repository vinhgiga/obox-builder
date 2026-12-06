from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import and_, select
from sqlalchemy.orm import aliased
from sqlalchemy.sql.util import ClauseAdapter

from obox.core.context import Context
from obox.core.errors import forbidden
from obox.core.registry import ModelPage, Registry
from obox.resource.meta import Resource

from .state import disallowed, invalid


@dataclass(frozen=True, slots=True)
class Hop:
    resource: Resource
    name: str
    target: Resource


class Fields:
    def __init__(self, registry: Registry, ctx: Context, surface: str, *, public: bool = False):
        self.registry = registry
        self.ctx = ctx
        self.surface = surface
        self.public = public

    def name(self, resource: Resource, key: str) -> str:
        for name, alias in resource.aliases.items():
            if alias == key:
                return name
        for name in resource.relations.keys() | resource.computed.keys():
            if resource.public_name(name) == key:
                return name
        return ""

    def target(self, resource: Resource, name: str, path: str) -> ModelPage:
        field = resource.relations.get(name)
        if field is None or field.relation is None or name in resource.hidden:
            raise disallowed(name, path)
        page = self.registry.relation(field.relation.mapper.class_)
        action = "list" if field.relation.uselist else "read"
        permission = f"{page.resource.key}.{action}"
        routes = [
            route
            for route in self.registry.routes
            if route.page is page and route.permission == permission
        ]
        if not routes or not (
            self.ctx.allows(permission)
            or any(route.public and route.surface == self.surface for route in routes)
        ):
            raise forbidden()
        return page

    async def expression(self, resource: Resource, key: str, op: str, path: str) -> Any:
        keys = key.split(".")
        if len(keys) > 6:
            raise invalid("Field path exceeds five relations", path)
        metadata = resource
        hops: list[Hop] = []
        for part in keys[:-1]:
            name = self.name(metadata, part)
            spec = metadata.relations.get(name)
            if (
                spec is None
                or spec.relation is None
                or spec.relation.uselist
                or name in metadata.hidden
            ):
                raise disallowed(key, path)
            target = self.target(metadata, name, path).resource
            hops.append(Hop(metadata, name, target))
            metadata = target
        column = self.name(metadata, keys[-1])
        full_name = ".".join([*(hop.name for hop in hops), column])
        if not column or full_name not in resource.allowed[op] or column in metadata.hidden:
            raise disallowed(key, path)
        expr: Any
        if self.public and column not in metadata.aliases:
            raise disallowed(key, path)
        if column in metadata.computed:
            expr = metadata.computed[column]
        elif column in metadata.columns and column in metadata.aliases:
            expr = metadata.columns[column].attribute
        else:
            raise disallowed(key, path)

        for hop in reversed(hops):
            spec = hop.resource.relations[hop.name]
            if spec.relation is None:
                raise disallowed(key, path)
            alias = aliased(hop.target.model)
            selectable = cast(Any, alias)._aliased_insp.selectable
            adapter = ClauseAdapter(selectable)
            clause: Any = getattr(expr, "__clause_element__", None)
            element: Any = clause() if clause else expr
            predicates = [
                local == adapter.traverse(remote)
                for local, remote in spec.relation.local_remote_pairs or ()
            ]
            scope = [
                cast(Any, adapter.traverse(condition))
                for condition in await hop.target.scope(self.ctx)
            ]
            expr = (
                select(cast(Any, adapter.traverse(element)))
                .select_from(alias)
                .where(
                    and_(*predicates, *scope),
                )
                .correlate(hop.resource.model)
                .scalar_subquery()
            )
        return expr
