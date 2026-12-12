from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from obox.schema import Schema

Status = Literal["open", "resolved", "all"]
ID = Annotated[int, Field(ge=1, le=2**63 - 1)]
PAGE_SIZE = 50


class EditComment(Schema):
    text: str = Field(max_length=10_000)


class NewComment(EditComment):
    parent_id: ID | None = Field(default=None, alias="parentId")
    attachments: list[UUID] = Field(default_factory=list[UUID], max_length=5)


class ThreadQuery(Schema):
    before: ID | None = None
    status: Status = "open"
    q: str = Field(default="", max_length=1000, pattern=r"^[^\x00]*$")


class FeedQuery(ThreadQuery):
    status: Status = "all"
    author: ID | None = None
    since: datetime | None = None


class Author(Schema):
    id: str
    label: str


class Attachment(Schema):
    id: UUID
    filename: str
    size: int
    content_type: str = Field(serialization_alias="contentType")


class CommentData(Schema):
    id: int
    record_id: str = Field(serialization_alias="recordId")
    parent_id: int | None = Field(serialization_alias="parentId")
    author: Author
    text: str
    attachments: list[Attachment]
    created_at: datetime = Field(serialization_alias="createdAt")
    edited_at: datetime | None = Field(serialization_alias="editedAt")
    resolved_at: datetime | None = Field(serialization_alias="resolvedAt")
    deleted: bool
    replies: list[CommentData] = Field(default_factory=lambda: list[CommentData]())


class FeedComment(CommentData):
    resource: str


class PageMeta(Schema):
    next_before: int | None = Field(serialization_alias="nextBefore")


class ThreadPage(Schema):
    data: list[CommentData]
    meta: PageMeta


class FeedPage(Schema):
    data: list[FeedComment]
    meta: PageMeta
