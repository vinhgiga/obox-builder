from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from obox.db.base import NAMING

ID = BigInteger().with_variant(Integer(), "sqlite")


class CommentsBase(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


class Discussion(CommentsBase):
    __tablename__ = "obox_discussion"

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    resource: Mapped[str] = mapped_column(String)
    table_name: Mapped[str] = mapped_column(String)
    record_id: Mapped[str] = mapped_column(String)

    __table_args__ = (
        UniqueConstraint("resource", "record_id"),
        Index("ix_obox_discussion_record", "table_name", "record_id"),
    )


class Comment(CommentsBase):
    __tablename__ = "obox_comment"

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    discussion_id: Mapped[int] = mapped_column(ForeignKey(Discussion.id, ondelete="CASCADE"))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("obox_comment.id", ondelete="CASCADE"))
    author_id: Mapped[int]
    text: Mapped[str] = mapped_column(Text)
    attachments: Mapped[list[str]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted: Mapped[bool] = mapped_column(default=False)

    __table_args__ = (
        Index("ix_obox_comment_thread", "discussion_id", "parent_id", "id"),
        Index("ix_obox_comment_parent", "parent_id"),
        {"sqlite_autoincrement": True},
    )
