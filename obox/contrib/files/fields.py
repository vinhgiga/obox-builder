from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import cast as sql_cast
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import MappedColumn, mapped_column

from obox.db.attachments import AttachmentList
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

__all__ = [
    "ACCESS",
    "CREATE_UPLOAD_PATH",
    "IMAGES",
    "UPLOAD_PATH",
    "VIDEOS",
    "AttachmentList",
    "attachment_column",
    "is_empty",
]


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
