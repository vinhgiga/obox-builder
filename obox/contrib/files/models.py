from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, Index, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class FilesBase(DeclarativeBase):
    pass


class File(FilesBase):
    __tablename__ = "obox_file"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    table_name: Mapped[str] = mapped_column(String)
    field: Mapped[str] = mapped_column(String)
    uploader: Mapped[int] = mapped_column(BigInteger)
    target_id: Mapped[str | None] = mapped_column(String)
    owner_id: Mapped[str | None] = mapped_column(String)
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(127))
    size: Mapped[int] = mapped_column(BigInteger)
    offset: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(8))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_obox_file_owner", "table_name", "owner_id", "field"),
        Index("ix_obox_file_cleanup", "owner_id", "updated_at"),
    )
