from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from obox.contrib.files.fields import ACCESS, AttachmentList
from obox.contrib.files.models import File
from obox.core.errors import RequestError, forbidden

if TYPE_CHECKING:
    from obox.resource.context import ResourceContext
    from obox.resource.meta import Resource

IDS = TypeAdapter(list[UUID])


def attachment_ids(value: object, rule: AttachmentList, field: str) -> list[UUID]:
    try:
        ids = IDS.validate_python(value)
    except ValidationError as error:
        raise RequestError(422, "INVALID_INPUT", "Expected a list of file IDs", field) from error
    if len(set(ids)) != len(ids):
        raise RequestError(422, "INVALID_INPUT", "Use unique file IDs", field)
    if len(ids) < rule.min_count or (rule.max_count is not None and len(ids) > rule.max_count):
        raise RequestError(
            422, "INVALID_INPUT", "Attachment count is outside the allowed range", field
        )
    return ids


async def save_attachments(
    ctx: ResourceContext,
    resource: Resource,
    record_id: str,
    changes: dict[str, list[UUID]],
    *,
    operation: str,
) -> None:
    now = datetime.now(UTC)
    for field, ids in changes.items():
        scope = (File.table_name == resource.table_name, File.field == field)
        if ids:
            user = ctx.user
            if user is None or not ctx.allows(ACCESS):
                raise forbidden()
            unclaimed = and_(
                File.owner_id.is_(None),
                File.uploader == user.id,
                File.target_id == (None if operation == "create" else record_id),
            )
            claimable = (
                unclaimed if operation == "create" else or_(File.owner_id == record_id, unclaimed)
            )
            claimed = await ctx.session.scalars(
                update(File)
                .where(
                    *scope,
                    File.id.in_(ids),
                    File.status == "ready",
                    claimable,
                )
                .values(owner_id=record_id, updated_at=now)
                .returning(File.id)
            )
            if len(claimed.all()) != len(ids):
                raise RequestError(
                    422, "INVALID_INPUT", "File is unavailable for this record", field
                )
        await ctx.session.execute(
            update(File)
            .where(*scope, File.owner_id == record_id, File.id.not_in(ids))
            .values(status="retired", owner_id=None, updated_at=now)
        )


def blob_path(root: Path, file_id: UUID) -> Path:
    return root / "obox-files" / file_id.hex


async def collect_files(
    sessions: async_sessionmaker[AsyncSession], root: Path, cutoff: datetime
) -> int:
    async with sessions() as session:
        candidates = (
            await session.scalars(
                select(File.id).where(
                    File.owner_id.is_(None),
                    or_(File.status == "deleting", File.updated_at < cutoff),
                )
            )
        ).all()
    removed = 0
    for file_id in candidates:
        async with sessions.begin() as session:
            marked = await session.scalar(
                update(File)
                .where(
                    File.id == file_id,
                    File.owner_id.is_(None),
                    or_(File.status == "deleting", File.updated_at < cutoff),
                )
                .values(status="deleting")
                .returning(File.id)
            )
        if marked is not None:
            await asyncio.to_thread(blob_path(root, file_id).unlink, missing_ok=True)
            async with sessions.begin() as session:
                deleted = await session.scalar(
                    delete(File)
                    .where(File.id == file_id, File.status == "deleting")
                    .returning(File.id)
                )
            removed += deleted is not None
    return removed
