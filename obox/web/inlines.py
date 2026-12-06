from collections.abc import Mapping
from dataclasses import dataclass

from starlette.datastructures import FormData

from obox.apps.registry import Registry
from obox.core.errors import RequestError, forbidden
from obox.db import Base
from obox.db.types import FieldName, field_name
from obox.resource.service import Records


@dataclass(frozen=True, slots=True)
class InlineRow:
    key: str
    text: str
    remove: bool = False


@dataclass(frozen=True, slots=True)
class Inline:
    name: str
    field: str
    owner: str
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
        permission = f"{self.records.resource.key}.{action}"
        return permission in self.permissions and self.records.ctx.allows(permission)

    def rows(self, form: FormData | None = None) -> list[InlineRow]:
        if form is None:
            rows = [
                InlineRow(key, getattr(child, self.field)) for key, child in self.children.items()
            ]
            return rows or ([InlineRow("", "")] if self.allows("create") else [])
        ids = form.getlist(f"{self.prefix}.id")
        texts = form.getlist(f"{self.prefix}.text")
        deleted = form.getlist(f"{self.prefix}.delete")
        identifiers = [value for value in ids if value]
        if (
            len(ids) != len(texts)
            or any(not isinstance(value, str) for value in [*ids, *texts, *deleted])
            or len(identifiers) != len(set(identifiers))
            or set(identifiers) - self.children.keys()
            or set(deleted) - set(identifiers)
        ):
            raise RequestError(422, "INVALID_INPUT", f"Invalid rows in {self.title}")
        return [
            InlineRow(str(key), str(text), key in deleted)
            for key, text in zip(ids, texts, strict=True)
        ]

    async def save(self, parent: Base, parent_key: str, form: FormData, action: str) -> None:
        submitted = (
            self.rows(form)
            if action != "delete"
            else [InlineRow(key, "", remove=True) for key in self.children]
        )
        for row in submitted:
            child = self.children.get(row.key)
            text = row.text.strip()
            if row.remove:
                operation = "delete"
            elif child is None and text:
                operation = "create"
            elif child is not None and row.text != getattr(child, self.field):
                operation = "update"
            else:
                continue
            if not self.allows(operation):
                raise forbidden()
            if operation != "delete" and not text:
                raise RequestError(
                    422, "INVALID_INPUT", f"Enter a value for each {self.title.lower()} row"
                )
            data = {self.field: text}
            if operation == "create":
                data[self.owner] = getattr(parent, parent_key)
            await self.records.persist(operation, data, child, by_name=True)


async def load_inlines(
    registry: Registry,
    records: Records,
    declarations: Mapping[str, FieldName],
    parent: Base | None,
    form: FormData | None = None,
    *,
    deleting: bool = False,
) -> list[Inline]:
    sections: list[Inline] = []
    for name, field in declarations.items():
        target, owner = registry.inline_target(records.resource, name, field)
        try:
            records.fields.target(records.resource, name, f"form.{name}")
        except RequestError as error:
            if (
                error.status != 403
                or deleting
                or (form and any(key.startswith(f"inline.{name}.") for key in form))
            ):
                raise
            continue
        children = {}
        if parent is not None:
            parent_id = getattr(parent, records.resource.pk.name)
            found = await records.related(records.resource, name, [parent])
            children = {
                str(getattr(child, target.pk.name)): child for child in found.get(parent_id, [])
            }
        sections.append(
            Inline(
                name,
                field_name(field),
                owner,
                Records(records.fields, target),
                children,
                registry.permissions,
            )
        )
    return sections
