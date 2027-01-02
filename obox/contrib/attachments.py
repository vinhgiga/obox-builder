from __future__ import annotations

import hashlib
import mimetypes
import re
import unicodedata
import uuid
from collections.abc import Iterator, Sequence
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import Integer, String, and_, delete, or_, select
from sqlalchemy.orm import declared_attr, foreign, relationship
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, Response

from obox.core.pipeline import LOGIN, Endpoint, StaticRoutable
from obox.data.model import (
    Mapped,
    Model,
    attachment_config,
    col,
    is_attachment,
    register_orphan_cleaner,
)
from obox.data.service import register_purge_hook
from obox.infra.i18n import gettext_noop
from obox.infra.runtime import utcnow
from obox.infra.storage import parse_size
from obox.views.base import field_names
from obox.views.screens import prepare_queryset

if TYPE_CHECKING:
    from obox.core.context import Context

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
_UNSAFE_FILENAME_RE = re.compile(r'[\x00-\x1f<>:"/\\|?*]+')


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
        ext = self.suffix
        if ext in IMAGE_MIME_TYPES:
            return "image"
        for kind, exts in (
            ("pdf", (".pdf",)),
            ("audio", AUDIO_EXTS),
            ("video", VIDEO_EXTS),
            ("text", TEXT_EXTS),
        ):
            if ext in exts:
                return kind
        return None


def sanitize_filename(raw: str) -> str:
    name = _UNSAFE_FILENAME_RE.sub(
        "_", unicodedata.normalize("NFC", Path(raw or "file").name).strip()
    ).strip(". ")
    if not name:
        return "file"
    return f"{Path(name).stem[:180]}{Path(name).suffix[:20]}" if len(name) > 200 else name


class AttachmentSpec:
    _obox_attachment_spec = True

    def __init__(
        self,
        *,
        accept: Sequence[str] | None = None,
        max_size: int | str | None = None,
        max_count: int | None = None,
        label: str | None = None,
        help_text: str | None = None,
    ) -> None:
        self.accept = list(accept) if accept is not None else None
        self.max_size = parse_size(max_size) if max_size is not None else None
        self.max_count, self.label, self.help_text = max_count, label, help_text

    def build_relationship(self, field_name: str) -> Any:
        info: dict[str, Any] = {
            "attachments": True,
            "accept": self.accept,
            "max_size": self.max_size,
            "max_count": self.max_count,
            "label": self.label,
            "help_text": self.help_text,
        }

        def build(cls: Any) -> Any:
            return relationship(
                Attachment,
                primaryjoin=lambda: and_(
                    foreign(Attachment.owner_id) == cls.id,
                    Attachment.owner_table == cls.__tablename__,
                    Attachment.field == field_name,
                ),
                viewonly=True,
                lazy="raise",
                info=info,
            )

        return declared_attr(build)


def attachment(**kw: Any) -> Any:
    return AttachmentSpec(**kw)


def attachments(name: str = "attachments", **kw: Any) -> Any:
    return AttachmentSpec(**kw).build_relationship(name)


def _matches_accept(filename: str, mime_type: str, accept: Sequence[str] | None) -> bool:
    if not accept:
        return True
    ext = Path(filename).suffix.lower()
    mime = (mime_type or mimetypes.guess_type(filename)[0] or "").lower()
    for raw in accept:
        pat = raw.strip().lower()
        if not pat:
            continue
        if (
            pat in ("*", "*/*")
            or (pat.startswith(".") and ext == pat)
            or (pat.endswith("/*") and mime.startswith(pat[:-1]))
            or mime == pat
        ):
            return True
    return False


_MAGIC: dict[str, tuple[bytes, ...]] = {
    "jpg": (b"\xff\xd8\xff",),
    "jpeg": (b"\xff\xd8\xff",),
    "png": (b"\x89PNG\r\n\x1a\n",),
    "gif": (b"GIF87a", b"GIF89a"),
    "pdf": (b"%PDF-",),
    "xlsx": (b"PK\x03\x04",),
    "ogg": (b"OggS",),
    "webm": (b"\x1a\x45\xdf\xa3",),
    "mp3": (b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"),
}


def _validate_content_magic(ext: str, data: bytes) -> bool:
    if ext == "webp":
        return data.startswith(b"RIFF") and data[8:16] in (b"WEBPVP8 ", b"WEBPVP8L", b"WEBPVP8X")
    if ext == "wav":
        return data.startswith(b"RIFF") and data[8:12] == b"WAVE"
    if ext == "mp4":
        return len(data) >= 12 and data[4:8] == b"ftyp"
    if ext in ("txt", "csv"):
        if b"\0" in data:
            return False
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return False
        return True
    return ext in _MAGIC and any(data.startswith(sig) for sig in _MAGIC[ext])


def remove_orphans(database: Any, session: Any) -> Iterator[str]:
    for name, model in database.models.items():
        if database.aliases[name] != database.aliases[Attachment.__tablename__]:
            continue
        if not any(rel.info.get("attachments") for rel in model.__mapper__.relationships):
            continue
        stmt = (
            delete(Attachment)
            .where(
                Attachment.owner_table == name,
                ~select(model.id).where(model.id == Attachment.owner_id).exists(),
            )
            .returning(Attachment.storage_key)
            .execution_options(synchronize_session=False)
        )
        yield from session.scalars(stmt)


async def remove(ctx: Context, file: Attachment) -> None:
    ctx.removed_storage_keys.append(file.storage_key)
    await ctx.db.delete(file)


async def purge(ctx: Context, root: Model) -> None:
    root_id: Any = getattr(root, "id", None)
    if not isinstance(root_id, int):
        return
    for file in await ctx.db.scalars(
        select(Attachment).where(
            Attachment.root_table == root.__tablename__, Attachment.root_id == root_id
        )
    ):
        await remove(ctx, file)


async def _purge_hook(ctx: Any, obj: Model, _model: type[Model], _pk_str: str) -> None:
    await purge(ctx, obj)


register_orphan_cleaner(remove_orphans)
register_purge_hook("attachments", _purge_hook)


async def files(
    ctx: Context, root: Model, row: Model, key: str, name: str, save: bool
) -> list[Attachment]:
    existing: list[Attachment] = sorted(
        (
            f
            for f in getattr(row, key)
            if f.root_table == root.__tablename__ and f.root_id == root.id
        ),
        key=lambda f: (f.position, f.id),
    )
    if not save:
        return existing
    field_cfg = attachment_config(type(row), key)
    max_size = int(field_cfg.get("max_size") or ctx.settings.MAX_FILE_SIZE)
    max_count = int(field_cfg.get("max_count") or ctx.settings.MAX_FILES_PER_FIELD)
    accept = cast("Sequence[str] | None", field_cfg.get("accept"))

    kept: dict[str, Attachment] = {}
    for f in existing:
        if str(f.id) in ctx.form.getlist(name + "-remove"):
            await remove(ctx, f)
        else:
            kept[str(f.id)] = f
    uploads = [u for u in ctx.form.getlist(name) if not isinstance(u, str) and u.filename]
    order = [str(i) for i in ctx.form.getlist(name + "-files")]
    expected = list(kept) + ["new"] * len(uploads)
    if order and sorted(order) != sorted(expected):
        raise HTTPException(422, gettext_noop("Invalid file"))
    if len(expected) > max_count:
        raise HTTPException(422, gettext_noop("Too many files"))

    pending = iter(uploads)
    for position, file_id in enumerate(order or expected):
        if file_id != "new":
            f = kept[file_id]
            raw_new = ctx.text(f"{name}-filename-{file_id}").strip()
            filename = sanitize_filename(raw_new) if raw_new else f.filename
            if Path(filename).suffix.lower() != Path(f.filename).suffix.lower() or any(
                c in raw_new for c in "/\\\r\n\0"
            ):
                raise HTTPException(422, gettext_noop("Invalid file"))
            f.filename, f.position = filename, position
            continue
        upload = next(pending)
        filename = sanitize_filename(upload.filename or "")
        ext = Path(filename).suffix[1:].lower()
        data = await upload.read(max_size + 1)
        guessed_mime = (
            getattr(upload, "content_type", None)
            or mimetypes.guess_type(filename)[0]
            or "application/octet-stream"
        )
        if (
            len(data) > max_size
            or ext not in ctx.settings.ALLOWED_TYPES
            or not _matches_accept(filename, guessed_mime, accept)
            or not _validate_content_magic(ext, data)
        ):
            raise HTTPException(422, gettext_noop("Invalid file"))
        storage_key = ctx.today().strftime("%Y/%m/") + uuid.uuid4().hex
        await ctx.reg.storage.save(storage_key, data, content_type=guessed_mime)
        ctx.created_storage_keys.append(storage_key)
        ctx.add(
            Attachment(
                root_table=root.__tablename__,
                root_id=root.id,
                owner_table=row.__tablename__,
                owner_id=row.id,
                field=key,
                position=position,
                filename=filename,
                content_type=guessed_mime,
                size=len(data),
                storage_key=storage_key,
                sha256=hashlib.sha256(data).hexdigest(),
                uploaded_by_id=ctx.user.id,
            )
        )
    return existing


async def download_attachment(ctx: Context) -> Response:
    file = await ctx.db.get(Attachment, ctx.request.path_params["id"])
    if not file:
        raise HTTPException(404)
    model = ctx.database.models.get(file.root_table)
    owner = ctx.database.models.get(file.owner_table)
    if not model or not owner or not is_attachment(owner, file.field):
        raise HTTPException(404)
    allowed = False
    for spec in ctx.reg.routes.values():
        view = spec.view
        if (
            spec.action not in ("detail", "update")
            or getattr(view, "model", None) is not model
            or not ctx.has_perm(spec.perm)
        ):
            continue
        if (
            owner is model
            and file.owner_id == file.root_id
            and file.field in (field_names(view) or ())
        ):
            test = model.id == file.owner_id
        else:
            relations = [
                getattr(model, i.relation)
                for i in view.inlines
                if file.field in i.fields
                and getattr(model, i.relation).property.mapper.class_ is owner
            ]
            if not relations:
                continue
            test = or_(
                *(rel.any((owner.id == file.owner_id) & ctx.scope(owner)) for rel in relations)
            )
        allowed = True
        ctx.spec = spec
        ctx.request.path_params["id"] = file.root_id
        await prepare_queryset(ctx)
        if await ctx.db.scalar(ctx.queryset.where(model.id == file.root_id, test)):
            break
    else:
        raise HTTPException(404 if allowed else 403)
    is_preview = "preview" in ctx.request.query_params and file.preview_kind is not None
    media_type = file.mime_type if is_preview else "application/octet-stream"
    disposition = "inline" if is_preview else "attachment"
    local_file = ctx.reg.storage.local_path(file.storage_key)
    if local_file is not None:
        return FileResponse(
            local_file,
            filename=file.filename,
            media_type=media_type,
            content_disposition_type=disposition,
            headers={"X-Content-Type-Options": "nosniff"},
        )
    return Response(
        await ctx.reg.storage.read(file.storage_key),
        media_type=media_type,
        headers={
            "Content-Disposition": f'{disposition}; filename="{file.filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


ROUTABLES = [
    StaticRoutable(
        (Endpoint("/_files/{id:int}", "obox.files.read", ("GET",), download_attachment, LOGIN),)
    )
]
