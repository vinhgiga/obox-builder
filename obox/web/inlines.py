import json
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import get_origin

from starlette.datastructures import FormData

from obox.core.errors import RequestError
from obox.db import Base
from obox.query.state import Json, is_array, is_object
from obox.resource.meta import Resource
from obox.resource.service import InlineChanges, Records
from obox.schema import Schema

from .grid import field_kind, field_label
from .render import label


@dataclass(frozen=True, slots=True)
class InlineRow:
    key: str
    values: Json
    remove: bool = False


@dataclass(frozen=True, slots=True)
class Inline:
    name: str
    target: Resource
    schema: type[Schema]
    fields: list[str]
    records: Records
    children: dict[str, Base]
    permissions: frozenset[str]

    @property
    def prefix(self) -> str:
        return f"inline.{self.name}"

    @property
    def title(self) -> str:
        return field_label(self.records.resource, self.name)

    @property
    def labels(self) -> dict[str, str]:
        return {name: self.schema.model_fields[name].title or label(name) for name in self.fields}

    @property
    def kinds(self) -> dict[str, type[object]]:
        return {name: field_kind(self.target, name) for name in self.fields}

    def allows(self, action: str) -> bool:
        permission = self.target.identity.permission(action)
        return permission in self.permissions and self.records.ctx.allows(permission)

    def input_kind(self, name: str) -> str:
        return {
            int: "number",
            float: "number",
            Decimal: "number",
            datetime: "datetime-local",
            date: "date",
            bool: "boolean",
        }.get(self.target.columns[name].python_type, "text")

    @property
    def initial(self) -> dict[str, str]:
        values: dict[str, str] = {}
        for name in self.fields:
            default = self.schema.model_fields[name].default
            if isinstance(default, datetime):
                values[name] = default.isoformat()[:19]
            elif isinstance(default, date):
                values[name] = default.isoformat()
            elif isinstance(default, (str, int, float, Decimal)):
                values[name] = str(default).lower() if isinstance(default, bool) else str(default)
        return values

    def rows(self, form: FormData | None = None, *, read_only: bool = False) -> list[InlineRow]:
        if form is None:
            rows = [
                InlineRow(key, self.display_values(child, read_only=read_only))
                for key, child in self.children.items()
            ]
            if not rows and not read_only and self.allows("create"):
                return [InlineRow("", self.initial)] * 2
            return rows
        ids = form.getlist(f"{self.prefix}.id")
        columns = {name: form.getlist(f"{self.prefix}.{name}") for name in self.fields}
        deleted = form.getlist(f"{self.prefix}.delete")
        if (
            any(len(values) != len(ids) for values in columns.values())
            or any(
                not isinstance(value, str)
                for value in [*ids, *deleted, *(x for values in columns.values() for x in values)]
            )
            or set(deleted) - set(ids)
        ):
            raise RequestError(422, "INVALID_INPUT", f"Invalid rows in {self.title}")
        return [
            InlineRow(
                str(key), {name: values[index] for name, values in columns.items()}, key in deleted
            )
            for index, key in enumerate(ids)
        ]

    def display_values(self, child: Base, *, read_only: bool) -> Json:
        values = {name: getattr(child, name) for name in self.fields}
        for name, value in values.items():
            if isinstance(value, datetime) and not read_only:
                values[name] = value.isoformat()[:19]
            elif name in self.target.attachments and is_array(value):
                values[name] = json.dumps(list(map(str, value)))
            elif isinstance(value, (list, dict)):
                values[name] = json.dumps(value, ensure_ascii=False)
        return values

    def input(self, form: FormData) -> tuple[list[Json], InlineChanges]:
        data: list[Json] = []
        keys: list[str] = []
        removed: set[str] = set()
        initial = self.initial
        for row in self.rows(form):
            if row.remove:
                if not row.key or row.key in removed:
                    raise RequestError(422, "INVALID_INPUT", f"Invalid rows in {self.title}")
                removed.add(row.key)
                continue
            values = row.values.copy()
            if not row.key and all(
                str(value).strip() == initial.get(name, "").strip()
                for name, value in values.items()
            ):
                continue
            for name, value in list(values.items()):
                field = self.target.columns[name]
                if value == "" and name in self.target.attachments:
                    if row.key:
                        values[name] = []
                    else:
                        del values[name]
                elif (
                    value == ""
                    and field.column is not None
                    and field.column.nullable
                    and field.python_type is not str
                ):
                    values[name] = None
                elif (get_origin(field.python_type) or field.python_type) in (list, dict):
                    with suppress(ValueError):
                        values[name] = json.loads(value)
            if row.key and self.target.pk.name in self.schema.model_fields:
                values[self.target.pk.name] = row.key
            data.append(values)
            keys.append(row.key)
        return data, InlineChanges(keys, removed)


def read_inline_tables(
    records: Records, record: Json
) -> tuple[list[tuple[str, dict[str, str], list[Json]]], list[dict[str, type[object]]]]:
    resource = records.resource
    tables: list[tuple[str, dict[str, str], list[Json]]] = []
    kinds: list[dict[str, type[object]]] = []
    for name, schema in resource.inlines("read").items():
        alias = resource.public_name(name)
        rows = record.get(alias)
        if not is_array(rows) or not all(is_object(row) for row in rows):
            continue
        record.pop(alias)
        aliases = {
            field: spec.serialization_alias or spec.alias or field
            for field, spec in schema.model_fields.items()
            if not spec.exclude
        }
        labels = {
            key: schema.model_fields[field].title or label(field) for field, key in aliases.items()
        }
        if rows:
            keys = dict.fromkeys(key for row in rows for key in row)
            labels = {key: labels.get(key, label(key)) for key in keys}
        target = records.fields.target(resource, name, f"include.{name}")
        if len(labels) > 1:
            labels.pop(aliases.get(target.pk.name, target.pk.name), None)
        if labels:
            tables.append((field_label(resource, name), labels, rows))
            kinds.append(
                {key: field_kind(target, field) for field, key in aliases.items() if key in labels}
            )
    return tables, kinds


async def load_inlines(
    records: Records,
    operation: str,
    parent: Base | None,
    permissions: frozenset[str],
    form: FormData | None = None,
) -> list[Inline]:
    sections: list[Inline] = []
    for name, schema in records.resource.inlines(operation).items():
        try:
            target, children = await records.inline_members(name, parent)
        except RequestError as error:
            if (
                error.status != 403
                or operation == "delete"
                or (form and any(key.startswith(f"inline.{name}.") for key in form))
            ):
                raise
            continue
        fields = records.resource.inline_fields(name, schema, target, operation)
        if fields:
            sections.append(Inline(name, target, schema, fields, records, children, permissions))
    return sections
