from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import Context
    from .db import Model
import asyncio
import hashlib
import uuid
from collections.abc import Iterator
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import and_, delete, select
from sqlalchemy.orm import declared_attr, foreign, relationship

from .files import Attachment
from .i18n import gettext_noop


def attachments(name: str = "attachments"):
    def build(cls: Any):
        return relationship(
            Attachment,
            primaryjoin=lambda: and_(
                foreign(Attachment.owner_id) == cls.id,
                Attachment.owner_table == cls.__tablename__,
                Attachment.field == name,
            ),
            viewonly=True,
            lazy="raise_on_sql",
            info={"attachments": True},
        )

    return declared_attr(build)


def is_attachment(m: type[Model], key: str) -> bool:
    from sqlalchemy import inspect

    rel = inspect(m).relationships.get(key)
    return bool(rel is not None and rel.info.get("attachments"))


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


async def remove(ctx: Context, file: Attachment):
    ctx.removed.append(ctx.settings.MEDIA_ROOT / file.storage_key)
    await ctx.db.delete(file)


async def purge(ctx: Context, root: Model):
    for file in await ctx.db.scalars(
        select(Attachment).where(
            Attachment.root_table == root.__tablename__, Attachment.root_id == root.id
        )
    ):
        await remove(ctx, file)


async def files(ctx: Context, root: Model, row: Model, key: str, name: str, save: bool):
    existing: list[Attachment] = [
        f for f in getattr(row, key) if f.root_table == root.__tablename__ and f.root_id == root.id
    ]
    existing.sort(key=lambda f: (f.position, f.id))
    if not save:
        return existing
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
    pending = iter(uploads)
    for position, file_id in enumerate(order or expected):
        if file_id != "new":
            f = kept[file_id]
            filename = ctx.text(f"{name}-filename-{file_id}").strip() or f.filename
            if Path(filename).suffix.lower() != Path(f.filename).suffix.lower() or any(
                c in filename for c in "/\\\r\n\0"
            ):
                raise HTTPException(422, gettext_noop("Invalid file"))
            f.filename = filename
            f.position = position
            continue
        upload = next(pending)
        filename = Path(upload.filename or "").name
        ext = Path(filename).suffix[1:].lower()
        data = await upload.read(ctx.settings.MAX_FILE_SIZE + 1)
        magic = {
            "jpg": b"\xff\xd8\xff",
            "jpeg": b"\xff\xd8\xff",
            "png": b"\x89PNG\r\n\x1a\n",
            "pdf": b"%PDF-",
        }
        if (
            len(expected) > ctx.settings.MAX_FILES_PER_FIELD
            or len(data) > ctx.settings.MAX_FILE_SIZE
            or ext not in ctx.settings.ALLOWED_TYPES
            or not (
                (
                    ext == "webp"
                    and data.startswith(b"RIFF")
                    and data[8:16] in (b"WEBPVP8 ", b"WEBPVP8L", b"WEBPVP8X")
                )
                or (ext == "txt" and b"\0" not in data)
                or (ext in magic and data.startswith(magic[ext]))
            )
        ):
            raise HTTPException(422, gettext_noop("Invalid file"))
        if ext == "txt":
            try:
                data.decode()
            except UnicodeDecodeError as exc:
                raise HTTPException(422, gettext_noop("Invalid file")) from exc
        storage_key = ctx.today().strftime("%Y/%m/") + uuid.uuid4().hex
        dest = ctx.settings.MEDIA_ROOT / storage_key
        dest.parent.mkdir(parents=True, exist_ok=True)
        ctx.created.append(dest)
        await asyncio.to_thread(dest.write_bytes, data)
        ctx.add(
            Attachment(
                root_table=root.__tablename__,
                root_id=root.id,
                owner_table=row.__tablename__,
                owner_id=row.id,
                field=key,
                position=position,
                filename=filename,
                size=len(data),
                storage_key=storage_key,
                sha256=hashlib.sha256(data).hexdigest(),
                uploaded_by_id=ctx.user.id,
            )
        )
    return existing
