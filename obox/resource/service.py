from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Load, aliased, undefer
from sqlalchemy.sql.util import ClauseAdapter

from obox.contrib.files.fields import ACCESS
from obox.contrib.files.service import attachment_ids, save_attachments
from obox.core.errors import RequestError, forbidden, not_found
from obox.core.i18n import gettext_noop
from obox.db import Base
from obox.query.compiler import Compiler, kind_of
from obox.query.fields import Fields
from obox.query.operators import database_value, predicate, value_as
from obox.query.state import Json, QueryState, disallowed, invalid, is_array, is_object
from obox.schema import Schema

from .meta import Resource

type FinishWrite = Callable[[Base], Awaitable[None]]
type PrepareWrite = Callable[
    [Records, str, Base | None], Awaitable[tuple[Base | None, FinishWrite | None]]
]


def project(data: Json, selection: dict[str, bool]) -> Json:
    include_only = any(selection.values())
    return {key: value for key, value in data.items() if selection.get(key, not include_only)}


@dataclass(frozen=True, slots=True)
class InlineChanges:
    keys: list[str]
    remove: set[str]


class Records:
    def __init__(
        self, fields: Fields, resource: Resource, prepare_write: PrepareWrite | None = None
    ):
        self.fields = fields
        self.ctx = fields.ctx
        self.resource = resource
        self.prepare_write = prepare_write

    async def get(self, item_id: Any, *, lock: bool = False) -> Base:
        resource = self.resource
        value = value_as(item_id, resource.pk.python_type, "id")
        statement = (
            select(resource.model)
            .options(undefer("*"))
            .where(
                resource.pk.attribute == value,
                *await resource.scope(self.ctx),
            )
        )
        if lock:
            statement = statement.with_for_update(of=resource.model).execution_options(
                populate_existing=True
            )
        item = await self.ctx.session.scalar(statement)
        if item is None:
            raise not_found()
        return item

    async def related(
        self, resource: Resource, name: str, parents: list[Base]
    ) -> dict[Any, list[Base]]:
        if not parents:
            return {}
        target = self.fields.target(resource, name, f"include.{name}")
        spec = resource.relations[name]
        rel = spec.relation
        assert rel is not None
        child = aliased(target.model)
        adapter = ClauseAdapter(cast(Any, child)._aliased_insp.selectable)
        scope = [
            cast(Any, adapter.traverse(condition)) for condition in await target.scope(self.ctx)
        ]
        keys = [getattr(parent, resource.pk.name) for parent in parents]
        pairs = (
            await self.ctx.session.execute(
                select(resource.pk.attribute, child)
                .options(Load(child).undefer("*"))
                .select_from(resource.model)
                .join(spec.attribute.of_type(child))
                .where(resource.pk.attribute.in_(keys), *scope)
                .order_by(getattr(child, target.pk.name)),
            )
        ).all()
        result: dict[Any, list[Base]] = defaultdict(list)
        for parent_id, item in pairs:
            result[parent_id].append(item)
        return result

    def namespace(self, resource: Resource, data: Json) -> SimpleNamespace:
        values: Json = {}
        for name, alias in resource.aliases.items():
            if alias not in data:
                continue
            value = data[alias]
            if value is not None and name in resource.relations:
                target = self.fields.target(resource, name, f"include.{alias}")
                value = (
                    [self.namespace(target, child) for child in value]
                    if is_array(value)
                    else self.namespace(target, value)
                )
            values[name] = value
        return SimpleNamespace(**values)

    async def serialize(
        self,
        resource: Resource,
        items: list[Base],
        selection: dict[str, bool] | None = None,
        include: Json | None = None,
        values: list[Json] | None = None,
        depth: int = 0,
    ) -> list[Json]:
        if depth > 5:
            raise invalid("Relation projection exceeds five levels", "include")
        include = include or {}
        for key in selection or {}:
            field = self.fields.name(resource, key)
            if field not in resource.aliases and (
                self.fields.public or field not in resource.computed
            ):
                raise disallowed(key, f"select.{key}")

        related_models: dict[str, list[Any]] = {}
        related_outputs: dict[str, list[Any]] = {}
        requested: dict[str, Any] = {
            name: True
            for name in resource.schemas["read"].model_fields
            if name in resource.relations
        }
        for key, spec in include.items():
            name = self.fields.name(resource, key)
            if name not in resource.relation_names or (
                self.fields.public and name not in resource.schemas["read"].model_fields
            ):
                raise disallowed(key, f"include.{key}")
            if spec is not False:
                requested[name] = spec
        for name, spec in requested.items():
            if spec is True:
                rules: Json = {}
            elif is_object(spec) and not spec.keys() - {"select", "include"}:
                rules = spec
                for key in rules:
                    if not isinstance(rules[key], dict):
                        raise invalid("Expected a projection object", f"include.{name}.{key}")
                if any(type(flag) is not bool for flag in rules.get("select", {}).values()):
                    raise invalid("Expected boolean field flags", f"include.{name}.select")
            else:
                raise invalid("Expected true or a nested projection", f"include.{name}")
            target = self.fields.target(resource, name, f"include.{name}")
            relation = resource.relations[name].relation
            assert relation is not None
            grouped = await self.related(resource, name, items)
            flat = [child for children in grouped.values() for child in children]
            explicit_field = name in resource.schemas["read"].model_fields
            nested = await self.serialize(
                target,
                flat,
                None if explicit_field else rules.get("select"),
                rules.get("include"),
                depth=depth + 1,
            )
            if explicit_field:
                for key in rules.get("select", {}):
                    if key not in target.aliases.values():
                        raise disallowed(key, f"include.{name}.select.{key}")
            mapped: dict[Any, list[Json]] = {}
            index = 0
            for parent, children in grouped.items():
                mapped[parent] = nested[index : index + len(children)]
                index += len(children)

            multiple = bool(relation.uselist)

            def shaped(
                source: dict[Any, list[Any]], parent_key: Any, *, multiple: bool = multiple
            ) -> Any:
                result = source.get(parent_key, [])
                return result if multiple else next(iter(result), None)

            related_outputs[name] = [
                shaped(mapped, getattr(item, resource.pk.name)) for item in items
            ]
            if explicit_field:
                sanitized = {
                    key: [self.namespace(target, child) for child in children]
                    for key, children in mapped.items()
                }
                related_models[name] = [
                    shaped(sanitized, getattr(item, resource.pk.name)) for item in items
                ]

        model = resource.schemas["read"]
        result: list[Json] = []
        for index, item in enumerate(items):
            if related_models:
                attrs = {name: columns[index] for name, columns in related_models.items()}
                attrs.update(
                    {
                        name: getattr(item, name)
                        for name in model.model_fields
                        if name not in attrs and hasattr(item, name)
                    }
                )
                subject = SimpleNamespace(**attrs)
            else:
                subject = item
            body = model.model_validate(subject, from_attributes=True, by_name=True).model_dump(
                mode="json",
                by_alias=True,
            )
            if values:
                body.update(
                    {
                        resource.public_name(name): value
                        for name, value in values[index].items()
                        if not self.fields.public or name in resource.aliases
                    }
                )
            if selection is not None:
                body = project(body, selection)
            for name, output in related_outputs.items():
                key = resource.public_name(name)
                if name in model.model_fields:
                    projection = include.get(key)
                    selected = projection.get("select") if is_object(projection) else None
                    if key in body and is_object(selected):
                        if is_array(body[key]):
                            body[key] = [project(child, selected) for child in body[key]]
                        elif is_object(body[key]):
                            body[key] = project(body[key], selected)
                    continue
                if (include and key in include) or selection is None or selection.get(key, False):
                    body[key] = output[index]
            result.append(body)
        return result

    async def query(
        self,
        state: QueryState,
        *,
        grid: bool = False,
        group_path: Json | None = None,
        base_where: Json | None = None,
    ) -> tuple[Json, list[Base], bool]:
        resource = self.resource
        dialect = self.ctx.session.get_bind().dialect.name
        if grid and state.by is not None and len(state.by) > 3:
            raise invalid("The grid supports up to three grouping dimensions", "by")
        compiler = Compiler(self.fields, resource, dialect, depth=4 if grid else 5)
        criteria = await compiler.conditions_for(state)
        if base_where:
            criteria.append(await compiler.where(resource, base_where))
        for name, value in (group_path or {}).items():
            path = f"group_path.{name}"
            expr = await self.fields.expression(resource, name, "group", path)
            kind = kind_of(expr)
            value = value_as(value, kind, path)
            criteria.append(predicate(expr, kind, {"equals": value}, path, dialect))
        meta: Json = {"skip": state.skip, "take": state.take}
        if state.by is not None:
            stmt, keys = await compiler.group(state, criteria, extra_row=grid)
            data: list[Json] = []
            rows = (await self.ctx.session.execute(stmt)).all()
            page_rows = rows[: state.take]
            has_offsets = grid and bool(state.by)
            if has_offsets:
                meta["row_offsets"] = [int(row[-1]) for row in page_rows]
            for row in page_rows:
                group: Json = {}
                for key, value in zip(keys, row[:-1] if has_offsets else row, strict=True):
                    if key.startswith("_") and "." in key:
                        operator, attr = key.split(".", 1)
                        group.setdefault(operator, {})[attr] = value
                    else:
                        group[key] = value
                data.append(group)
            return {"data": data, "meta": meta}, [], len(rows) > state.take
        stmt, keys = await compiler.listing(state, criteria, extra_row=grid)
        rows = (await self.ctx.session.execute(stmt)).all()
        items = [row[0] for row in rows[: state.take]]
        values = [dict(zip(keys, row[1:], strict=True)) for row in rows[: state.take]]
        data = await self.serialize(resource, items, state.select, state.include, values)
        if state.with_total:
            meta["total"] = (
                await self.ctx.session.scalar(
                    select(func.count()).select_from(resource.model).where(*criteria),
                )
            ) or 0
        return {"data": data, "meta": meta}, items, len(rows) > state.take

    async def resolve(self, name: str, value: Any, *, require_public_id: bool = True) -> Any:
        field = self.resource.relations[name]
        rel = field.relation
        assert rel is not None
        if rel.viewonly:
            raise RequestError(422, "INVALID_INPUT", "Relation is read-only", name)
        if not rel.uselist and value is None:
            return None
        if rel.uselist and not is_array(value):
            raise RequestError(422, "INVALID_INPUT", "Expected a list of IDs", name)
        target = self.fields.target(self.resource, name, name)
        if require_public_id and target.pk.name not in target.aliases:
            raise forbidden()
        values = value if rel.uselist else [value]
        ids = [value_as(item, target.pk.python_type, name) for item in values]
        if len(set(ids)) != len(ids) or None in ids:
            raise RequestError(422, "INVALID_INPUT", "Invalid or duplicate relation ID", name)
        objects = (
            await self.ctx.session.scalars(
                select(target.model).where(
                    target.pk.attribute.in_(ids),
                    *await target.scope(self.ctx),
                )
            )
        ).all()
        indexed = {getattr(item, target.pk.name): item for item in objects}
        if missing := set(ids) - indexed.keys():
            raise RequestError(
                422, "INVALID_INPUT", f"Unknown relation IDs: {sorted(map(str, missing))}", name
            )
        return [indexed[key] for key in ids] if rel.uselist else indexed[ids[0]]

    async def inline_members(
        self, name: str, parent: Base | None
    ) -> tuple[Resource, dict[str, Base]]:
        resource = self.resource
        target = self.fields.target(resource, name, name)
        if parent is None:
            return target, {}
        key = getattr(parent, resource.pk.name)
        rows = (await self.related(resource, name, [parent])).get(key, [])
        return target, {str(getattr(row, target.pk.name)): row for row in rows}

    async def save_inline(
        self,
        name: str,
        parent: Base,
        rows: list[Schema],
        changes: InlineChanges | None,
        *,
        creating: bool = False,
    ) -> None:
        resource = self.resource
        target, existing = await self.inline_members(name, None if creating else parent)
        child = Records(self.fields, target, self.prepare_write)
        keys = (
            changes.keys
            if changes is not None
            else [
                str(key) if (key := getattr(row, target.pk.name, None)) is not None else ""
                for row in rows
            ]
        )
        selected = {key for key in keys if key}
        removed = set(existing) - selected if changes is None else changes.remove
        if (
            len(keys) != len(rows)
            or len(selected) != sum(bool(key) for key in keys)
            or (selected | removed) - existing.keys()
            or removed & selected
        ):
            raise RequestError(422, "INVALID_INPUT", f"Invalid rows in {name}", name)
        owner = resource.inline_owner(name, target)
        for key, row in zip(keys, rows, strict=True):
            current = existing.get(key)
            data = {
                field: getattr(row, field)
                for field in row.model_fields_set
                if field != target.pk.name
            }
            if current is None:
                self.fields.target(resource, name, name, action="create")
                data[owner] = getattr(parent, resource.pk.name)
                await child.persist("create", data, by_name=True, inline_parent_key=owner)
            elif any(getattr(current, field) != value for field, value in data.items()):
                self.fields.target(resource, name, name, action="update")
                await child.persist("update", data, current, by_name=True)
        if removed:
            self.fields.target(resource, name, name, action="delete")
            for key, current in existing.items():
                if key in removed:
                    await child.persist("delete", item=current)

    async def persist(
        self,
        op: str,
        raw: object = None,
        item: Base | None = None,
        *,
        by_name: bool | None = None,
        inline_changes: dict[str, InlineChanges] | None = None,
        inline_parent_key: str | None = None,
    ) -> Base:
        resource = self.resource
        if resource.history and self.prepare_write is None:
            raise RuntimeError("History tracking requires a request origin")
        if (
            item is not None
            and resource.attachments
            and self.ctx.session.get_bind().dialect.name == "postgresql"
        ):
            item = await self.get(getattr(item, resource.pk.name), lock=True)
        finish = None
        if self.prepare_write is not None:
            item, finish = await self.prepare_write(self, op, item)
        inline_schemas = resource.inlines(op)
        nested: dict[str, list[Schema]] = {}
        attachments: dict[str, list[UUID]] = {}
        validated: Schema | None = None
        record_id = str(getattr(item, resource.pk.name)) if item is not None else ""
        if op == "delete":
            assert item is not None
            attachments = {name: [] for name in resource.attachments}
            for name in inline_schemas:
                await self.save_inline(name, item, [], None)
            await self.ctx.session.delete(item)
        else:
            schema = resource.schemas[op]
            try:
                validated = schema.model_validate(raw, by_name=by_name)
            except ValidationError as error:
                first = error.errors()[0]
                message = (
                    gettext_noop("Field required") if first["type"] == "missing" else first["msg"]
                )
                raise RequestError(
                    422, "INVALID_INPUT", message, ".".join(map(str, first["loc"]))
                ) from error
            supplied = validated.model_fields_set
            for name, rule in resource.attachments.items():
                if name in resource.hidden or name not in schema.model_fields:
                    continue
                value = getattr(validated, name)
                if name in supplied or (op == "create" and value):
                    if not self.ctx.allows(ACCESS):
                        raise forbidden()
                    attachments[name] = attachment_ids(
                        value,
                        rule,
                        name if by_name else resource.public_name(name),
                    )
                elif op == "create" and rule.min_count:
                    raise RequestError(422, "INVALID_INPUT", "Attach at least one file", name)
            for foreign, relation in resource.foreign_relations.items():
                if foreign in supplied and relation in supplied:
                    raise RequestError(
                        422,
                        "INVALID_INPUT",
                        f"Choose either {foreign} or {relation}",
                        relation,
                    )
            if item is None:
                item = resource.model()
            for name in schema.model_fields:
                if name in resource.attachments:
                    if name in attachments:
                        setattr(item, name, attachments[name])
                    continue
                if name not in supplied and (op == "update" or resource.explicit[op] is None):
                    continue
                if name == resource.pk.name or name in resource.hidden:
                    continue
                value = getattr(validated, name)
                if name in inline_schemas:
                    if name in supplied:
                        nested[name] = value
                    continue
                if name in resource.foreign_relations and value is not None:
                    await self.resolve(
                        resource.foreign_relations[name],
                        value,
                        require_public_id=name != inline_parent_key,
                    )
                if name in resource.relations:
                    value = await self.resolve(name, value)
                    if op == "update":
                        await self.ctx.session.refresh(item, attribute_names=[name])
                if name in resource.columns:
                    column = resource.columns[name].column
                    value = database_value(value, column.type) if column is not None else value
                    setattr(item, name, value)
                elif name in resource.relations:
                    setattr(item, name, value)
        assert item is not None
        try:
            if validated is None:
                await self.ctx.session.flush()
            else:
                await resource.config(self.ctx, resource.model).save_model(
                    item, validated, operation="create" if op == "create" else "update"
                )
        except IntegrityError as error:
            raise RequestError(409, "CONFLICT", "Record violates a database constraint") from error
        if attachments:
            await save_attachments(
                self.ctx,
                resource,
                record_id or str(getattr(item, resource.pk.name)),
                attachments,
                operation=op,
            )
        for name, rows in nested.items():
            await self.save_inline(
                name, item, rows, (inline_changes or {}).get(name), creating=op == "create"
            )
        if op != "delete":
            deferred = inspect(item).unloaded & resource.columns.keys()
            if deferred:
                await self.ctx.session.refresh(item, attribute_names=sorted(deferred))
        if finish is not None:
            await finish(item)
        return item
