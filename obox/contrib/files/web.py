import os
from datetime import UTC, datetime
from mimetypes import guess_type
from pathlib import Path, PurePosixPath
from uuid import UUID, uuid4

from pydantic import Field, ValidationError
from sqlalchemy import select, update
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from starlette.responses import FileResponse, JSONResponse, Response

from obox.apps.registry import Registry
from obox.apps.routes import Route
from obox.contrib.auth import csrf_check
from obox.contrib.comments.models import Comment, Discussion
from obox.contrib.comments.service import FILE_FIELD, UPLOAD_RULE, record_key
from obox.contrib.files.apps import FILE_ROUTES
from obox.contrib.files.fields import (
    ACCESS,
    CREATE_UPLOAD_PATH,
    IMAGES,
    VIDEOS,
    AttachmentList,
)
from obox.contrib.files.models import File
from obox.contrib.files.service import IDS, blob_path
from obox.core.errors import RequestError, forbidden, not_found
from obox.core.names import url_slug
from obox.query.operators import value_as
from obox.resource.meta import Resource
from obox.schema import Schema
from obox.web.context import Context
from obox.web.http import body

CHUNK_SIZE = 8 * 1024**2
PREVIEW = set(IMAGES.values()) | set(VIDEOS.values())
OCTETS = "application/octet-stream"


class NewUpload(Schema):
    filename: str
    size: int = Field(strict=True, gt=0, le=2**63 - 1)
    record_id: str | None = Field(default=None, alias="recordId")


class RenameUpload(Schema):
    filename: str


def file_url(
    ctx: Context,
    resource: Resource,
    field: str,
    action: str,
    *,
    creating: bool = False,
    file_id: str | None = None,
) -> str:
    app, page = resource.key.split(".", 1)
    return ctx.url_for(
        FILE_ROUTES[creating][action],
        app=url_slug(app),
        resource=url_slug(page),
        field=field,
        **({"file_id": file_id} if file_id is not None else {}),
    )


def upload_urls(
    ctx: Context, resource: Resource, field: str, *, creating: bool = False
) -> dict[str, str]:
    return {
        action.removeprefix("file_"): file_url(
            ctx,
            resource,
            field,
            action,
            creating=creating,
            file_id=None if action == "file_create" else "{file_id}",
        )
        for action in FILE_ROUTES[creating]
    }


def metadata(file: File) -> dict[str, str | int | bool]:
    return {
        "id": str(file.id),
        "filename": file.filename,
        "size": file.size,
        "contentType": file.content_type,
        "offset": file.offset,
        "status": file.status,
        "attached": file.owner_id is not None,
    }


async def display_files(
    ctx: Context,
    resource: Resource,
    name: str,
    value: object,
    record_id: str | None,
    *,
    editing: bool,
) -> list[dict[str, str | int | bool]]:
    if not ctx.allows(ACCESS) or not value:
        return []
    try:
        ids = IDS.validate_python(value)
    except ValidationError:
        return []
    owned = (
        await ctx.session.scalars(
            select(File).where(
                File.id.in_(ids),
                File.table_name == resource.table_name,
                File.field == name,
                File.status == "ready",
            )
        )
    ).all()
    indexed = {}
    for file in owned:
        attached = record_id is not None and file.owner_id == record_id
        own_upload = (
            editing
            and file.owner_id is None
            and file.target_id == record_id
            and ctx.user is not None
            and file.uploader == ctx.user.id
        )
        if attached or own_upload:
            indexed[file.id] = {
                **metadata(file),
                "download": not attached or ctx.allows(f"{resource.key}.read"),
            }
            if not editing:
                indexed[file.id]["url"] = file_url(
                    ctx, resource, resource.public_name(name), "file_download", file_id=str(file.id)
                )
    return [indexed[file_id] for file_id in dict.fromkeys(ids) if file_id in indexed]


def file_type(filename: str, rule: AttachmentList, *, allow_other: bool = False) -> str:
    if (
        not filename.strip()
        or len(filename) > 255
        or filename in {".", ".."}
        or any(
            char in "/\\" or ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF
            for char in filename
        )
    ):
        raise RequestError(422, "INVALID_INPUT", "File name is not allowed", "filename")
    if not rule.types:
        return OCTETS
    result = dict(rule.types).get(PurePosixPath(filename).suffix.lower())
    if result is None and not allow_other:
        raise RequestError(422, "INVALID_INPUT", "File extension is not allowed", "filename")
    return result or guess_type(filename)[0] or OCTETS


def matches_preview(head: bytes, mime: str) -> bool:
    match mime:
        case "image/jpeg":
            return head.startswith(b"\xff\xd8\xff")
        case "image/png":
            return head.startswith(b"\x89PNG\r\n\x1a\n")
        case "image/gif":
            return head[:6] in {b"GIF87a", b"GIF89a"}
        case "image/webp":
            return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
        case "image/avif":
            return head[4:8] == b"ftyp" and head[8:12] in {b"avif", b"avis"}
        case "video/mp4":
            return head[4:8] == b"ftyp" and head[8:12] in {
                b"isom",
                b"iso2",
                b"mp41",
                b"mp42",
                b"avc1",
                b"M4V ",
                b"MSNV",
                b"dash",
            }
        case "video/webm":
            return head.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in head
        case _:
            return True


def write_chunk(path: Path, chunk: bytearray, offset: int, *, final_type: str) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("r+b" if offset else "w+b") as handle:
        if handle.seek(0, 2) < offset:
            raise OSError("Upload file is shorter than its committed offset")
        handle.truncate(offset)
        handle.seek(offset)
        handle.write(chunk)
        handle.flush()
        os.fsync(handle.fileno())
        if final_type not in PREVIEW:
            return True
        handle.seek(0)
        return matches_preview(handle.read(4096), final_type)


async def authorize(
    ctx: Context,
    registry: Registry,
    resource: Resource,
    name: str,
    action: str,
    record_id: str | None,
    *,
    attached: UUID | None = None,
) -> str | None:
    permission = f"{resource.key}.{action}"
    if not ctx.allows(permission) or not any(
        route.permission == permission
        and route.action == action
        and route.page is not None
        and route.page.resource is resource
        for route in registry.routes
    ):
        raise forbidden()
    if action != "read" and name not in resource.schemas[action].model_fields:
        raise not_found()
    if record_id is None:
        return None
    pk = value_as(record_id, resource.pk.python_type, "recordId")
    column = resource.columns[name].attribute
    row = (
        await ctx.session.execute(
            select(resource.pk.attribute, column).where(
                resource.pk.attribute == pk,
                *await resource.scope(ctx),
            )
        )
    ).first()
    if row is None or (attached is not None and attached not in row[1]):
        raise not_found()
    return str(row[0])


async def append_chunk(ctx: Context, file: File, root: Path) -> Response:
    request = ctx.request
    if request.headers.get("Content-Type") != "application/offset+octet-stream":
        raise RequestError(415, "UNSUPPORTED_MEDIA_TYPE", "Use application/offset+octet-stream")
    raw = request.headers.get("Upload-Offset", "")
    if len(raw) > 19 or not raw.isascii() or not raw.isdecimal():
        raise RequestError(422, "INVALID_INPUT", "Send a nonnegative byte offset", "Upload-Offset")
    offset = int(raw)
    conflict = RequestError(409, "CONFLICT", "Upload offset or status has changed")
    if offset != file.offset or file.status != "pending" or file.owner_id is not None:
        raise conflict
    limit = min(CHUNK_SIZE, file.size - offset)
    chunk = bytearray()
    try:
        async for part in request.stream():
            if len(chunk) + len(part) > limit:
                raise RequestError(422, "INVALID_INPUT", "Chunk exceeds the upload limit", "size")
            chunk.extend(part)
    except ClientDisconnect:
        raise conflict from None
    if not chunk:
        raise RequestError(422, "INVALID_INPUT", "Send a nonempty chunk", "size")
    locked = await ctx.session.scalar(
        update(File)
        .where(
            File.id == file.id,
            File.offset == offset,
            File.status == "pending",
            File.owner_id.is_(None),
        )
        .values(offset=offset)
        .returning(File.id)
    )
    if locked is None:
        raise conflict
    end = offset + len(chunk)
    valid = await run_in_threadpool(
        write_chunk,
        blob_path(root, file.id),
        chunk,
        offset,
        final_type=file.content_type if end == file.size else OCTETS,
    )
    file.offset = end
    file.updated_at = datetime.now(UTC)
    if end == file.size:
        file.status = "ready" if valid else "failed"
    if not valid:
        error = RequestError(
            422, "INVALID_INPUT", "Uploaded content does not match the file type", "filename"
        )
        return JSONResponse(error.payload(), status_code=error.status)
    return JSONResponse(metadata(file))


async def file_route(route: Route, ctx: Context, registry: Registry) -> Response:
    params = ctx.request.path_params
    path = f"/{params['app']}/{params['resource']}"
    page = next((page for page in registry.pages if page.path == path), None)
    if page is None or ctx.user is None:
        raise not_found()
    resource = page.resource
    creating = route.path.startswith(CREATE_UPLOAD_PATH)
    field = params["field"]
    comments = (
        not creating
        and field == "comments"
        and registry.comments_enabled
        and resource.config.comments
        and any(
            candidate.page is page and candidate.action == "comments" and not candidate.custom
            for candidate in registry.routes
        )
    )
    if comments:
        name = FILE_FIELD + resource.key
        rule = UPLOAD_RULE
    else:
        if creating:
            name = field
            if name not in resource.schemas["create"].model_fields:
                raise not_found()
        else:
            name = next(
                (name for name in resource.attachments if resource.aliases.get(name) == field), ""
            )
        if name not in resource.attachments or name in resource.hidden:
            raise not_found()
        rule = resource.attachments[name]
    if route.method != "GET":
        csrf_check(ctx.csrf_token, ctx.request.headers.get("X-CSRF-Token", ""))

    async def authorize_comment(target: str | None, file: File | None = None) -> str:
        if target is None:
            raise RequestError(
                422, "INVALID_INPUT", "A comment upload needs a record ID", "recordId"
            )
        if not ctx.allows(f"{resource.key}.comments"):
            raise forbidden()
        if file is None or file.owner_id is None:
            if not ctx.allows(f"{resource.key}.comment"):
                raise forbidden()
        else:
            if route.method != "GET":
                raise not_found()
            comment = await ctx.session.scalar(
                select(Comment)
                .join(Discussion)
                .where(
                    Comment.id == int(file.owner_id),
                    ~Comment.deleted,
                    Discussion.resource == resource.key,
                    Discussion.record_id == target,
                )
            )
            if comment is None or str(file.id) not in comment.attachments:
                raise not_found()
        return await record_key(ctx, resource, target, lock=route.method != "GET")

    if route.action == "file_create":
        raw = NewUpload.model_validate(await body(ctx.request))
        if creating and raw.record_id is not None:
            raise RequestError(422, "INVALID_INPUT", "Omit the record ID for creation", "recordId")
        target = (
            await authorize_comment(raw.record_id)
            if comments
            else await authorize(
                ctx,
                registry,
                resource,
                name,
                "create" if raw.record_id is None else "update",
                raw.record_id,
            )
        )
        mime = file_type(raw.filename, rule, allow_other=comments)
        if raw.size > rule.max_size:
            raise RequestError(422, "INVALID_INPUT", "File exceeds the upload limit", "size")
        file = File(
            id=uuid4(),
            table_name=resource.table_name,
            field=name,
            uploader=ctx.user.id,
            target_id=target,
            filename=raw.filename,
            content_type=mime,
            size=raw.size,
            offset=0,
            status="pending",
            updated_at=datetime.now(UTC),
        )
        ctx.session.add(file)
        return JSONResponse({**metadata(file), "chunkSize": CHUNK_SIZE}, status_code=201)

    try:
        file_id = UUID(params["file_id"])
    except ValueError as error:
        raise not_found() from error
    file = await ctx.session.get(File, file_id)
    if (
        file is None
        or file.table_name != resource.table_name
        or file.field != name
        or file.status in {"retired", "deleting"}
        or (creating and (file.owner_id is not None or file.target_id is not None))
    ):
        raise not_found()
    if comments:
        if file.owner_id is None and file.uploader != ctx.user.id:
            raise not_found()
        await authorize_comment(file.target_id, file)
    elif file.owner_id is None:
        if file.uploader != ctx.user.id:
            raise not_found()
        await authorize(
            ctx,
            registry,
            resource,
            name,
            "create" if file.target_id is None else "update",
            file.target_id,
        )
    else:
        await authorize(
            ctx,
            registry,
            resource,
            name,
            "update" if route.action == "file_rename" else "read",
            file.owner_id,
            attached=file.id,
        )
    if route.action == "file_append":
        return await append_chunk(ctx, file, registry.settings.media_root)
    if route.action == "file_state":
        return JSONResponse({**metadata(file), "chunkSize": CHUNK_SIZE})
    if file.status != "ready":
        raise not_found()
    if route.action == "file_rename":
        raw = RenameUpload.model_validate(await body(ctx.request))
        if file_type(raw.filename, rule, allow_other=comments) != file.content_type:
            raise RequestError(422, "INVALID_INPUT", "Keep the original file type", "filename")
        saved = await ctx.session.scalar(
            update(File)
            .where(
                File.id == file.id,
                File.status == "ready",
                File.owner_id == file.owner_id,
            )
            .values(filename=raw.filename, updated_at=datetime.now(UTC))
            .returning(File.id)
        )
        if saved is None:
            raise not_found()
        return JSONResponse(metadata(file))
    path = blob_path(registry.settings.media_root, file.id)
    if not await run_in_threadpool(path.is_file):
        raise not_found()
    preview = ctx.request.query_params.get("preview") == "1" and file.content_type in PREVIEW
    return FileResponse(
        path,
        filename=file.filename,
        media_type=file.content_type if preview else OCTETS,
        content_disposition_type="inline" if preview else "attachment",
    )


async def serve_file(route: Route, ctx: Context, registry: Registry) -> Response:
    try:
        return await file_route(route, ctx, registry)
    except ValidationError as error:
        issue = error.errors(include_input=False)[0]
        raise RequestError(
            422, "INVALID_INPUT", issue["msg"], ".".join(map(str, issue["loc"]))
        ) from error
