from collections.abc import Sequence
from typing import Any, ClassVar, Literal

from sqlalchemy.sql.elements import ColumnElement

from obox.db import Base
from obox.db.types import FieldName
from obox.resource.context import ResourceContext
from obox.schema import Schema


class ModelResource[T: Base]:
    model: type[T]
    schema: ClassVar[type[Schema] | None] = None
    read_schema: ClassVar[type[Schema] | None] = None
    create_schema: ClassVar[type[Schema] | None] = None
    update_schema: ClassVar[type[Schema] | None] = None
    hidden: ClassVar[Sequence[FieldName]] = []
    history: ClassVar[Sequence[FieldName]] = []
    comments: ClassVar[bool] = False
    filter: ClassVar[Sequence[FieldName] | None] = None
    sort: ClassVar[Sequence[FieldName] | None] = None
    search: ClassVar[Sequence[FieldName] | None] = None
    group: ClassVar[Sequence[FieldName] | None] = None
    relations: ClassVar[Sequence[FieldName]] = []
    fulltext: ClassVar[dict[str, str]] = {}
    labels: ClassVar[dict[str, str]] = {}
    relation_label: ClassVar[str] = "id"

    def __init__(self, ctx: ResourceContext, model: type[T]) -> None:
        self.ctx = ctx
        self.session = ctx.session
        self.model = model

    def scope(self) -> ColumnElement[bool] | Sequence[ColumnElement[bool]] | Any:
        return ()

    async def save_model(
        self, item: T, data: Schema, *, operation: Literal["create", "update"]
    ) -> None:
        """Save the populated model before inline rows and attachments are saved."""
        if operation == "create":
            self.session.add(item)
        await self.session.flush()


__all__ = ["ModelResource"]
