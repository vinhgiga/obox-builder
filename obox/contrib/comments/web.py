import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from pydantic import BaseModel, TypeAdapter, ValidationError
from starlette.responses import JSONResponse, Response

from obox.apps.registry import Route
from obox.contrib.auth import csrf_check
from obox.contrib.comments.queries import feed_page, serialize, thread_page
from obox.contrib.comments.schemas import (
    ID,
    CommentData,
    EditComment,
    FeedPage,
    FeedQuery,
    Following,
    NewComment,
    Person,
    ThreadPage,
    ThreadQuery,
)
from obox.contrib.comments.service import (
    comment_for,
    discussion_for,
    edit_comment,
    post_comment,
    record_key,
    remove_comment,
    set_following,
    set_reaction,
    suggestions,
)
from obox.contrib.files.fields import ACCESS
from obox.contrib.files.web import PREVIEW, file_url, upload_urls
from obox.core.errors import RequestError, forbidden, not_found
from obox.core.i18n import gettext_noop
from obox.web.context import Context
from obox.web.http import body
from obox.web.render import Renderer

FRAGMENT = "X-Obox-Comments-Fragment"
TOKENS = re.compile(r"@\[([0-9]+)\]|https?://[^\s<>\"']+", re.IGNORECASE)
ID_VALUE = TypeAdapter(ID)


def comments_route(route: Route) -> bool:
    return not route.custom and (route.action == "comments" or route.action.startswith("comment_"))


def validation_error(error: ValidationError) -> RequestError:
    issue = error.errors(include_input=False)[0]
    return RequestError(
        422, "INVALID_INPUT", issue["msg"], ".".join(map(str, issue["loc"])) or None
    )


def validated[T: BaseModel](schema: type[T], value: object) -> T:
    try:
        return schema.model_validate(value)
    except ValidationError as error:
        raise validation_error(error) from error


def object_id(raw: str) -> int:
    try:
        return ID_VALUE.validate_python(raw)
    except ValidationError:
        raise not_found() from None


def json_response(schema: BaseModel, status: int = 200) -> JSONResponse:
    return JSONResponse(schema.model_dump(mode="json", by_alias=True), status_code=status)


def segments(text: str, people: dict[str, Person]) -> list[tuple[str, str]]:
    pieces: list[tuple[str, str]] = []
    start = 0
    for match in TOKENS.finditer(text):
        pieces.append(("text", text[start : match.start()]))
        token = match[0]
        if match[1] is not None:
            person = people.get(match[1])
            pieces.append(("mention", f"@{person.username}") if person else ("text", token))
        else:
            url = token.rstrip(".,;:!?)]}")
            pieces.extend([("link", url), ("text", token[len(url) :])])
        start = match.end()
    pieces.append(("text", text[start:]))
    return pieces


async def show_thread(
    route: Route,
    ctx: Context,
    renderer: Renderer,
    record: str,
    query: ThreadQuery,
    page: ThreadPage,
    reactors: dict[int, dict[str, list[str]]],
) -> Response:
    assert route.page is not None
    assert ctx.user is not None
    resource = route.page.resource
    routes = {
        (item.action, item.method): item
        for item in renderer.registry.routes
        if item.page is route.page and item.surface == "html" and comments_route(item)
    }

    def comment_url(action: str, method: str = "GET", **params: object) -> str:
        return ctx.url_for(routes[action, method], item_id=record, **params)

    def attachment_url(file_id: str) -> str:
        return file_url(ctx, resource, "comments", "file_download", file_id=file_id)

    allowed = renderer.registry.settings.comment_reactions
    can_post = ctx.allows(f"{resource.key}.comment")
    filters = {"q": query.q, "status": query.status}
    cursor = page.meta.next_before
    next_query = urlencode({**filters, "before": str(cursor)}) if cursor is not None else ""
    thread_path = ctx.url_for(route, item_id=record)
    urls = (
        upload_urls(ctx, resource, "comments")
        if can_post and renderer.registry.files_enabled and ctx.allows(ACCESS)
        else None
    )
    values: dict[str, Any] = {
        "page": page,
        "query": query,
        "comment_url": comment_url,
        "attachment_url": attachment_url,
        "record_id": record,
        "thread_path": thread_path,
        "thread_url": f"{thread_path}?{urlencode(filters)}",
        "next_url": f"{thread_path}?{next_query}" if next_query else "",
        "can_post": can_post,
        "reactions": allowed,
        "reactors": reactors,
        "preview_types": PREVIEW,
        "segments": segments,
        "upload": {
            "url": urls["create"],
            "urls": urls,
            "record_id": record,
            "actor": ctx.user.id,
            "files": [],
            "max_count": 5,
            "label": gettext_noop("Attachments"),
            "name": "attachments",
            "value": "[]",
        }
        if urls is not None
        else None,
        "csrf": ctx.csrf_token,
    }
    if ctx.request.headers.get(FRAGMENT) == "true":
        return renderer.html(
            await renderer.fragment("obox_comments/thread.html", ctx=ctx, **values), ctx.locale
        )
    return await renderer.page(
        ctx, "obox_comments/thread.html", ctx.locale.gettext("Comments"), route=route, **values
    )


async def run_comments(route: Route, ctx: Context, renderer: Renderer) -> Response:
    registry = renderer.registry
    files = registry.files_enabled
    emoji = registry.settings.comment_reactions
    action = route.action
    if action == "comment_feed":
        resources = {
            item.page.resource.key: item.page.resource
            for item in registry.routes
            if item.action == "comments"
            and not item.custom
            and item.surface == "api"
            and item.page is not None
            and ctx.allows(item.permission)
        }
        query = validated(FeedQuery, dict(ctx.request.query_params))
        return json_response(await feed_page(ctx, resources, query, files=files, emoji=emoji))

    assert route.page is not None
    resource = route.page.resource
    if not ctx.allows(f"{resource.key}.comments"):
        raise forbidden()
    writing = route.method != "GET"
    if writing:
        csrf_check(ctx.csrf_token, ctx.request.headers.get("X-CSRF-Token", ""))
    record = await record_key(ctx, resource, ctx.request.path_params["item_id"], lock=writing)
    if action == "comments":
        page_query = validated(ThreadQuery, dict(ctx.request.query_params))
        page, reactors = await thread_page(
            ctx, resource, record, page_query, files=files, emoji=emoji
        )
        if route.surface == "api":
            return json_response(page)
        return await show_thread(route, ctx, renderer, record, page_query, page, reactors)
    if action == "comment_mentions":
        q = ctx.request.query_params.get("q", "")
        if len(q) > 150 or "\0" in q:
            return JSONResponse([])
        people = await suggestions(ctx, resource, record, q)
        return JSONResponse([person.model_dump() for person in people])

    discussion = await discussion_for(
        ctx, resource, record, create=action in {"comment_create", "comment_follow"}
    )
    if action == "comment_follow":
        assert discussion is not None
        following = validated(Following, await body(ctx.request))
        await set_following(ctx, discussion, following.level)
        return json_response(following)
    if action == "comment_create":
        assert discussion is not None
        new = validated(NewComment, await body(ctx.request))
        if new.attachments and not files:
            raise RequestError(
                422, "INVALID_INPUT", "Comment attachments require the Files app", "attachments"
            )
        comment = await post_comment(ctx, resource, discussion, new)
    else:
        comment = await comment_for(
            ctx, discussion, object_id(ctx.request.path_params["comment_id"])
        )
        if action == "comment_delete":
            await remove_comment(ctx, resource, comment)
            return Response(status_code=204)
        if action == "comment_edit":
            edit = validated(EditComment, await body(ctx.request))
            await edit_comment(ctx, resource, record, comment, edit.text)
        elif action == "comment_reaction":
            reaction = ctx.request.path_params["emoji"]
            if reaction not in emoji:
                raise RequestError(422, "INVALID_INPUT", "This reaction is not allowed", "emoji")
            await set_reaction(ctx, comment, reaction, route.method == "PUT")
            return Response(status_code=204)
        elif action == "comment_resolved":
            if comment.parent_id is not None:
                raise not_found()
            if route.method == "PUT":
                comment.resolved_at = comment.resolved_at or datetime.now(UTC)
            else:
                comment.resolved_at = None
            return Response(status_code=204)

    output = await serialize(ctx, [(comment, record)], files=files, emoji=emoji)
    return json_response(output.data[comment.id], 201 if action == "comment_create" else 200)


def comment_contract(route: Route) -> tuple[Any, dict[str, Any]]:
    action = route.action
    response = {
        "comments": ThreadPage,
        "comment_feed": FeedPage,
        "comment_mentions": list[Person],
        "comment_create": CommentData,
        "comment_edit": CommentData,
        "comment_follow": Following,
    }.get(action)
    parameters: list[dict[str, Any]] = []
    if route.page is not None:
        parameters.append(
            {
                "name": "item_id",
                "in": "path",
                "required": True,
                "schema": TypeAdapter(route.page.resource.pk.python_type).json_schema(),
            }
        )
    for name, schema in [("comment_id", ID_VALUE.json_schema()), ("emoji", {"type": "string"})]:
        if f"{{{name}}}" in route.path:
            parameters.append({"name": name, "in": "path", "required": True, "schema": schema})
    query = {"comments": ThreadQuery, "comment_feed": FeedQuery}.get(action)
    if query:
        for name, field in query.model_json_schema()["properties"].items():
            parameters.append({"name": name, "in": "query", "schema": field})
    elif action == "comment_mentions":
        parameters.append(
            {"name": "q", "in": "query", "schema": {"type": "string", "maxLength": 150}}
        )
    extra: dict[str, Any] = {"parameters": parameters}
    model = {
        "comment_create": NewComment,
        "comment_edit": EditComment,
        "comment_follow": Following,
    }.get(action)
    if model:
        extra["requestBody"] = {
            "required": True,
            "content": {"application/json": {"schema": model.model_json_schema()}},
        }
    return response, extra
