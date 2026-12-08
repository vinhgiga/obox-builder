from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from sqlalchemy import func, select, update
from sqlalchemy.orm import aliased
from starlette.responses import JSONResponse, Response

from obox.apps.registry import Registry, Route
from obox.contrib.auth import csrf_check
from obox.contrib.auth.models import User
from obox.contrib.comments.apps import INBOX
from obox.contrib.comments.models import Comment, Discussion, Notification
from obox.contrib.comments.queries import serialize
from obox.contrib.comments.schemas import PAGE_SIZE, PageMeta
from obox.contrib.comments.service import utc, visible_records
from obox.contrib.comments.web import FRAGMENT, object_id, segments
from obox.core.errors import not_found
from obox.core.i18n import gettext_noop
from obox.web.context import Context
from obox.web.http import navigate
from obox.web.render import Renderer

type InboxRow = tuple[Notification, Discussion, Comment | None, datetime | None]


async def inbox_items(
    ctx: Context, registry: Registry, rows: Sequence[InboxRow]
) -> list[dict[str, Any]]:
    pages = {
        route.page.resource.key: route.page
        for route in registry.routes
        if route.action == "comments"
        and not route.custom
        and route.page is not None
        and ctx.allows(route.permission)
    }
    html = {
        route.page.resource.key
        for route in registry.routes
        if route.action == "comments"
        and not route.custom
        and route.page is not None
        and route.surface == "html"
    }
    read = {
        route.page.resource.key
        for route in registry.routes
        if route.action == "read"
        and route.page is not None
        and route.surface == "html"
        and (route.public or ctx.allows(route.permission))
    }
    by_resource: dict[str, set[str]] = defaultdict(set)
    for _, discussion, _, _ in rows:
        if discussion.resource in pages:
            by_resource[discussion.resource].add(discussion.record_id)
    allowed = {
        (key, pk)
        for key, ids in by_resource.items()
        for pk in await visible_records(ctx, pages[key].resource, ids)
    }
    content = await serialize(
        ctx,
        [
            (comment, discussion.record_id)
            for _, discussion, comment, _ in rows
            if comment is not None
            and not comment.deleted
            and (discussion.resource, discussion.record_id) in allowed
        ],
        files=False,
        emoji=[],
    )
    names = (
        dict(
            (
                await ctx.session.execute(
                    select(User.id, User.username).where(
                        User.id.in_({notice.actor_id for notice, _, _, _ in rows}),
                    )
                )
            )
            .tuples()
            .all()
        )
        if rows
        else {}
    )
    items: list[dict[str, Any]] = []
    for notice, discussion, comment, resolved in rows:
        can_view = (discussion.resource, discussion.record_id) in allowed
        href = ""
        if can_view and discussion.resource in html:
            page = pages[discussion.resource]
            pk = quote(discussion.record_id, safe="")
            base = f"/{page.app.label}/{page.name}/{pk}"
            suffix = "?comments" if discussion.resource in read else "/comments"
            if resolved:
                suffix += "&status=resolved" if "?" in suffix else "?status=resolved"
            href = ctx.url(base + suffix)
        visible = content.data.get(comment.id) if comment is not None else None
        detail = ""
        if visible:
            detail = "".join(text for _, text in segments(visible.text, visible.mentioned))
            if len(detail) > 200:
                detail = f"{detail[:200]}…"
        items.append(
            {
                "id": notice.id,
                "href": href,
                "read": notice.read_at is not None,
                "actor": names.get(notice.actor_id)
                or ctx.locale.gettext(gettext_noop("Deleted user")),
                "created": utc(notice.created_at),
                "available": can_view,
                "visible": visible is not None,
                "detail": detail,
            }
        )
    return items


async def run_inbox(route: Route, ctx: Context, renderer: Renderer) -> Response:
    assert ctx.user is not None
    key = Notification.recipient_id == ctx.user.id
    unread = Notification.read_at.is_(None)
    if route.action == "notification_count":
        count = await ctx.session.scalar(
            select(func.count()).select_from(Notification).where(key, unread)
        )
        return JSONResponse({"unread": count or 0})
    parent = aliased(Comment)
    query = (
        select(
            Notification,
            Discussion,
            Comment,
            func.coalesce(parent.resolved_at, Comment.resolved_at),
        )
        .join(
            Discussion,
            Discussion.id == Notification.discussion_id,
        )
        .outerjoin(Comment, Comment.id == Notification.comment_id)
        .outerjoin(parent, parent.id == Comment.parent_id)
        .where(key)
    )
    url = ctx.url(INBOX)
    if route.method == "POST":
        fragment = ctx.request.headers.get(FRAGMENT) == "true"
        token = (
            ctx.request.headers.get("X-CSRF-Token", "")
            if fragment
            else str((await ctx.request.form()).get("_csrf", ""))
        )
        csrf_check(ctx.csrf_token, token)
        if route.action == "notification_read_all":
            await ctx.session.execute(
                update(Notification).where(key, unread).values(read_at=datetime.now(UTC))
            )
            return JSONResponse({"location": ""}) if fragment else navigate(ctx.request, url)
        notice_id = object_id(ctx.request.path_params["notification_id"])
        row = (
            (await ctx.session.execute(query.where(Notification.id == notice_id)))
            .tuples()
            .one_or_none()
        )
        if row is None:
            raise not_found()
        item = (await inbox_items(ctx, renderer.registry, [row]))[0]
        await ctx.session.execute(
            update(Notification)
            .where(key, unread, Notification.id == notice_id)
            .values(read_at=datetime.now(UTC))
        )
        href = str(item["href"])
        return JSONResponse({"location": href}) if fragment else navigate(ctx.request, href or url)

    before = ctx.request.query_params.get("before")
    if before is not None:
        query = query.where(Notification.id < object_id(before))
    rows = list(
        (await ctx.session.execute(query.order_by(Notification.id.desc()).limit(PAGE_SIZE + 1)))
        .tuples()
        .all()
    )
    meta = PageMeta(next_before=rows[PAGE_SIZE - 1][0].id if len(rows) > PAGE_SIZE else None)
    items = await inbox_items(ctx, renderer.registry, rows[:PAGE_SIZE])
    values: dict[str, Any] = {
        "items": items,
        "inbox_url": url,
        "csrf": ctx.csrf_token,
        "next_url": f"{url}?before={meta.next_before}" if meta.next_before else "",
    }
    if ctx.request.headers.get(FRAGMENT) == "true":
        return renderer.html(
            await renderer.fragment("obox_comments/inbox.html", ctx=ctx, **values), ctx.locale
        )
    return await renderer.page(
        ctx, "obox_comments/inbox.html", ctx.locale.gettext("Notifications"), route=route, **values
    )
