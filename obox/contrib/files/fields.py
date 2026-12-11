from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import JSON, Dialect, TypeDecorator, func
from sqlalchemy import cast as sql_cast
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import MappedColumn, mapped_column

from obox.schema.registry import FieldType, field_types, widgets

ACCESS = "files.attachment.access"
UPLOAD_PATH = "/obox/files/{app}/{resource}/{field}"
CREATE_UPLOAD_PATH = "/obox/files-create/{app}/{resource}/{field}"
IMAGES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".avif": "image/avif",
}
VIDEOS = {".mp4": "video/mp4", ".webm": "video/webm"}


class AttachmentList(TypeDecorator[list[UUID]]):
    impl = JSON
    cache_ok = True

    def __init__(
        self, types: Mapping[str, str] | None, max_size: int, min_count: int, max_count: int | None
    ) -> None:
        if max_size < 1 or min_count < 0 or (max_count is not None and max_count < min_count):
            raise ValueError("Use a positive file size and consistent attachment counts")
        if types is not None and (
            not types
            or any(
                not extension.startswith(".")
                or extension != extension.lower()
                or not 1 <= len(mime) <= 127
                for extension, mime in types.items()
            )
        ):
            raise ValueError("Use a mapping of lowercase extensions to media types")
        self.types = tuple(sorted(types.items())) if types is not None else ()
        self.max_size = max_size
        self.min_count = min_count
        self.max_count = max_count
        super().__init__()

    @property
    def python_type(self) -> type[list[UUID]]:
        return list

    def process_bind_param(self, value: list[UUID] | None, dialect: Dialect) -> list[str]:
        return [str(item) for item in value or []]

    def process_result_value(self, value: list[str] | None, dialect: Dialect) -> list[UUID]:
        return [UUID(item) for item in value or []]


def attachment_column(
    *,
    types: Mapping[str, str] | None = None,
    max_size: int = 100 * 1024**2,
    min_count: int = 0,
    max_count: int | None = None,
) -> MappedColumn[list[UUID]]:
    return mapped_column(
        AttachmentList(types, max_size, min_count, max_count),
        nullable=False,
        default=list,
        server_default="[]",
    )


def is_empty(expression: Any, value: Any, dialect: str) -> Any:
    if type(value) is not bool:
        raise ValueError("Expected a boolean")
    length = (
        func.jsonb_array_length(sql_cast(expression, JSONB))
        if dialect == "postgresql"
        else func.json_array_length(expression)
    )
    return length == 0 if value else length > 0


field_types[AttachmentList] = FieldType(
    list[UUID], "attachment", "obox_files/cell.html", {"isEmpty": is_empty}, filter_only=True
)
widgets["attachment"] = "obox_files/widget.html"
