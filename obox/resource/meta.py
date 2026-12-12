from __future__ import annotations

from collections.abc import Sequence
from copy import copy
from dataclasses import dataclass
from sys import modules
from types import SimpleNamespace
from typing import Any, ClassVar, cast, get_args, get_origin, get_type_hints

from pydantic import ConfigDict, create_model
from pydantic.alias_generators import to_camel
from sqlalchemy import Column, Table, inspect
from sqlalchemy.orm import InstrumentedAttribute, Mapped, Mapper, RelationshipProperty

from obox.core.callbacks import invoke
from obox.core.names import ResourceName
from obox.db import Base
from obox.db.attachments import AttachmentList
from obox.db.types import field_name
from obox.resource import ModelResource
from obox.resource.context import ResourceContext
from obox.schema import Schema
from obox.schema.registry import field_type_for


@dataclass(frozen=True, slots=True)
class Field:
    name: str
    attribute: InstrumentedAttribute[Any]
    python_type: Any
    column: Column[Any] | None = None
    relation: RelationshipProperty[Any] | None = None


def column_type(column: Column[Any]) -> Any:
    spec = field_type_for(column.type)
    if spec is not None:
        return spec.python_type
    try:
        return column.type.python_type
    except NotImplementedError:
        return Any


def nested_schema(annotation: Any) -> type[Schema] | None:
    if get_origin(annotation) is list:
        (child,) = get_args(annotation)
        if isinstance(child, type) and issubclass(child, Schema):
            return child
    return None


class Resource:
    def __init__(
        self,
        model: type[Base],
        config: type[ModelResource[Any]],
        identity: ResourceName,
        explicit: dict[str, type[Schema] | None],
        labels: dict[str, str],
    ) -> None:
        self.model = model
        self.config = config
        self.identity = identity
        self.key = key = identity.key
        self.labels = labels
        self.computed: dict[str, Any] = {}
        mapper = cast(Mapper[Any], inspect(model))
        self.hidden = frozenset(map(field_name, config.hidden))
        self.columns: dict[str, Field] = {}
        self.attachments: dict[str, AttachmentList] = {}
        self.table_name = (
            mapper.local_table.fullname if isinstance(mapper.local_table, Table) else key
        )
        for prop in mapper.column_attrs:
            column = prop.columns[0]
            if isinstance(column, Column):
                python_type = column_type(column)
                if isinstance(column.type, AttachmentList):
                    self.attachments[prop.key] = column.type
                if python_type in {dict, list}:
                    for parent in model.__mro__:
                        annotation = vars(parent).get("__annotations__", {}).get(prop.key)
                        if annotation is None:
                            continue
                        if isinstance(annotation, str):
                            placeholder = SimpleNamespace(__annotations__={prop.key: annotation})
                            module = vars(modules[parent.__module__])
                            annotation = get_type_hints(placeholder, module).get(prop.key)
                        if get_origin(annotation) is Mapped:
                            python_type = get_args(annotation)[0]
                        break
                self.columns[prop.key] = Field(
                    prop.key,
                    getattr(model, prop.key),
                    python_type,
                    column,
                )
        self.relations = {
            rel.key: Field(rel.key, getattr(model, rel.key), Any, relation=rel)
            for rel in mapper.relationships
        }
        self.foreign_relations: dict[str, str] = {}
        for name, field in self.relations.items():
            relation = field.relation
            if (
                relation is None
                or relation.uselist
                or relation.viewonly
                or relation.secondary is not None
            ):
                continue
            pairs = relation.local_remote_pairs or []
            if len(pairs) != 1:
                continue
            local, remote = pairs[0]
            foreign_keys = local.foreign_keys
            if remote in relation.mapper.primary_key and any(
                key.column is remote for key in foreign_keys
            ):
                self.foreign_relations[mapper.get_property_by_column(local).key] = name
        self.relation_names = set(map(field_name, config.relations))
        if self.relation_names - self.relations.keys() or self.relation_names & self.hidden:
            raise ValueError(f"{key}: invalid configured relations")
        unknown = self.hidden - self.columns.keys() - self.relations.keys()
        if unknown:
            raise ValueError(f"{key}: unknown hidden fields {sorted(unknown)}")
        if len(mapper.primary_key) != 1:
            raise ValueError(f"{key}: exactly one primary key is required")
        self.pk = self.columns[mapper.get_property_by_column(mapper.primary_key[0]).key]
        self.explicit = explicit
        for explicit_schema in self.explicit.values():
            if explicit_schema:
                self.relation_names.update(
                    explicit_schema.model_fields.keys() & self.relations.keys()
                )
        self.schemas = {
            op: self.build_schema(op, model_schema) for op, model_schema in self.explicit.items()
        }
        read = self.schemas["read"]
        self.set_aliases()
        history = list(map(field_name, config.history))
        readable_columns = {
            name
            for name, field in read.model_fields.items()
            if name in self.columns and not field.exclude and field.exclude_if is None
        }
        if len(set(history)) != len(history) or set(history) - readable_columns:
            raise ValueError(f"{key}: history requires distinct readable columns {history!r}")
        self.history = history
        scalar = {
            name
            for name, spec in self.columns.items()
            if (get_origin(spec.python_type) or spec.python_type) not in {dict, list, bytes}
        }
        self.defaults = {
            "filter": set(self.columns),
            "sort": scalar,
            "search": {name for name, spec in self.columns.items() if spec.python_type is str},
            "group": scalar,
        }
        self.allowed: dict[str, set[str]] = {
            op: default & self.aliases.keys()
            if (names := getattr(config, op)) is None
            else set(map(field_name, names))
            for op, default in self.defaults.items()
        }

    def set_aliases(self) -> None:
        read = self.schemas["read"]
        self.aliases = {
            name: spec.serialization_alias or spec.alias or name
            for name, spec in read.model_fields.items()
            if not spec.exclude
        }
        self.aliases.update(
            {name: info.alias or name for name, info in read.model_computed_fields.items()}
        )
        if len(set(self.aliases.values())) != len(self.aliases):
            raise ValueError(f"{self.key}: duplicate schema output aliases")

    def for_view(
        self, operation: str, schema: type[Schema] | None, labels: dict[str, str]
    ) -> Resource:
        bound = copy(self)
        bound.relation_names = self.relation_names.copy()
        bound.labels = self.labels | labels
        if schema:
            bound.explicit = {**self.explicit, operation: schema}
            bound.schemas = {**self.schemas, operation: self.build_schema(operation, schema)}
            bound.relation_names.update(schema.model_fields.keys() & self.relations.keys())
            if operation == "read":
                bound.set_aliases()
                visible = bound.aliases.keys() | bound.computed.keys() | bound.relation_names
                bound.allowed = {}
                for op, keys in self.allowed.items():
                    if getattr(self.config, op) is None:
                        keys = keys | self.defaults[op]
                    bound.allowed[op] = {key for key in keys if key.split(".")[0] in visible}
        return bound

    def inline_schema(self, name: str, schema: type[Schema]) -> type[Schema] | None:
        relation = self.relations[name].relation
        field = schema.model_fields.get(name)
        if (
            relation is None
            or relation.direction.name != "ONETOMANY"
            or relation.viewonly
            or field is None
        ):
            return None
        return nested_schema(field.annotation)

    def inlines(self, operation: str) -> dict[str, type[Schema]]:
        operations = ("create", "update") if operation == "delete" else (operation,)
        return {
            name: child
            for op in operations
            for name in self.schemas[op].model_fields
            if name in self.relation_names
            and (child := self.inline_schema(name, self.schemas[op])) is not None
        }

    def inline_owner(self, name: str, target: Resource) -> str:
        relation = self.relations[name].relation
        owner = next(
            (
                key
                for key, value in target.foreign_relations.items()
                if relation is not None and value == relation.back_populates
            ),
            "",
        )
        if not owner or owner not in target.schemas["create"].model_fields:
            raise ValueError(f"{self.key}: inline {name!r} needs a writable parent key")
        return owner

    def inline_fields(
        self, name: str, schema: type[Schema], target: Resource, operation: str
    ) -> list[str]:
        owner = self.inline_owner(name, target)
        fields = [field for field in schema.model_fields if field != target.pk.name]
        if operation == "delete":
            return [
                field
                for field in fields
                if field != owner and field in target.columns and field in target.aliases
            ]
        available = target.columns.keys() & target.schemas["create"].model_fields.keys()
        if operation != "create":
            available &= target.aliases.keys() & target.schemas["update"].model_fields.keys()
        if not fields or set(fields) - available or owner in fields:
            raise ValueError(f"{self.key}: inline {name!r} must declare writable child columns")
        return fields

    def build_schema(self, op: str, explicit: type[Schema] | None) -> type[Schema]:
        name = f"{self.model.__name__}{op.title()}"
        if explicit:
            conflicts = self.hidden & (
                explicit.model_fields.keys() | explicit.model_computed_fields.keys()
            )
            if conflicts:
                raise ValueError(f"{self.key}: hidden fields in schema {sorted(conflicts)}")
            if op != "read" and self.pk.name in explicit.model_fields:
                return type(
                    name,
                    (explicit,),
                    {
                        "__annotations__": {self.pk.name: ClassVar[Any]},
                        "model_config": ConfigDict(extra="forbid"),
                    },
                )
            return explicit

        configured_relations = set(map(field_name, self.config.relations))
        fields: dict[str, Any] = {}
        for attr, spec in self.columns.items():
            column = spec.column
            if column is None or attr in self.hidden or (op != "read" and column.primary_key):
                continue
            kind = (
                spec.python_type
                if not column.nullable or spec.python_type is Any
                else (spec.python_type | None)
            )
            optional = (
                self.foreign_relations.get(attr) in configured_relations
                or op == "update"
                or (
                    op == "create"
                    and (
                        column.nullable
                        or column.default is not None
                        or column.server_default is not None
                    )
                )
            )
            if op == "create" and attr in self.attachments:
                optional = self.attachments[attr].min_count == 0
            fields[attr] = (kind, None if optional else ...)
        if op != "read":
            for attr in configured_relations:
                rel = self.relations[attr].relation
                if rel is None or rel.viewonly:
                    continue
                primary_key = rel.mapper.primary_key[0]
                kind = column_type(primary_key) if isinstance(primary_key, Column) else Any
                fields[attr] = (list[kind] if rel.uselist else kind | None, None)
        return create_model(
            name,
            __base__=Schema,
            __config__=ConfigDict(
                alias_generator=to_camel,
                validate_by_alias=True,
                validate_by_name=False,
            ),
            **fields,
        )

    def public_name(self, field: str) -> str:
        return self.aliases.get(field, to_camel(field) if not self.explicit["read"] else field)

    async def scope(self, ctx: ResourceContext) -> tuple[Any, ...]:
        value = await invoke(self.config(ctx, self.model).scope)
        return tuple(cast(Sequence[Any], value)) if isinstance(value, (tuple, list)) else (value,)
