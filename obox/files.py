from datetime import datetime

from .db import Mapped, Model, col, utcnow


class Attachment(Model):
    __tablename__ = "obox_attachment"
    owner_table: Mapped[str]
    owner_id: Mapped[int]
    root_table: Mapped[str]
    root_id: Mapped[int]
    field: Mapped[str]
    filename: Mapped[str]
    size: Mapped[int]
    sha256: Mapped[str]
    storage_key: Mapped[str] = col(hidden=True)
    uploaded_by_id: Mapped[int | None]
    created_at: Mapped[datetime] = col(default=utcnow)
