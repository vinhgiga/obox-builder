from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, get_args, get_origin

import sqlalchemy as sa
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapper, RelationshipDirection

from obox.core.exceptions import BuilderValidationError, ImproperlyConfigured
from obox.db.fields import inspect_fields
from obox.forms import Form
from obox.resources import ModelResource


@dataclass(frozen=True)
class NestedRows:
    name: str
    model: type[Any]
    schema: type[BaseModel]
    key: str

    def values(self, obj: Any) -> list[dict[str, Any]]:
        return [
            {name: getattr(row, name) for name in self.schema.model_fields}
            for row in getattr(obj, self.name)
        ]

    def context(self, form: Form[Any], errors: Mapping[str, list[str]]) -> dict[str, Any]:
        bound = form[self.name]
        values = bound.value()
        if isinstance(values, str):
            try:
                values = json.loads(values)
            except json.JSONDecodeError:
                values = []

        def row_form(values: Any, index: int) -> Form[Any]:
            row: Form[Any] = Form(
                schema=self.schema, initial=values if isinstance(values, dict) else {}
            )
            for name, field in row.fields.items():
                field.attrs["data-row-value"] = name
                field.required = False
                if name == self.key:
                    field.kind = "hidden"
                row.errors[name] = errors.get(f"{self.name}.{index}.{name}", [])
            return row

        blank = row_form({}, -1)
        rows = (
            [row_form(value, index) for index, value in enumerate(values)]
            if isinstance(values, list)
            else []
        )
        return {
            "name": self.name,
            "label": bound.label,
            "errors": bound.errors,
            "rows": rows or [blank],
            "blank": blank,
        }

    async def save(self, session: AsyncSession, obj: Any, values: Sequence[BaseModel]) -> None:
        await session.refresh(obj, attribute_names=[self.name])
        existing = {getattr(row, self.key): row for row in getattr(obj, self.name)}
        rows = []
        for index, value in enumerate(values):
            key = getattr(value, self.key, None)
            if key is None:
                row = self.model()
            elif key in existing:
                row = existing.pop(key)
            else:
                raise BuilderValidationError(
                    {self.name: [f"Row {index + 1} is unavailable or appears more than once."]}
                )
            for name in self.schema.model_fields.keys() - {self.key}:
                setattr(row, name, getattr(value, name))
            rows.append(row)
        setattr(obj, self.name, rows)


def nested_fields(
    resource: ModelResource[Any], schema: type[BaseModel], *, creating: bool
) -> dict[str, NestedRows]:
    mapper: Mapper[Any] = sa.inspect(resource.model)
    nested = {}
    for name, field in schema.model_fields.items():
        if name in resource.writable:
            continue
        relation = mapper.relationships.get(name)
        if name in resource.readable and (relation is None or not relation.uselist):
            continue
        annotation = field.annotation
        args = get_args(annotation)
        if (
            relation is None
            or relation.direction is not RelationshipDirection.ONETOMANY
            or relation.collection_class not in (None, list)
            or not relation.uselist
            or relation.viewonly
            or not relation.cascade.delete_orphan
            or len(relation.mapper.primary_key) != 1
            or get_origin(annotation) is not list
            or len(args) != 1
            or not isinstance(args[0], type)
            or not issubclass(args[0], BaseModel)
        ):
            raise ImproperlyConfigured(f"{schema.__name__}.{name} is not a writable form field.")
        child = relation.mapper
        row_schema = args[0]
        key = child.get_property_by_column(child.primary_key[0]).key
        allowed = {
            spec.name
            for spec in inspect_fields(child.class_).values()
            if spec.exposed
            and not spec.readonly
            and not spec.column.foreign_keys
            and spec.name != key
            and not isinstance(spec.column.type, sa.JSON)
        }
        if not creating:
            allowed.add(key)
        if row_schema.model_fields.keys() - allowed or (
            not creating and key not in row_schema.model_fields
        ):
            raise ImproperlyConfigured(f"{row_schema.__name__} has invalid fields for {name}.")
        nested[name] = NestedRows(name, child.class_, row_schema, key)
    return nested
