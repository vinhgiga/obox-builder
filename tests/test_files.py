from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI, Request
from obox import ModelResource
from obox.contrib.files import IMAGES, File, Files, attachments
from obox.contrib.files.models import Base as FileBase
from obox.core.principal import Principal
from obox.runtime.config import RuntimeConfig
from obox.runtime.runtime import _Runtime
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from tests.runtime import (
    build_runtime,
    collection_filter,
    crud_api,
    declarations,
    model_views,
    runtime_lifespan,
)
from tests.storage import database
from tests.test_forms_integration import configured


class Base(DeclarativeBase):
    pass


class Document(Base):
    __tablename__ = "file_documents"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(sa.String(50))
    attachments: Mapped[list[File]] = attachments(types=IMAGES)


class Documents(ModelResource[Document]):
    name = "documents"
    model = Document
    fields = ["id", "name", "attachments"]


PNG = b"\x89PNG\r\n\x1a\ncontent"
FILE_FIELDS = {"id", "filename", "size", "contentType", "offset", "status"}


@asynccontextmanager
async def application(tmp_path: Path) -> AsyncIterator[tuple[_Runtime, httpx.AsyncClient]]:

    def principal(request: Request) -> Principal:
        return Principal(
            id=request.headers.get("actor", "1"),
            is_authenticated=True,
            is_superuser=True,
        )

    async with database(tmp_path / "files.sqlite3", (FileBase.metadata, Base.metadata)) as factory:
        app = build_runtime(
            FastAPI(),
            settings=RuntimeConfig(
                session_factory=factory, principal_dependency=principal, secret_key="x" * 32
            ),
            features=[Files(root=tmp_path / "media", models=(Document,))],
            app_configs=[
                declarations(model_views("documents", Documents), crud_api("documents", Documents))
            ],
        )
        async with (
            runtime_lifespan(app.app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app.app),
                base_url="http://test",
                follow_redirects=True,
            ) as client,
        ):
            yield app, client


def test_file_json_contract_across_upload_resume_claim_and_widget(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with configured(), application(tmp_path) as (app, client):
            files = app.feature("files")
            assert isinstance(files, Files)
            form = await client.get("/admin/documents/new")
            token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', form.text)
            assert token is not None
            upload_data = {
                "filename": "sample.png",
                "size": len(PNG),
                "field": "file_documents.attachments",
                "contentType": "image/png",
                "ownerId": None,
            }
            assert (await client.post("/files", json=upload_data)).status_code == 403
            client.headers["X-CSRFToken"] = token[1]
            client.cookies.set("lang_pref", "vi")
            created = await client.post("/files", json=upload_data)
            assert created.status_code == 201, created.text
            upload = created.json()
            assert set(upload) == FILE_FIELDS | {"chunkSize"}
            assert upload["chunkSize"] == 8 * 1024**2
            assert upload["contentType"] == "image/png"
            path = f"/files/{upload['id']}"
            headers = {"content-type": "application/offset+octet-stream", "upload-offset": "0"}
            partial = await client.patch(path, headers=headers, content=PNG[:8])
            assert partial.status_code == 200
            assert set(partial.json()) == FILE_FIELDS
            assert partial.json()["offset"] == 8
            assert partial.json()["status"] == "pending"
            conflict = await client.patch(path, headers=headers, content=PNG[:8])
            assert conflict.status_code == 409
            assert conflict.json()["code"] == "resource_conflict"
            assert conflict.headers["content-type"] == "application/problem+json"
            state = await client.get(path + "/state")
            assert state.status_code == 200
            assert state.json() == partial.json()
            assert state.headers["cache-control"] == "private, no-store"
            assert (await client.get(path + "/state", headers={"actor": "2"})).status_code == 404
            ready = await client.patch(
                path, headers={**headers, "upload-offset": "8"}, content=PNG[8:]
            )
            assert ready.status_code == 200
            assert set(ready.json()) == FILE_FIELDS
            assert ready.json()["status"] == "ready"
            assert ready.json()["offset"] == len(PNG)
            renamed = await client.put(path, json={"filename": "renamed.png"})
            assert renamed.status_code == 200
            assert set(renamed.json()) == FILE_FIELDS
            assert renamed.json()["filename"] == "renamed.png"
            page = await client.get("/admin/documents/new")
            assert page.status_code == 200, page.text
            assert 'name="attachments"' in page.text
            assert "renamed.png" in page.text
            other = await client.get("/admin/documents/new", headers={"actor": "2"})
            assert "renamed.png" not in other.text
            await client.get("/admin/documents/new")
            created_record = await client.post(
                "/admin/documents/new",
                data={
                    "name": "Example",
                    "attachments": upload["id"],
                    "csrfmiddlewaretoken": client.cookies["csrftoken"],
                },
                follow_redirects=False,
            )
            assert created_record.status_code == 303, created_record.text
            client.cookies.clear()
            async with app.uow(
                principal=Principal(id=1, is_authenticated=True, is_superuser=True)
            ) as ctx:
                document = await ctx.session.scalar(
                    sa.select(Document).where(Document.name == "Example")
                )
                assert document is not None
                record_id = str(document.id)
                await Documents(ctx.session, ctx.principal).create({"name": "Empty"})
            for expression, name in [
                ("is_empty", "Empty"),
                ("is_not_empty", "Example"),
            ]:
                filtered = await client.get(
                    "/v0/admin/documents",
                    params={"filter": collection_filter(("attachments", expression, None))},
                )
                assert filtered.status_code == 200, filtered.text
                assert [row["name"] for row in filtered.json()["items"]] == [name]
            for params, code in [
                ({"filter": collection_filter(("attachments", "is", "empty"))}, "invalid_query"),
                ({"ordering": "attachments"}, "invalid_query"),
            ]:
                invalid = await client.get("/v0/admin/documents", params=params)
                assert invalid.status_code == 422
                assert invalid.json()["code"] == code
            reordered = await client.put(
                f"/files/{record_id}/order",
                json={"field": "file_documents.attachments", "ids": [upload["id"]]},
            )
            assert reordered.status_code == 200
            assert reordered.json() == {"ids": [upload["id"]]}
            download = await client.get(path)
            assert download.status_code == 200
            assert download.content == PNG
            assert download.headers["content-type"] == "image/png"
            async with app.uow(
                principal=Principal(id=1, is_authenticated=True, is_superuser=True)
            ) as ctx:
                stored = await ctx.session.get(Document, int(record_id))
                assert stored is not None
                config = files.form_config(Document, "attachments", stored, ctx)
                assert config["files"] == [renamed.json()]
            owned_upload = await client.post(
                "/files",
                json={
                    "filename": "next.png",
                    "size": len(PNG),
                    "field": "file_documents.attachments",
                    "ownerId": record_id,
                },
            )
            assert owned_upload.status_code == 201
            missing_owner = await client.post(
                "/files",
                json={
                    "filename": "next.png",
                    "size": len(PNG),
                    "field": "file_documents.attachments",
                    "ownerId": "99999",
                },
            )
            assert missing_owner.status_code == 404

    asyncio.run(scenario())


@pytest.mark.parametrize("field", ["content_type", "owner_id"])
def test_file_requests_reject_python_field_names(tmp_path: Path, field: str) -> None:

    async def scenario() -> None:
        async with application(tmp_path) as (_, client):
            response = await client.post(
                "/files",
                json={
                    "filename": "sample.png",
                    "size": len(PNG),
                    "field": "file_documents.attachments",
                    field: None if field == "owner_id" else "image/png",
                },
            )
            assert response.status_code == 422

    asyncio.run(scenario())


def test_file_openapi_matches_json_properties(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with application(tmp_path) as (app, _):
            schema = app.app.openapi()
            models = schema["components"]["schemas"]
            assert set(models["NewFile"]["properties"]) == {
                "filename",
                "size",
                "field",
                "contentType",
                "ownerId",
            }
            assert set(models["FileMetadata"]["properties"]) == FILE_FIELDS
            assert set(models["UploadCreated"]["properties"]) == FILE_FIELDS | {"chunkSize"}
            for path, method, status, model in (
                ("/files", "post", "201", "UploadCreated"),
                ("/files/{fid}/state", "get", "200", "FileMetadata"),
                ("/files/{fid}", "patch", "200", "FileMetadata"),
                ("/files/{fid}", "put", "200", "FileMetadata"),
            ):
                response = schema["paths"][path][method]["responses"][status]
                assert response["content"]["application/json"]["schema"] == {
                    "$ref": f"#/components/schemas/{model}"
                }

    asyncio.run(scenario())


def test_failed_upload_returns_problem_and_preserves_state(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with application(tmp_path) as (_, client):
            created = await client.post(
                "/files",
                json={"filename": "invalid.png", "size": 3, "field": "file_documents.attachments"},
            )
            assert created.status_code == 201
            path = f"/files/{created.json()['id']}"
            failed = await client.patch(
                path,
                headers={"content-type": "application/offset+octet-stream", "upload-offset": "0"},
                content=b"bad",
            )
            assert failed.status_code == 409
            assert failed.json()["code"] == "resource_conflict"
            state = (await client.get(path + "/state")).json()
            assert set(state) == FILE_FIELDS
            assert state["contentType"] == "image/png"
            assert state["status"] == "failed"

    asyncio.run(scenario())


def test_file_protocol_headers_and_problems(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with application(tmp_path) as (app, client):
            created = await client.post(
                "/files",
                json={
                    "filename": "test.png",
                    "size": len(PNG),
                    "field": "file_documents.attachments",
                },
            )
            path = f"/files/{created.json()['id']}"
            ready = await client.patch(
                path,
                headers={"content-type": "application/offset+octet-stream", "upload-offset": "0"},
                content=PNG,
            )
            assert ready.status_code == 200
            for url in (path, path + "/state"):
                get = await client.get(url)
                head = await client.head(url)
                assert get.status_code == head.status_code == 200
                assert head.content == b""
                for name in ("content-type", "content-length", "cache-control", "etag"):
                    assert head.headers.get(name) == get.headers.get(name)
                denied = await client.head(url, headers={"actor": "2"})
                assert denied.status_code == 404
                assert denied.content == b""
            options = await client.options(path)
            assert options.status_code == 204
            assert set(options.headers["allow"].split(", ")) == {
                "GET",
                "HEAD",
                "PATCH",
                "PUT",
                "OPTIONS",
            }
            invalid = await client.post("/files", json={"filename": "bad"})
            assert invalid.status_code == 422
            problem = invalid.json()
            assert problem["traceId"] == invalid.headers["x-request-id"]
            assert invalid.headers["content-type"] == "application/problem+json"
            assert invalid.headers["cache-control"] == "private, no-store"
            assert problem["errors"][0]["pointer"].startswith("#/")
            schema = app.app.openapi()
            assert (
                "application/json"
                in schema["paths"]["/files"]["post"]["responses"]["422"]["content"]
            )

    asyncio.run(scenario())
