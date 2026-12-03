from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

import httpx
import pytest
from fastapi import APIRouter, Depends, FastAPI, Query, Request
from obox import ModelResource, Obox
from obox.api import ModelApi
from obox.apps import AppConfig
from obox.conf import settings
from obox.core.exceptions import ImproperlyConfigured, NotFound, PermissionDenied
from obox.core.principal import Principal
from obox.db.engine import default_session_factory
from obox.runtime.context import Context
from obox.views.generic import CreateView, ModelView
from obox.web.dependencies import PUBLIC, api_context
from obox.web.identity import get_principal
from obox.web.schemas import ApiRequest, ApiResponse
from pydantic import Field
from sqlalchemy import select

from tests.test_forms_integration import Item, configured
from tests.test_resources import Items

ARCHIVE = "catalog.item.archive"
SYNC = "catalog.item.sync"
RUN_SYNC = "catalog.item.run_sync"
ITEMS = "/v0/admin/item"


def resolve(request: Request) -> Principal:
    permissions = frozenset(request.headers.get("x-test-permissions", "").split())
    return Principal(id=1, is_authenticated=bool(permissions), permissions=permissions)


class SyncInput(ApiRequest):
    count: int


class SyncResult(ApiResponse):
    total: int


def test_crud_scopes_data_and_native_routes_set_custom_permissions() -> None:
    class PublicItems(Items):
        group_fields = ["quantity"]

    class ItemApi(ModelApi):
        resource = PublicItems

    class ArchiveItems(Items):
        async def can(self, action: str, obj: Item | None, actor: Principal) -> bool:
            return action == "delete" and obj is not None and obj.name != "keep"

    router = APIRouter()

    @router.delete("/archive/{id}", status_code=204)
    async def archive_item(
        id: int, ctx: Annotated[Context, Depends(api_context(permission=ARCHIVE, csrf=True))]
    ) -> None:
        resource = ArchiveItems(ctx.session, ctx.principal)
        await resource.destroy(await resource.get_object(id, action=None))

    async def scenario() -> None:
        async with configured():
            app = FastAPI(openapi_url=None)
            obox = Obox(app)
            app.dependency_overrides[get_principal] = resolve
            app.include_router(ItemApi.as_router(ITEMS))
            app.include_router(router)
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):
                async with default_session_factory().begin() as session:
                    session.add_all(
                        Item(id=i, name=name, price=Decimal("2"), quantity=i)
                        for i, name in enumerate(("public", "private", "keep"), 1)
                    )
                assert (await client.get(ITEMS)).status_code == 401
                viewer = {"x-test-permissions": "tests.view_item"}
                response = await client.get(ITEMS, headers=viewer)
                assert response.status_code == 200
                assert {row["name"] for row in response.json()["items"]} == {"public", "keep"}
                assert (await client.head(ITEMS, headers=viewer)).status_code == 200
                assert (await client.get(f"{ITEMS}/1", headers=viewer)).json()["name"] == "public"
                assert (await client.get(f"{ITEMS}/2", headers=viewer)).status_code == 404
                groups = await client.get(
                    ITEMS + ":groups", params={"group": "quantity"}, headers=viewer
                )
                assert groups.status_code == 200
                assert {row["key"]["quantity"] for row in groups.json()["items"]} == {1, 3}
                assert (
                    await client.patch(f"{ITEMS}/1", json={}, headers=viewer)
                ).status_code == 403
                assert (await client.delete(f"{ITEMS}/1")).status_code == 401

                assert (
                    await client.delete(
                        "/archive/1", headers={"x-test-permissions": "tests.delete_item"}
                    )
                ).status_code == 403
                archive = {"x-test-permissions": ARCHIVE}
                assert (await client.delete(f"{ITEMS}/1", headers=archive)).status_code == 403
                assert (await client.delete("/archive/3", headers=archive)).status_code == 403
                assert (await client.delete("/archive/1", headers=archive)).status_code == 204
                assert ARCHIVE in obox._runtime.permissions

    asyncio.run(scenario())


def test_native_router_uses_fastapi_validation_and_obox_policy() -> None:
    router = APIRouter(prefix=ITEMS)

    @router.get("/sync")
    async def sync(
        ctx: Annotated[Context, Depends(api_context(permission=PUBLIC))],
    ) -> dict[str, bool]:
        return {"authenticated": ctx.principal.is_authenticated}

    @router.post("/sync", status_code=202, name="run-sync")
    async def enqueue(
        data: SyncInput,
        ctx: Annotated[Context, Depends(api_context(permission=(SYNC, RUN_SYNC), csrf=True))],
        factor: Annotated[int, Query(ge=1)],
    ) -> SyncResult:
        if data.count < 0:
            raise NotFound("Unavailable.")
        assert ctx.source == "api"
        return SyncResult(total=data.count * factor)

    async def scenario() -> None:
        async with configured():
            app = FastAPI(openapi_url=None)
            obox = Obox(app)
            app.dependency_overrides[get_principal] = resolve
            app.include_router(router)
            path = ITEMS + "/sync"
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):
                assert (await client.get(path)).json() == {"authenticated": False}
                assert (await client.get(path, headers={"x-test-permissions": SYNC})).json() == {
                    "authenticated": True
                }
                for permissions, status in (("", 401), (SYNC, 403), (RUN_SYNC, 403)):
                    response = await client.post(
                        path,
                        json={"count": 2},
                        headers={"x-test-permissions": permissions},
                        params={"factor": 3},
                    )
                    assert response.status_code == status
                both = {"x-test-permissions": f"{SYNC} {RUN_SYNC}"}
                response = await client.post(
                    path, json={"count": 2}, headers=both, params={"factor": 3}
                )
                assert response.status_code == 202
                assert response.json() == {"total": 6}
                invalid = await client.post(
                    path, json={"count": 2}, headers=both, params={"factor": 0}
                )
                assert invalid.status_code == 422
                problem = await client.post(
                    path, json={"count": -1}, headers=both, params={"factor": 1}
                )
                assert problem.status_code == 404
                assert problem.headers["content-type"] == "application/problem+json"
                client.cookies.set("session", "present")
                denied = await client.post(
                    path, json={"count": 2}, headers=both, params={"factor": 1}
                )
                assert denied.status_code == 403
                assert {SYNC, RUN_SYNC} <= obox._runtime.permissions.keys()
                assert app.url_path_for("run-sync") == path
                operation = app.openapi()["paths"][path]["post"]
                assert [parameter["name"] for parameter in operation["parameters"]] == ["factor"]
                assert operation["requestBody"]["content"]["application/json"]["schema"][
                    "$ref"
                ].endswith("/SyncInput")
                assert operation["responses"]["202"]["content"]["application/json"]["schema"][
                    "$ref"
                ].endswith("/SyncResult")

    asyncio.run(scenario())


def test_model_api_groups_native_actions_and_generated_routes() -> None:
    def require_feature(request: Request) -> None:
        if request.headers.get("x-test-feature") != "enabled":
            raise PermissionDenied("Feature disabled.")

    actions = APIRouter()

    @actions.get("/sync")
    async def status(
        ctx: Annotated[Context, Depends(api_context(permission=PUBLIC))],
    ) -> dict[str, bool]:
        return {"authenticated": ctx.principal.is_authenticated}

    @actions.post("/sync", status_code=202, name="run-sync")
    async def enqueue(
        data: SyncInput,
        ctx: Annotated[Context, Depends(api_context(permission=(SYNC, RUN_SYNC), csrf=True))],
        factor: Annotated[int, Query(ge=1)],
    ) -> SyncResult:
        if data.count < 0:
            raise NotFound("Unavailable.")
        assert ctx.source == "api"
        return SyncResult(total=data.count * factor)

    @actions.patch("/{id}", status_code=202, name="custom-update")
    async def update(
        id: int,
        data: SyncInput,
        ctx: Annotated[Context, Depends(api_context(permission="admin.item.patch", csrf=True))],
    ) -> SyncResult:
        return SyncResult(total=id * data.count)

    class ItemApi(ModelApi):
        resource = Items
        operations = ["retrieve"]
        router = actions

    async def scenario() -> None:
        async with configured():
            app = FastAPI(openapi_url=None)
            obox = Obox(app)
            app.dependency_overrides[get_principal] = resolve
            app.include_router(
                ItemApi.as_router(ITEMS, permission_prefix="admin.item"),
                dependencies=[Depends(require_feature)],
            )
            path = ITEMS + "/sync"
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):
                assert (await client.get(path)).status_code == 403
                client.headers["x-test-feature"] = "enabled"
                assert (await client.get(path)).json() == {"authenticated": False}
                assert (await client.get(path, headers={"x-test-permissions": SYNC})).json() == {
                    "authenticated": True
                }
                for permissions, status in (("", 401), (SYNC, 403), (RUN_SYNC, 403)):
                    response = await client.post(
                        path,
                        json={"count": 2},
                        params={"factor": 3},
                        headers={"x-test-permissions": permissions},
                    )
                    assert response.status_code == status
                both = {"x-test-permissions": f"{SYNC} {RUN_SYNC}"}
                response = await client.post(
                    path, json={"count": 2}, params={"factor": 3}, headers=both
                )
                assert response.status_code == 202
                assert response.json() == {"total": 6}
                assert (
                    await client.post(path, json={"count": 2}, params={"factor": 0}, headers=both)
                ).status_code == 422
                problem = await client.post(
                    path, json={"count": -1}, params={"factor": 1}, headers=both
                )
                assert problem.status_code == 404
                assert problem.headers["content-type"] == "application/problem+json"
                assert (
                    await client.get(
                        f"{ITEMS}/100", headers={"x-test-permissions": "admin.item.read"}
                    )
                ).status_code == 404
                client.cookies.set("session", "present")
                assert (
                    await client.post(path, json={"count": 2}, params={"factor": 1}, headers=both)
                ).status_code == 403

                assert {SYNC, RUN_SYNC} <= obox._runtime.permissions.keys()
                assert app.url_path_for("run-sync") == path
                assert app.url_path_for(f"obox:api:{ITEMS}:retrieve", id=100) == f"{ITEMS}/100"
                client.cookies.clear()
                updated = await client.patch(
                    f"{ITEMS}/3",
                    json={"count": 2},
                    headers={"x-test-permissions": "admin.item.patch"},
                )
                assert updated.status_code == 202
                assert updated.json() == {"total": 6}
                paths = app.openapi()["paths"]
                assert set(paths[f"{ITEMS}/{{id}}"]) == {"get", "patch"}
                operation = paths[path]["post"]
                assert operation["tags"] == ["item"]
                assert [parameter["name"] for parameter in operation["parameters"]] == ["factor"]
                assert operation["requestBody"]["content"]["application/json"]["schema"][
                    "$ref"
                ].endswith("/SyncInput")

    asyncio.run(scenario())


def test_router_builds_use_their_own_resource() -> None:
    class ItemApi(ModelApi):
        resource = Items

    class CompactItems(ModelResource[Item]):
        model = Item
        fields = ["name"]

        def prepare_write(
            self, values: dict[str, Any], obj: Item | None, actor: Any
        ) -> dict[str, Any]:
            return {**values, "price": Decimal("2")} if obj is None else values

    class CompactApi(ModelApi):
        resource = CompactItems

    async def scenario() -> None:
        async with configured():
            app = FastAPI(openapi_url=None)
            Obox(app)
            app.dependency_overrides[get_principal] = resolve
            app.include_router(ItemApi.as_router("/first"))
            app.include_router(CompactApi.as_router("/second"))
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://test",
                    headers={"x-test-permissions": "tests.view_item"},
                ) as client,
            ):
                async with default_session_factory().begin() as session:
                    session.add(Item(id=1, name="one", price=Decimal("2")))
                assert (await client.get("/first/1")).json()["id"] == 1
                assert (await client.get("/second/1")).json() == {"name": "one"}

    asyncio.run(scenario())


@pytest.mark.parametrize("review", [False, True])
def test_create_only_api_and_form_do_not_expose_submissions(review: bool) -> None:
    class SurveyAnswer(ApiRequest):
        name: str = Field(validation_alias="answer", min_length=2)
        price: Decimal

    class Intake(ModelResource[Item]):
        model = Item
        schema = SurveyAnswer

    class Review(ModelResource[Item]):
        model = Item
        fields = ["id", "name"]

    class SubmissionApi(ModelApi):
        name = "submission"
        resource = Intake
        operations = ["create"]
        return_record = False if review else None

    class ReviewApi(ModelApi):
        name = "submission"
        resource = Review
        operations = ["list", "retrieve"]

    class Submit(CreateView[Item]):
        resource = Intake
        success_url = "/tests/thanks"

    class SurveyViews(ModelView):
        name = "submission"
        views = [Submit]

    class Surveys(AppConfig):
        name = "tests"
        routes = [SurveyViews, SubmissionApi, *([ReviewApi] if review else [])]

    async def scenario() -> None:
        async with configured():
            settings.INSTALLED_APPS = [Surveys("tests")]
            app = FastAPI()
            Obox(app)
            app.dependency_overrides[get_principal] = resolve
            path = "/v0/tests/submission"
            form = "/tests/submission/new"
            grant = {"x-test-permissions": "tests.submission.create"}
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):
                assert (
                    await client.post(path, json={"answer": "one", "price": "2"})
                ).status_code == 401
                created = await client.post(
                    path, headers=grant, json={"answer": "one", "price": "2"}
                )
                assert created.status_code == 204
                assert created.content == b""
                assert "Location" not in created.headers
                assert (await client.get(path + "/1", headers=grant)).status_code == (
                    403 if review else 404
                )
                invalid = await client.post(path, headers=grant, json={"answer": "x", "price": "2"})
                assert invalid.status_code == 422
                assert invalid.json()["errors"][0]["pointer"] == "#/answer"
                assert (
                    await client.post(
                        path, headers=grant, json={"answer": "one", "price": "2", "quantity": 10}
                    )
                ).status_code == 422
                paths = app.openapi()["paths"]
                assert set(paths[path]) == ({"get", "post"} if review else {"post"})
                assert path + ":groups" not in paths
                assert "content" not in paths[path]["post"]["responses"]["204"]
                if review:
                    read = await client.get(
                        path + "/1", headers={"x-test-permissions": "tests.submission.read"}
                    )
                    assert read.json() == {"id": 1, "name": "one"}
                assert (await client.get(form, headers=grant)).status_code == 200
                submitted = await client.post(
                    form,
                    headers=grant,
                    data={
                        "csrfmiddlewaretoken": client.cookies["csrftoken"],
                        "name": "two",
                        "price": "2",
                    },
                )
                assert submitted.status_code == 303
                assert submitted.headers["Location"] == "/tests/thanks"
                assert (await client.get("/tests/submission", headers=grant)).status_code == 404
                async with default_session_factory()() as session:
                    names = await session.scalars(select(Item.name).order_by(Item.id))
                    assert names.all() == ["one", "two"]

    asyncio.run(scenario())


def test_returning_writes_require_read_access_to_committed_record() -> None:
    class ItemApi(ModelApi):
        resource = Items

    async def scenario() -> None:
        async with configured():
            app = FastAPI()
            Obox(app)
            app.include_router(ItemApi.as_router(ITEMS, permission_prefix="admin.item"))
            app.dependency_overrides[get_principal] = resolve
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):
                for name, grants, code in (
                    ("only", "admin.item.create", 403),
                    ("private", "admin.item.create admin.item.read", 404),
                    ("visible", "admin.item.create admin.item.read", 201),
                ):
                    result = await client.post(
                        ITEMS,
                        json={"name": name, "price": "2"},
                        headers={"x-test-permissions": grants},
                    )
                    assert result.status_code == code, result.text
                assert result.headers["Location"] == f"{ITEMS}/{result.json()['id']}"
                async with default_session_factory()() as session:
                    assert (await session.scalars(select(Item.name))).all() == ["visible"]

    asyncio.run(scenario())


def test_model_api_router_validates_its_declarations_and_prefix() -> None:
    with pytest.raises(ImproperlyConfigured, match=r"ModelApi\.resource"):
        ModelApi.as_router("/missing")

    class ItemsApi(ModelApi):
        resource = Items

    with pytest.raises(ImproperlyConfigured, match="absolute API prefix"):
        ItemsApi.as_router("items")

    actions = APIRouter()

    @actions.get("/{alias}")
    def lookup(alias: int) -> int:
        return alias

    class ConflictingApi(ModelApi):
        resource = Items
        router = actions

    with pytest.raises(ImproperlyConfigured, match="Duplicate API route"):
        ConflictingApi.as_router("/items")


def test_registered_model_apis_cannot_share_an_operation() -> None:
    class ItemsApi(ModelApi):
        name = "item"
        resource = Items
        operations = ["list"]

    class ConflictingApi(ItemsApi):
        pass

    class Inventory(AppConfig):
        name = "tests"
        routes = [ItemsApi, ConflictingApi]

    async def scenario() -> None:
        async with configured():
            settings.INSTALLED_APPS = [Inventory("tests")]
            app = FastAPI()
            Obox(app)
            with pytest.raises(ImproperlyConfigured, match="Duplicate API route: GET"):
                async with app.router.lifespan_context(app):
                    pytest.fail("Overlapping operations passed the route audit.")

    asyncio.run(scenario())


def test_native_public_policy_audit_rejects_writes() -> None:
    async def scenario() -> None:
        async with configured():
            app = FastAPI(openapi_url=None)
            Obox(app)

            @app.post("/unsafe", dependencies=[Depends(api_context(permission=PUBLIC))])
            async def post() -> None:
                pass

            with pytest.raises(ImproperlyConfigured, match=r"PUBLIC.*GET and HEAD"):
                async with app.router.lifespan_context(app):
                    pytest.fail("Unsafe route passed the audit.")

    asyncio.run(scenario())


@pytest.mark.parametrize("checker", ["mypy", "pyright"])
def test_native_action_and_commit_callback_typing(tmp_path: Path, checker: str) -> None:
    source = tmp_path / "model_api_types.py"
    example = """
from typing import Annotated, assert_type
from fastapi import APIRouter, Depends
from obox import ModelResource
from obox.api import PUBLIC, Context, api_context

router = APIRouter()

@router.get("/status")
async def status(
    ctx: Annotated[Context, Depends(api_context(permission=PUBLIC))], count: int
) -> str:
    return str(count)

def notify(record_id: int, *, subject: str) -> None:
    pass

async def run(ctx: Context, resource: ModelResource[int]) -> None:
    assert_type(await status(ctx, 1), str)
    ctx.on_commit(notify, 1, subject="deleted")
    resource.on_commit(notify, 1, subject="deleted")
"""
    source.write_text(example)
    command = [sys.executable, "-m", checker]
    if checker == "mypy":
        command += ["--strict", "--no-incremental"]
    result = subprocess.run([*command, str(source)], capture_output=True, text=True, check=False)  # noqa: S603
    assert result.returncode == 0, result.stdout + result.stderr
    source.write_text(
        example
        + '    await status(ctx, "bad")\n'
        + '    ctx.on_commit(notify, "bad", subject="deleted")\n'
        + "    resource.on_commit(notify, 1, subject=2)\n"
    )
    result = subprocess.run([*command, str(source)], capture_output=True, text=True, check=False)  # noqa: S603
    assert result.returncode != 0
    diagnostics = os.path.normcase(result.stdout)
    first_invalid_line = example.count("\n") + 1
    for line in range(first_invalid_line, first_invalid_line + 3):
        assert os.path.normcase(f"{source}:{line}:") in diagnostics, result.stdout
