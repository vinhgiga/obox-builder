from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import Select, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from obox.contrib.auth.models import User, role_permissions, user_roles
from obox.contrib.comments.models import (
    Comment,
    Discussion,
    Follow,
    Mention,
    Notification,
    Reaction,
)
from obox.contrib.comments.schemas import Level, NewComment, Person
from obox.contrib.files.fields import ACCESS, IMAGES, VIDEOS, AttachmentList
from obox.contrib.files.models import File
from obox.core.callbacks import invoke
from obox.core.errors import RequestError, forbidden, not_found
from obox.core.i18n import gettext_noop
from obox.core.principal import Principal
from obox.query.operators import value_as

if TYPE_CHECKING:
    from obox.resource.context import ResourceContext
    from obox.resource.meta import Resource

MENTION = re.compile(r"@\[([0-9]+)\]")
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


@dataclass(frozen=True, slots=True)
class ActorContext:
    session: AsyncSession
    user: Principal

    @property
    def permissions(self) -> frozenset[str]:
        return self.user.permissions

    def allows(self, permission: str) -> bool:
        return self.user.has_perm(permission)


def eligible_users(resource: Resource) -> Select[tuple[User]]:
    granted = (
        select(user_roles.c.user_id)
        .join(role_permissions, role_permissions.c.role_id == user_roles.c.role_id)
        .where(
            user_roles.c.user_id == User.id,
            role_permissions.c.permission == f"{resource.key}.comments",
        )
        .exists()
    )
    return select(User).where(User.active, or_(User.superuser, granted))


async def scoped_users(
    ctx: ResourceContext, resource: Resource, record_id: str, users: list[User]
) -> list[User]:
    if not users:
        return []
    grants: dict[int, set[str]] = defaultdict(set)
    for user_id, permission in await ctx.session.execute(
        select(user_roles.c.user_id, role_permissions.c.permission)
        .join(role_permissions, role_permissions.c.role_id == user_roles.c.role_id)
        .where(user_roles.c.user_id.in_([user.id for user in users if not user.superuser]))
    ):
        grants[user_id].add(permission)
    result: list[User] = []
    for user in users:
        actor = Principal(user.id, user.username, user.superuser, frozenset(grants[user.id]))
        if await visible_records(ActorContext(ctx.session, actor), resource, {record_id}):
            result.append(user)
    return result


async def suggestions(
    ctx: ResourceContext, resource: Resource, record_id: str, q: str
) -> list[Person]:
    statement = eligible_users(resource).where(User.username.icontains(q, autoescape=True))
    result: list[Person] = []
    after = 0
    while len(result) < 10:
        rows = list(
            await ctx.session.scalars(statement.where(User.id > after).order_by(User.id).limit(50))
        )
        if not rows:
            break
        users = await scoped_users(ctx, resource, record_id, rows)
        result.extend(Person(id=str(user.id), username=user.username) for user in users)
        after = rows[-1].id
    return result[:10]


def mention_ids(text: str) -> set[int]:
    if "\0" in text or any(0xD800 <= ord(char) <= 0xDFFF for char in text):
        raise invalid_text(gettext_noop("Comment text contains invalid characters"))
    ids: set[int] = set()
    for match in MENTION.finditer(text):
        raw = match[1]
        if len(raw) > 10 or not 0 < (key := int(raw)) <= 2**31 - 1 or raw != str(key):
            raise invalid_text(gettext_noop("A mentioned user is unavailable for this record"))
        ids.add(key)
    if len(ids) > 20:
        raise invalid_text(gettext_noop("Mention at most 20 people"))
    return ids


async def set_mentions(
    ctx: ResourceContext, resource: Resource, record_id: str, comment: Comment, ids: set[int]
) -> set[int]:
    existing = set(
        await ctx.session.scalars(select(Mention.user_id).where(Mention.comment_id == comment.id))
    )
    added = ids - existing
    if added:
        candidates = list(
            await ctx.session.scalars(eligible_users(resource).where(User.id.in_(added)))
        )
        if len(await scoped_users(ctx, resource, record_id, candidates)) != len(added):
            raise invalid_text(gettext_noop("A mentioned user is unavailable for this record"))
        ctx.session.add_all(Mention(comment_id=comment.id, user_id=key) for key in added)
    if removed := existing - ids:
        await ctx.session.execute(
            delete(Mention).where(Mention.comment_id == comment.id, Mention.user_id.in_(removed))
        )
    return added


async def notify(
    ctx: ResourceContext,
    comment: Comment,
    mentions: set[int],
    *,
    new: bool,
    parent: Comment | None = None,
) -> None:
    assert ctx.user is not None
    actor = ctx.user.id
    followers = dict(
        (
            await ctx.session.execute(
                select(Follow.user_id, Follow.level).where(
                    Follow.discussion_id == comment.discussion_id
                )
            )
        )
        .tuples()
        .all()
    )
    for user_id in mentions | ({actor} if new else set[int]()):
        if user_id not in followers:
            ctx.session.add(
                Follow(discussion_id=comment.discussion_id, user_id=user_id, level="mentions")
            )
    recipients = set(mentions)
    if new:
        recipients.update(user_id for user_id, level in followers.items() if level == "all")
        if parent is not None:
            recipients.add(parent.author_id)
    recipients.difference_update(
        {actor}, (user_id for user_id, level in followers.items() if level == "none")
    )
    now = datetime.now(UTC)
    for batch in batched(recipients, 500):
        active = await ctx.session.scalars(select(User.id).where(User.id.in_(batch), User.active))
        ctx.session.add_all(
            Notification(
                discussion_id=comment.discussion_id,
                comment_id=comment.id,
                recipient_id=user_id,
                actor_id=actor,
                created_at=now,
            )
            for user_id in active
        )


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
    # Validate database-incompatible characters before flushing the new row.
    mentions = mention_ids(value.text)
    ctx.session.add(comment)
    await ctx.session.flush()
    if value.attachments:
        await claim_files(ctx, resource, discussion.record_id, comment, value.attachments)
    added = await set_mentions(ctx, resource, discussion.record_id, comment, mentions)
    await notify(ctx, comment, added, new=True, parent=parent)
    await ctx.session.flush()
    hook = getattr(resource.config(ctx, resource.model), "on_comment", None)
    if hook is not None:
        await invoke(hook, ctx, comment)
    return comment


async def edit_comment(
    ctx: ResourceContext, resource: Resource, record_id: str, comment: Comment, text: str
) -> None:
    assert ctx.user is not None
    if ctx.user.id != comment.author_id:
        raise forbidden()
    if comment.deleted:
        raise not_found()
    if not text.strip() and not comment.attachments:
        raise invalid_text(gettext_noop("Enter a comment or attach a file"))
    if text != comment.text:
        added = await set_mentions(ctx, resource, record_id, comment, mention_ids(text))
        comment.text = text
        comment.edited_at = datetime.now(UTC)
        if added:
            await notify(ctx, comment, added, new=False)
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
        await ctx.session.execute(delete(Mention).where(Mention.comment_id == comment.id))
        await ctx.session.execute(delete(Reaction).where(Reaction.comment_id == comment.id))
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


async def set_following(ctx: ResourceContext, discussion: Discussion, level: Level) -> None:
    assert ctx.user is not None
    key = (discussion.id, ctx.user.id)
    follow = await ctx.session.get(Follow, key)
    if follow is None:
        ctx.session.add(Follow(discussion_id=key[0], user_id=key[1], level=level))
    else:
        follow.level = level


async def set_reaction(ctx: ResourceContext, comment: Comment, emoji: str, add: bool) -> None:
    assert ctx.user is not None
    if comment.deleted:
        raise not_found()
    key = (comment.id, emoji, ctx.user.id)
    reaction = await ctx.session.get(Reaction, key)
    if add and reaction is None:
        ctx.session.add(Reaction(comment_id=key[0], emoji=key[1], user_id=key[2]))
    elif not add and reaction is not None:
        await ctx.session.delete(reaction)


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


async def collect_notifications(session: AsyncSession, cutoff: datetime) -> int:
    result = await session.scalars(
        delete(Notification).where(Notification.read_at < cutoff).returning(Notification.id)
    )
    return len(result.all())
