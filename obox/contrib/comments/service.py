from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import delete, select, update

from obox.contrib.comments.models import Comment, Discussion
from obox.contrib.comments.schemas import NewComment
from obox.contrib.files.fields import ACCESS, IMAGES, VIDEOS, AttachmentList
from obox.contrib.files.models import File
from obox.core.callbacks import invoke
from obox.core.errors import RequestError, forbidden, not_found
from obox.core.i18n import gettext_noop
from obox.query.operators import value_as

if TYPE_CHECKING:
    from obox.resource.context import ResourceContext
    from obox.resource.meta import Resource

FILE_FIELD = "comments:"
UPLOAD_RULE = AttachmentList({**IMAGES, **VIDEOS}, 10 * 1024**2, 0, 5)


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def invalid_text(message: str) -> RequestError:
    return RequestError(422, "INVALID_INPUT", message, "text")


async def record_key(
    ctx: ResourceContext, resource: Resource, raw: str, *, lock: bool = False
) -> str:
    pk = resource.pk.attribute
    key = value_as(raw, resource.pk.python_type, "id")
    statement = select(pk).where(pk == key, *await resource.scope(ctx))
    if lock and ctx.session.get_bind().dialect.name == "postgresql":
        statement = statement.with_for_update(of=resource.model)
    value = await ctx.session.scalar(statement)
    if value is None:
        raise not_found()
    return str(value)


async def visible_records(ctx: ResourceContext, resource: Resource, ids: set[str]) -> set[str]:
    values: list[Any] = []
    for key in ids:
        try:
            values.append(value_as(key, resource.pk.python_type, "id"))
        except RequestError:
            continue
    if not values:
        return set()
    pk = resource.pk.attribute
    found = await ctx.session.scalars(select(pk).where(pk.in_(values), *await resource.scope(ctx)))
    return set(map(str, found))


def validate_text(text: str) -> None:
    if "\0" in text or any(0xD800 <= ord(char) <= 0xDFFF for char in text):
        raise invalid_text(gettext_noop("Comment text contains invalid characters"))


async def discussion_for(
    ctx: ResourceContext, resource: Resource, record_id: str, *, create: bool = False
) -> Discussion | None:
    discussion = await ctx.session.scalar(
        select(Discussion).where(
            Discussion.resource == resource.key,
            Discussion.record_id == record_id,
        )
    )
    if discussion is None and create:
        discussion = Discussion(
            resource=resource.key, table_name=resource.table_name, record_id=record_id
        )
        ctx.session.add(discussion)
        await ctx.session.flush()
    return discussion


async def comment_for(
    ctx: ResourceContext, discussion: Discussion | None, comment_id: int
) -> Comment:
    if discussion is not None:
        comment = await ctx.session.get(Comment, comment_id)
        if comment is not None and comment.discussion_id == discussion.id:
            return comment
    raise not_found()


def file_scope(resource: Resource) -> tuple[Any, Any]:
    return File.table_name == resource.table_name, File.field == FILE_FIELD + resource.key


async def claim_files(
    ctx: ResourceContext, resource: Resource, record_id: str, comment: Comment, ids: list[UUID]
) -> None:
    assert ctx.user is not None
    if not ctx.allows(ACCESS):
        raise forbidden()
    if len(set(ids)) != len(ids):
        raise RequestError(422, "INVALID_INPUT", "Use unique file IDs", "attachments")
    claimed = await ctx.session.scalars(
        update(File)
        .where(
            *file_scope(resource),
            File.id.in_(ids),
            File.status == "ready",
            File.owner_id.is_(None),
            File.uploader == ctx.user.id,
            File.target_id == record_id,
            File.size <= UPLOAD_RULE.max_size,
        )
        .values(owner_id=str(comment.id), updated_at=datetime.now(UTC))
        .returning(File.id)
    )
    if len(claimed.all()) != len(ids):
        raise RequestError(
            422, "INVALID_INPUT", "File is unavailable for this record", "attachments"
        )


async def post_comment(
    ctx: ResourceContext, resource: Resource, discussion: Discussion, value: NewComment
) -> Comment:
    assert ctx.user is not None
    if not value.text.strip() and not value.attachments:
        raise invalid_text(gettext_noop("Enter a comment or attach a file"))
    parent = None
    if value.parent_id is not None:
        parent = await comment_for(ctx, discussion, value.parent_id)
        if parent.parent_id is not None:
            raise RequestError(422, "INVALID_INPUT", "Reply to a top-level comment", "parentId")
        if parent.resolved_at is not None:
            raise RequestError(409, "CONFLICT", "Reopen the discussion before replying")
    comment = Comment(
        discussion_id=discussion.id,
        parent_id=value.parent_id,
        author_id=ctx.user.id,
        text=value.text,
        attachments=list(map(str, value.attachments)),
        created_at=datetime.now(UTC),
    )
    validate_text(value.text)
    ctx.session.add(comment)
    await ctx.session.flush()
    if value.attachments:
        await claim_files(ctx, resource, discussion.record_id, comment, value.attachments)
    await ctx.session.flush()
    hook = getattr(resource.config(ctx, resource.model), "on_comment", None)
    if hook is not None:
        await invoke(hook, ctx, comment)
    return comment


async def edit_comment(ctx: ResourceContext, comment: Comment, text: str) -> None:
    assert ctx.user is not None
    if ctx.user.id != comment.author_id:
        raise forbidden()
    if comment.deleted:
        raise not_found()
    if not text.strip() and not comment.attachments:
        raise invalid_text(gettext_noop("Enter a comment or attach a file"))
    if text != comment.text:
        validate_text(text)
        comment.text = text
        comment.edited_at = datetime.now(UTC)
        await ctx.session.flush()


async def remove_comment(ctx: ResourceContext, resource: Resource, comment: Comment) -> None:
    assert ctx.user is not None
    if ctx.user.id != comment.author_id and not ctx.user.is_superuser:
        raise forbidden()
    if comment.attachments:
        await ctx.session.execute(
            update(File)
            .where(
                *file_scope(resource),
                File.owner_id == str(comment.id),
                File.id.in_(list(map(UUID, comment.attachments))),
            )
            .values(status="retired", owner_id=None, updated_at=datetime.now(UTC))
        )
    replies = select(Comment.id).where(Comment.parent_id == comment.id)
    if await ctx.session.scalar(replies.limit(1)) is not None:
        comment.deleted = True
        comment.text = ""
        comment.attachments = []
    else:
        await ctx.session.delete(comment)
        await ctx.session.flush()
        if comment.parent_id is not None:
            await ctx.session.execute(
                delete(Comment).where(
                    Comment.id == comment.parent_id,
                    Comment.deleted,
                    ~select(Comment.id).where(Comment.parent_id == comment.parent_id).exists(),
                )
            )


async def remove_discussions(
    ctx: ResourceContext, resource: Resource, record_id: str, *, files: bool
) -> None:
    if files:
        await ctx.session.execute(
            update(File)
            .where(
                File.table_name == resource.table_name,
                File.field.startswith(FILE_FIELD),
                File.target_id == record_id,
                File.status.not_in(("retired", "deleting")),
            )
            .values(status="retired", owner_id=None, updated_at=datetime.now(UTC))
        )
    await ctx.session.execute(
        delete(Discussion).where(
            Discussion.table_name == resource.table_name,
            Discussion.record_id == record_id,
        )
    )
