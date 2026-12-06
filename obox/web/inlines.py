import json
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import get_origin

from starlette.datastructures import FormData

from obox.core.errors import RequestError
from obox.db import Base
from obox.query.state import Json
from obox.resource.meta import Resource
from obox.resource.service import InlineChanges, Records
from obox.schema import Schema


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
        return self.name.replace("_", " ").capitalize()

    def allows(self, action: str) -> bool:
        permission = f"{self.target.key}.{action}"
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
            if isinstance(default, (str, int, float, Decimal)):
                values[name] = str(default).lower() if isinstance(default, bool) else str(default)
        return values

    def rows(self, form: FormData | None = None) -> list[InlineRow]:
        if form is None:
            rows = [
                InlineRow(key, self.display_values(child)) for key, child in self.children.items()
            ]
            return rows or ([InlineRow("", self.initial)] * 2 if self.allows("create") else [])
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

    def display_values(self, child: Base) -> Json:
        values = {name: getattr(child, name) for name in self.fields}
        for name, value in values.items():
            if isinstance(value, datetime):
                values[name] = value.isoformat()[:19]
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
                if (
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
        fields = records.resource.inline_fields(name, schema, target)
        sections.append(Inline(name, target, schema, fields, records, children, permissions))
    return sections
