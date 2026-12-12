from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from itertools import batched
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.orm import InstrumentedAttribute, aliased
from sqlalchemy.sql.elements import ColumnElement

from obox.contrib.auth.models import User
from obox.contrib.comments.models import Comment, Discussion
from obox.contrib.comments.schemas import (
    PAGE_SIZE,
    Attachment,
    Author,
    CommentData,
    FeedComment,
    FeedPage,
    FeedQuery,
    PageMeta,
    Status,
    ThreadPage,
    ThreadQuery,
)
from obox.contrib.comments.service import discussion_for, utc, visible_records
from obox.contrib.files.fields import ACCESS
from obox.contrib.files.models import File

if TYPE_CHECKING:
    from obox.resource.context import ResourceContext
    from obox.resource.meta import Resource


async def serialize(
    ctx: ResourceContext, rows: Sequence[tuple[Comment, str]], *, files: bool
) -> dict[int, CommentData]:
    assert ctx.user is not None
    if not rows:
        return {}
    if len(rows) > 100:
        result: dict[int, CommentData] = {}
        for batch in batched(rows, 100):
            page = await serialize(ctx, batch, files=files)
            result.update(page)
        return result
    resolved = {comment.id: comment.resolved_at for comment, _ in rows if comment.parent_id is None}
    parents = {comment.parent_id for comment, _ in rows if comment.parent_id is not None}
    if missing := parents - resolved.keys():
        resolved.update(
            (
                await ctx.session.execute(
                    select(Comment.id, Comment.resolved_at).where(Comment.id.in_(missing))
                )
            )
            .tuples()
            .all()
        )
    users = {comment.author_id for comment, _ in rows}
    names = dict(
        (await ctx.session.execute(select(User.id, User.username).where(User.id.in_(users))))
        .tuples()
        .all()
    )
    attachments = {}
    if files and ctx.allows(ACCESS):
        ids = {key for comment, _ in rows for key in comment.attachments}
        if ids:
            attachments = {
                str(file.id): file
                for file in await ctx.session.scalars(
                    select(File).where(File.id.in_(list(map(UUID, ids))), File.status == "ready")
                )
            }

    data: dict[int, CommentData] = {}
    for comment, record_id in rows:
        resolved_at = resolved.get(comment.parent_id or comment.id)
        data[comment.id] = CommentData(
            id=comment.id,
            record_id=record_id,
            parent_id=comment.parent_id,
            author=Author(
                id=str(comment.author_id), label=names.get(comment.author_id, "Deleted user")
            ),
            text=comment.text,
            attachments=[
                Attachment(
                    id=file.id,
                    filename=file.filename,
                    size=file.size,
                    content_type=file.content_type,
                )
                for key in comment.attachments
                if (file := attachments.get(key)) is not None and file.owner_id == str(comment.id)
            ],
            created_at=utc(comment.created_at),
            edited_at=utc(comment.edited_at) if comment.edited_at else None,
            resolved_at=utc(resolved_at) if resolved_at else None,
            deleted=comment.deleted,
        )
    return data


def status_filter(
    column: ColumnElement[object] | InstrumentedAttribute[datetime | None], status: Status
) -> ColumnElement[bool]:
    return column.is_(None) if status == "open" else column.is_not(None)


async def thread_page(
    ctx: ResourceContext,
    resource: Resource,
    record_id: str,
    query: ThreadQuery,
    *,
    files: bool,
) -> ThreadPage:
    assert ctx.user is not None
    discussion = await discussion_for(ctx, resource, record_id)
    meta = PageMeta(next_before=None)
    if discussion is None:
        return ThreadPage(data=[], meta=meta)
    roots = select(Comment).where(
        Comment.discussion_id == discussion.id, Comment.parent_id.is_(None)
    )
    if query.before is not None:
        roots = roots.where(Comment.id < query.before)
    if query.status != "all":
        roots = roots.where(status_filter(Comment.resolved_at, query.status))
    if query.q:
        reply = aliased(Comment)
        author_matches = select(User.id).where(User.username.icontains(query.q, autoescape=True))
        reply_matches = (
            select(reply.id)
            .where(
                reply.parent_id == Comment.id,
                ~reply.deleted,
                or_(
                    reply.text.icontains(query.q, autoescape=True),
                    reply.author_id.in_(author_matches),
                ),
            )
            .exists()
        )
        roots = roots.where(
            or_(
                ~Comment.deleted
                & or_(
                    Comment.text.icontains(query.q, autoescape=True),
                    Comment.author_id.in_(author_matches),
                ),
                reply_matches,
            )
        )
    selected = list(
        await ctx.session.scalars(roots.order_by(Comment.id.desc()).limit(PAGE_SIZE + 1))
    )
    if len(selected) > PAGE_SIZE:
        selected.pop()
        meta.next_before = selected[-1].id
    replies = (
        list(
            await ctx.session.scalars(
                select(Comment)
                .where(
                    Comment.discussion_id == discussion.id,
                    Comment.parent_id.in_([item.id for item in selected]),
                )
                .order_by(Comment.id)
            )
        )
        if selected
        else []
    )
    output = await serialize(
        ctx, [(item, record_id) for item in [*selected, *replies]], files=files
    )
    for reply in replies:
        assert reply.parent_id is not None
        output[reply.parent_id].replies.append(output[reply.id])

    return ThreadPage(data=[output[item.id] for item in selected], meta=meta)


async def feed_page(
    ctx: ResourceContext,
    resources: Mapping[str, Resource],
    query: FeedQuery,
    *,
    files: bool,
) -> FeedPage:
    assert ctx.user is not None
    meta = PageMeta(next_before=None)
    if not resources:
        return FeedPage(data=[], meta=meta)
    parent = aliased(Comment)
    statement = (
        select(Comment, Discussion)
        .join(Discussion, Discussion.id == Comment.discussion_id)
        .where(
            Discussion.resource.in_(resources),
            ~Comment.deleted,
        )
    )
    if query.status != "all":
        statement = statement.outerjoin(parent, parent.id == Comment.parent_id).where(
            status_filter(func.coalesce(parent.resolved_at, Comment.resolved_at), query.status)
        )
    if query.author is not None:
        if query.author > 2**31 - 1:
            return FeedPage(data=[], meta=meta)
        statement = statement.where(Comment.author_id == query.author)
    if query.since is not None:
        statement = statement.where(Comment.created_at >= utc(query.since))
    if query.q:
        statement = statement.where(
            or_(
                Comment.text.icontains(query.q, autoescape=True),
                Comment.author_id.in_(
                    select(User.id).where(User.username.icontains(query.q, autoescape=True))
                ),
            )
        )

    visible: list[tuple[Comment, Discussion]] = []
    before = query.before
    while len(visible) <= PAGE_SIZE:
        batch = statement if before is None else statement.where(Comment.id < before)
        rows = list(
            (await ctx.session.execute(batch.order_by(Comment.id.desc()).limit(100))).tuples().all()
        )
        if not rows:
            break
        by_resource: dict[str, set[str]] = defaultdict(set)
        for _, discussion in rows:
            by_resource[discussion.resource].add(discussion.record_id)
        allowed = {
            key: await visible_records(ctx, resources[key], ids) for key, ids in by_resource.items()
        }
        visible.extend(
            (comment, discussion)
            for comment, discussion in rows
            if discussion.record_id in allowed[discussion.resource]
        )
        before = rows[-1][0].id
    if len(visible) > PAGE_SIZE:
        visible = visible[:PAGE_SIZE]
        meta.next_before = visible[-1][0].id
    output = await serialize(
        ctx,
        [(comment, discussion.record_id) for comment, discussion in visible],
        files=files,
    )
    return FeedPage(
        data=[
            FeedComment(resource=discussion.resource, **output[comment.id].model_dump())
            for comment, discussion in visible
        ],
        meta=meta,
    )
