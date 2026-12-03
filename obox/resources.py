"""Shared SQLAlchemy resource operations for HTML and REST adapters."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from copy import copy
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from typing import TYPE_CHECKING, Any, Generic, Literal, ParamSpec, TypeVar, cast
from uuid import UUID

import sqlalchemy as sa
from pydantic import BaseModel, Field, TypeAdapter, ValidationError, create_model
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, Mapper, selectinload, undefer
from sqlalchemy.sql.elements import ColumnElement

from obox.core.async_utils import invoke
from obox.core.exceptions import (
    BuilderValidationError,
    ImproperlyConfigured,
    NotFound,
    PermissionDenied,
    ResourceConflict,
)
from obox.core.pagination import ListResult, Page, Paginator
from obox.core.principal import ANONYMOUS, Identity
from obox.db.fields import inspect_fields, model_value, normalize, schema
from obox.db.filters import FilterGroup
from obox.db.query import CollectionQuery, collection_fields, group_query, scope_query
from obox.db.text import enable_casefold
from obox.db.transaction import on_commit, savepoint_scope

if TYPE_CHECKING:
    from sqlalchemy.orm import InstanceState

ModelT = TypeVar("ModelT")
P = ParamSpec("P")
WriteAction = Literal["create", "update", "delete"]


@dataclass(frozen=True)
class _ResourceView:
    resource: type[ModelResource[Any]]


@dataclass(frozen=True)
class _ResourceApi:
    resource: type[ModelResource[Any]]


class ModelResource(Generic[ModelT]):
    """Declare fields, visibility and write rules once for both adapters."""

    name: str | None = None
    model: type[ModelT]
    schema: type[BaseModel] | None = None
    _request_schema: type[BaseModel] | None = None
    load_options: Sequence[Any] = ()
    retrieve_load_options: Sequence[Any] = ()
    page_size: int | None = None
    lookup_field: str | None = None
    fields: Sequence[str] | None = None
    readonly_fields: Sequence[str] = ()
    ordering: Sequence[str | ColumnElement[Any] | InstrumentedAttribute[Any]] = ()
    search_fields: Sequence[str] | None = None
    ordering_fields: Sequence[str] | None = None
    filter_fields: Sequence[str] | None = None
    group_fields: Sequence[str] | None = None

    @classmethod
    def as_view(cls) -> _ResourceView:
        """Declare the default HTML views for this resource."""
        return _ResourceView(cls)

    @classmethod
    def as_api(cls) -> _ResourceApi:
        """Declare the default REST endpoints for this resource."""
        return _ResourceApi(cls)

    def __init__(
        self,
        session: AsyncSession | None = None,
        principal: Identity = ANONYMOUS,
    ) -> None:
        self.session, self.principal = session, principal
        if not isinstance(getattr(self, "model", None), type):
            raise ImproperlyConfigured("Define a mapped model on the ModelResource.")
        self.specs = inspect_fields(self.model)
        mapper = cast("Mapper[ModelT]", sa.inspect(self.model))
        self.pk = mapper.primary_key[0]
        self.pk_name = mapper.get_property_by_column(self.pk).key
        if self.pk_name not in self.specs or self.specs[
            self.pk_name
        ].column.type.python_type not in (int, str, UUID):
            raise ImproperlyConfigured("Resources require an int, str or UUID primary key.")
        if self.lookup_field is not None and self.lookup_field not in self.specs:
            raise ImproperlyConfigured("Choose a mapped lookup field.")
        if self.page_size is not None and (type(self.page_size) is not int or self.page_size < 1):
            raise ImproperlyConfigured("Choose a positive page size.")
        exposed = {name: field for name, field in self.specs.items() if field.exposed}
        definition = self.schema
        if definition is not None and (
            not isinstance(definition, type) or not issubclass(definition, BaseModel)
        ):
            raise ImproperlyConfigured("ModelResource.schema must be a Pydantic model.")
        if hasattr(self, "write_schema"):
            raise ImproperlyConfigured("Use ModelResource.schema in place of write_schema.")
        fields = normalize(self.fields, self.model, exposed) if self.fields is not None else exposed
        if definition is not None:
            self.readable = normalize(definition.model_fields, self.model, dict.fromkeys(fields))
        elif self.fields is not None:
            self.readable = tuple(fields)
        else:
            self.readable = tuple(
                name for name, spec in exposed.items() if not isinstance(spec.column.type, sa.JSON)
            )
        readable = {name: self.specs[name] for name in self.readable}
        self.query_fields = {
            operation: collection_fields(self.model, readable, configured, operation)
            for operation, configured in (
                ("search", self.search_fields),
                ("ordering", self.ordering_fields),
                ("filter", self.filter_fields),
                ("group", self.group_fields),
            )
        }
        readonly = normalize(self.readonly_fields, self.model, exposed)
        self.writable = tuple(
            name for name in self.readable if not self.specs[name].readonly and name not in readonly
        )
        if definition is None:
            self.input_schema = schema(f"{self.model.__name__}Write", self.specs, self.writable)
        else:
            optional: dict[str, Any] = {
                name: (
                    field_info.rebuild_annotation(),
                    Field(default=None, validate_default=False),
                )
                for name, field_info in definition.model_fields.items()
                if name not in self.writable and field_info.is_required()
            }
            self.input_schema = (
                create_model(f"{definition.__name__}Write", __base__=definition, **optional)
                if optional
                else definition
            )
        if (
            isinstance(self.ordering, str)
            or not isinstance(self.ordering, Sequence)
            or not all(
                isinstance(term, (str, ColumnElement, InstrumentedAttribute))
                for term in self.ordering
            )
        ):
            raise ImproperlyConfigured("Ordering must be a sequence of fields or SQL expressions.")
        normalize(
            (term.removeprefix("-") for term in self.ordering if isinstance(term, str)),
            self.model,
            exposed,
        )

    def bind(self, session: AsyncSession, principal: Identity) -> ModelResource[ModelT]:
        bound = copy(self)
        bound.session, bound.principal = session, principal
        return bound

    def _session(self) -> AsyncSession:
        if self.session is None:
            raise ImproperlyConfigured("Bind the ModelResource to an active session.")
        return self.session

    def get_queryset(self) -> sa.Select[tuple[ModelT]]:
        return sa.select(self.model)

    @property
    def lookup_name(self) -> str:
        return self.lookup_field or self.pk_name

    def _query(self) -> Any:
        return scope_query(self.get_queryset(), self.model)

    async def check_permission(self, action: str, obj: ModelT | None = None) -> None:
        if action in {"create", "update", "delete"}:
            await self._authorize(cast(WriteAction, action), obj, self.principal)

    async def get_object(
        self,
        lookup: Any,
        *,
        action: str | None = "retrieve",
        for_update: bool = False,
        lookup_field: str | None = None,
    ) -> ModelT:
        query = self._query()
        field = lookup_field or self.lookup_name
        if field not in self.specs:
            raise ImproperlyConfigured("Choose a mapped lookup field.")
        column = getattr(self.model, field)
        try:
            key = TypeAdapter(self.specs[field].annotation).validate_python(lookup)
        except (TypeError, ValueError) as exc:
            raise NotFound("Record is unavailable.") from exc
        query = query.where(column == key)
        if action == "retrieve" and self.retrieve_load_options:
            query = query.options(*self.retrieve_load_options)
        if for_update:
            query = query.with_for_update(of=self.model).execution_options(populate_existing=True)
        obj = (await self._session().scalars(self.load_fields(query))).unique().one_or_none()
        if obj is None:
            raise NotFound("Record is unavailable.")
        if action is not None:
            await self.check_permission(action, obj)
        return cast(ModelT, obj)

    async def _write_object(self, obj: ModelT, action: str) -> ModelT:
        state = cast("InstanceState[ModelT]", sa.inspect(obj))
        if state.identity is None:
            raise NotFound("Record is unavailable.")
        return await self.get_object(
            state.identity[0], action=action, for_update=True, lookup_field=self.pk_name
        )

    async def reload(self, obj: ModelT) -> ModelT:
        state = cast("InstanceState[ModelT]", sa.inspect(obj))
        if state.identity is None:
            return obj
        query = (
            self._query()
            .where(self.pk == state.identity[0])
            .execution_options(populate_existing=True)
        )
        found = (await self._session().scalars(self.load_fields(query))).unique().one_or_none()
        if found is None:
            raise NotFound("Record is unavailable.")
        return cast(ModelT, found)

    async def ensure_loaded(self, obj: ModelT, fields: Sequence[str]) -> None:
        state = cast("InstanceState[ModelT]", sa.inspect(obj))
        missing = state.unloaded.intersection(fields)
        relations = missing.intersection(state.mapper.relationships.keys()) - self.specs.keys()
        if relations:
            # Newly flushed instances have not received the resource's eager loaders yet.
            await self.reload(obj)
            missing = state.unloaded.intersection(fields)
            if missing & relations:
                raise ImproperlyConfigured("Eagerly load the declared API relationships.")
        if missing:
            await self._session().refresh(obj, attribute_names=list(missing))

    def collection(
        self,
        params: Mapping[str, str],
        *,
        default_filter: FilterGroup | None = None,
        zone: tzinfo = UTC,
    ) -> CollectionQuery:
        return CollectionQuery.parse(
            self.model,
            params,
            allowed=self.query_fields,
            specs=self.specs,
            default_filter=default_filter,
            zone=zone,
        )

    async def list(
        self,
        *,
        collection: CollectionQuery | None = None,
        limit: int | None = None,
        offset: int = 0,
        include_total: bool = False,
    ) -> ListResult[ModelT]:
        if (
            type(offset) is not int
            or offset < 0
            or (limit is not None and (type(limit) is not int or limit < 1))
        ):
            raise ValueError("Use a positive limit and nonnegative offset.")
        query = await self._list_query(collection)
        session = self._session()
        total = await Paginator.count(session, query, key=self.pk) if include_total else None
        rows = await Paginator.rows(
            session, query, key=self.pk, offset=offset, limit=limit + 1 if limit else None
        )
        return ListResult(
            rows[:limit], offset, limit, limit is not None and len(rows) > limit, total
        )

    async def paginate(
        self,
        number: int = 1,
        *,
        page_size: int | None = None,
        collection: CollectionQuery | None = None,
    ) -> Page[ModelT]:
        if type(number) is not int or number < 1:
            raise NotFound("Invalid page.")
        size = self.page_size if page_size is None else page_size
        if size is not None and (type(size) is not int or size < 1):
            raise ImproperlyConfigured("Choose a positive page size.")
        return await Paginator.paginate(
            self._session(), await self._list_query(collection), number, key=self.pk, page_size=size
        )

    async def _list_query(
        self, collection: CollectionQuery | None = None
    ) -> sa.Select[tuple[ModelT]]:
        await self.check_permission("list")
        query = self._query()
        if not query._order_by_clauses:
            query = query.order_by(*self.get_ordering())
        if collection is not None:
            if collection.search or collection.predicate is not None:
                await enable_casefold(self._session())
            query = collection.apply(query, self.model, self.query_fields["search"])
        return cast("sa.Select[tuple[ModelT]]", self.load_fields(query.order_by(self.pk.asc())))

    async def groups(
        self, collection: CollectionQuery, *, limit: int, offset: int, include_total: bool
    ) -> ListResult[Sequence[Any]]:
        query = await self._list_query(collection=collection)
        stmt = group_query(query, self.pk, self.model, collection.group)
        session = self._session()
        rows = (await session.execute(stmt.offset(offset).limit(limit + 1))).all()
        total = await Paginator.count(session, stmt) if include_total else None
        return ListResult(
            [tuple(row) for row in rows[:limit]], offset, limit, len(rows) > limit, total
        )

    async def group_counts(
        self, collection: CollectionQuery, page: Page[ModelT]
    ) -> dict[tuple[Any, ...], int]:
        counts: dict[tuple[Any, ...], int] = {}
        if not collection.group or not page.items:
            return counts
        query = await self._list_query(collection=collection)
        for depth in range(1, len(collection.group) + 1):
            terms = collection.group[:depth]
            names = [term["field"] for term in terms]
            columns = [getattr(self.model, name) for name in names]
            keys = {tuple(getattr(obj, name) for name in names) for obj in page.items}
            stmt = group_query(query, self.pk, self.model, terms).where(
                sa.or_(
                    *(
                        sa.and_(
                            *(column == value for column, value in zip(columns, key, strict=True))
                        )
                        for key in keys
                    )
                )
            )
            for *key, count in await self._session().execute(stmt):
                counts[tuple(key)] = count
        return counts

    @asynccontextmanager
    async def _write(self) -> AsyncIterator[None]:
        try:
            async with savepoint_scope(self._session()):
                yield
        except IntegrityError as exc:
            raise ResourceConflict(
                "The transaction conflicts with current database state."
            ) from exc

    async def create(self, data: Mapping[str, Any] | BaseModel) -> ModelT:
        await self.check_permission("create")
        values = await self._validate(data)
        async with self._write():
            return await self.perform_create(values)

    async def update(self, obj: ModelT, data: Mapping[str, Any] | BaseModel) -> ModelT:
        obj = await self._write_object(obj, "update")
        values = await self._validate(data, obj)
        async with self._write():
            return await self.perform_update(obj, values)

    async def destroy(self, obj: ModelT) -> None:
        obj = await self._write_object(obj, "delete")
        async with self._write():
            await self.perform_destroy(obj)

    async def perform_create(self, data: dict[str, Any]) -> ModelT:
        return await self._persist(data)

    async def perform_update(self, obj: ModelT, data: dict[str, Any]) -> ModelT:
        return await self._persist(data, obj)

    async def perform_destroy(self, obj: ModelT) -> None:
        await self._session().delete(obj)
        await self._session().flush()

    def on_commit(self, fn: Callable[P, object], /, *args: P.args, **kwargs: P.kwargs) -> None:
        """Run a callback after the current unit of work commits."""
        on_commit(self._session(), fn, *args, **kwargs)

    async def can(self, action: WriteAction, obj: ModelT | None, actor: Any) -> bool:
        return True

    def get_writable_fields(
        self, action: WriteAction, obj: ModelT | None, actor: Any
    ) -> Sequence[str]:
        return self.writable

    def prepare_write(
        self, values: dict[str, Any], obj: ModelT | None, actor: Any
    ) -> dict[str, Any]:
        """Add trusted values or normalize validated input before persistence."""
        return values

    def load_fields(self, query: Any) -> Any:
        relationships = cast("Mapper[ModelT]", sa.inspect(self.model)).relationships
        return query.options(
            *self.load_options,
            *(
                selectinload(getattr(self.model, name))
                if name in relationships
                else undefer(getattr(self.model, name))
                for name in dict.fromkeys((*self.readable, self.lookup_name))
            ),
        )

    async def _authorize(self, action: WriteAction, obj: ModelT | None, actor: Any) -> None:
        if not await invoke(self.can, action, obj, actor):
            raise PermissionDenied("This operation is not permitted.")

    async def writable_fields(self, action: WriteAction, obj: ModelT | None = None) -> set[str]:
        return set(self.writable).intersection(
            await invoke(self.get_writable_fields, action, obj, self.principal)
        )

    def get_ordering(self) -> Sequence[Any]:
        ordering = []
        for term in self.ordering:
            if isinstance(term, str):
                column = getattr(self.model, term.removeprefix("-"))
                term = column.desc() if term.startswith("-") else column.asc()
            ordering.append(term)
        return ordering

    def check_create(self) -> None:
        if (
            type(self).prepare_write is not ModelResource.prepare_write
            or type(self).perform_create is not ModelResource.perform_create
        ):
            return
        mapper = cast("Mapper[ModelT]", sa.inspect(self.model))
        for prop in mapper.column_attrs:
            column = prop.columns[0]
            if (
                isinstance(column, sa.Column)
                and not column.nullable
                and column.default is None
                and column.server_default is None
                and column is not column.table.autoincrement_column
                and prop.key not in self.writable
            ):
                raise ImproperlyConfigured(
                    f"{self.model.__name__}.{prop.key} requires a value for resource creation."
                )

    async def _validate(
        self, data: Mapping[str, Any] | BaseModel, obj: ModelT | None = None
    ) -> dict[str, Any]:
        allowed = await self.writable_fields("create" if obj is None else "update", obj)
        values = (
            {name: getattr(data, name) for name in data.model_fields_set}
            if isinstance(data, BaseModel)
            else dict(data)
        )
        denied = values.keys() - allowed
        if denied:
            raise PermissionDenied(f"Fields cannot be written: {', '.join(sorted(denied))}.")
        if self._request_schema is not None:
            requested = self._request_schema.model_fields.keys()
            parsed = await self._parse_input(self._request_schema, values, obj)
            request_fields = values.keys() if obj is not None else allowed & requested
            values = {name: getattr(parsed, name) for name in request_fields}
        parsed = await self._parse_input(self.input_schema, values, obj)
        names = allowed if obj is None and self.schema is not None else values.keys()
        return {name: getattr(parsed, name) for name in names}

    async def _parse_input(
        self, definition: type[BaseModel], values: dict[str, Any], obj: ModelT | None
    ) -> BaseModel:
        complete = dict(values)
        if obj is not None:
            missing = definition.model_fields.keys() - values.keys()
            await self.ensure_loaded(obj, tuple(missing))
            for name in missing:
                value = self.specs[name].serialize(getattr(obj, name))
                if (
                    isinstance(value, datetime)
                    and value.tzinfo is None
                    and definition is self.input_schema
                    and self.schema is None
                ):
                    value = value.replace(tzinfo=UTC)
                complete[name] = value
        try:
            return definition.model_validate(complete, by_name=True, by_alias=False)
        except ValidationError as exc:
            errors: dict[str, list[str]] = {}
            for error in exc.errors(include_input=False, include_url=False, include_context=False):
                name = ".".join(str(part) for part in error["loc"]) or "__all__"
                errors.setdefault(name, []).append(error["msg"])
            raise BuilderValidationError(errors) from exc

    async def _persist(
        self,
        values: dict[str, Any],
        obj: ModelT | None = None,
    ) -> ModelT:
        values = await invoke(self.prepare_write, values, obj, self.principal)
        session = self._session()
        mapper = cast("Mapper[ModelT]", sa.inspect(self.model))
        with session.no_autoflush:
            normalized = dict(values)
            for name in values.keys() & mapper.column_attrs.keys():
                column = mapper.column_attrs[name].columns[0]
                value = values[name]
                if value is None and not column.nullable and not column.type.should_evaluate_none:
                    raise BuilderValidationError({name: ["This field cannot be null."]})
                try:
                    normalized[name] = model_value(column, value)
                except (TypeError, ValueError) as exc:
                    raise BuilderValidationError({name: ["Invalid model value."]}) from exc
            for table in mapper.tables:
                if not isinstance(table, sa.Table):
                    continue
                for fk in table.foreign_key_constraints:
                    names = [mapper.get_property_by_column(key.parent).key for key in fk.elements]
                    written = values.keys() & set(names)
                    if not written:
                        continue
                    if obj is not None and (
                        missing := cast(
                            "InstanceState[ModelT]", sa.inspect(obj)
                        ).unloaded.intersection(names)
                        - written
                    ):
                        await session.refresh(obj, attribute_names=list(missing))
                    keys = [
                        normalized[name] if name in normalized else getattr(obj, name, None)
                        for name in names
                    ]
                    if (
                        None not in keys
                        and await session.scalar(
                            sa.select(sa.literal(True))
                            .where(
                                *(
                                    key.column == value
                                    for key, value in zip(fk.elements, keys, strict=True)
                                )
                            )
                            .limit(1)
                        )
                        is None
                    ):
                        raise BuilderValidationError(
                            {min(written): ["Referenced record is unavailable."]}
                        )
            write_handlers = {
                name: mapper.relationships[name].info.get("obox_resource_write")
                for name in values.keys() & mapper.relationships.keys()
                if mapper.relationships[name].info.get("obox_resource_write") is not None
            }
            if obj is not None and write_handlers:
                missing = cast("InstanceState[ModelT]", sa.inspect(obj)).unloaded.intersection(
                    write_handlers
                )
                if missing:
                    await session.refresh(obj, attribute_names=list(missing))
            for name, handler in write_handlers.items():
                normalized[name] = await invoke(
                    handler, session, self.model, name, normalized[name], obj
                )
        if obj is None:
            if (key := normalized.get(self.pk_name)) is not None and (
                mapper.identity_key_from_primary_key((key,)) in session.identity_map
            ):
                raise ResourceConflict("The transaction conflicts with current database state.")
            for name, value in normalized.items():
                spec = self.specs.get(name)
                if value is None and spec is not None and not spec.column.type.should_evaluate_none:
                    normalized[name] = sa.null()
            obj = self.model()
        for name, value in normalized.items():
            setattr(obj, name, value)
        session.add(obj)
        await session.flush()
        return obj
