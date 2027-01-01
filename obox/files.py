from __future__ import annotations

import mimetypes
from datetime import datetime
from pathlib import Path

from sqlalchemy import Integer, String

from .db import Mapped, Model, col, utcnow

__all__ = ["Attachment"]

IMAGE_MIME_TYPES: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
AUDIO_EXTS = frozenset({".mp3", ".wav", ".ogg"})
VIDEO_EXTS = frozenset({".mp4", ".webm"})
TEXT_EXTS = frozenset({".txt", ".csv"})


class Attachment(Model):
    model_config = {"table": "obox_attachment", "database": "default"}

    owner_table: Mapped[str] = col(String(128))
    owner_id: Mapped[int] = col(Integer)
    root_table: Mapped[str] = col(String(128))
    root_id: Mapped[int] = col(Integer)
    field: Mapped[str] = col(String(128))
    position: Mapped[int] = col(Integer, default=0, server_default="0")
    filename: Mapped[str] = col(String(255))
    content_type: Mapped[str] = col(String(128), default="", server_default="")
    size: Mapped[int] = col(Integer)
    sha256: Mapped[str] = col(String(64))
    storage_key: Mapped[str] = col(String(255), hidden=True)
    uploaded_by_id: Mapped[int | None] = col(Integer, nullable=True)
    created_at: Mapped[datetime] = col(default=utcnow)

    @property
    def suffix(self) -> str:
        return Path(self.filename).suffix.lower()

    @property
    def image_type(self) -> str | None:
        return IMAGE_MIME_TYPES.get(self.suffix)

    @property
    def mime_type(self) -> str:
        if self.content_type:
            return self.content_type
        if self.image_type:
            return self.image_type
        guessed, _ = mimetypes.guess_type(self.filename)
        return guessed or "application/octet-stream"

    @property
    def preview_kind(self) -> str | None:
        """Preview category for §25 (images, PDF, audio, video, text)."""
        ext = self.suffix
        if ext in IMAGE_MIME_TYPES:
            return "image"
        if ext == ".pdf":
            return "pdf"
        if ext in AUDIO_EXTS:
            return "audio"
        if ext in VIDEO_EXTS:
            return "video"
        if ext in TEXT_EXTS:
            return "text"
        return None
