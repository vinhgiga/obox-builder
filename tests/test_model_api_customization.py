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
from obox.api import ModelApi, action
from obox.core.exceptions import ImproperlyConfigured, NotFound, PermissionDenied
from obox.core.principal import Principal
from obox.db.engine import default_session_factory
from obox.runtime.context import Context
from obox.web.dependencies import PUBLIC, api_context
from obox.web.identity import get_principal
from obox.web.schemas import ApiRequest, ApiResponse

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

    class ItemApi(ModelApi[Item]):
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


def test_model_actions_use_fastapi_types_and_model_policies() -> None:
    def require_feature(request: Request) -> None:
        if request.headers.get("x-test-feature") != "enabled":
            raise PermissionDenied("Feature disabled.")

    class BaseApi(ModelApi[Item]):
        @action("GET", "/sync", permission=PUBLIC)
        def sync(self, ctx: Context) -> dict[str, bool]:
            return {"authenticated": ctx.principal.is_authenticated}

        @action("GET", "/removed", permission=PUBLIC)
        def removed(self) -> None:
            pass

    class ItemApi(BaseApi):
        resource = Items
        removed = None  # type: ignore[assignment]

        @action("POST", "/sync", permission=(SYNC, RUN_SYNC), status_code=202, name="run-sync")
        async def enqueue(
            self, data: SyncInput, ctx: Context, factor: Annotated[int, Query(ge=1)]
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
            app.include_router(
                ItemApi().build_resource_router(ITEMS, Items(), permission_prefix="admin.item"),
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
                assert (await client.head(path)).content == b""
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
                assert response.headers["cache-control"] == "private, no-store"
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
                paths = app.openapi()["paths"]
                assert ITEMS + "/removed" not in paths
                operation = paths[path]["post"]
                assert operation["tags"] == ["item"]
                assert "404" in operation["responses"]
                assert [parameter["name"] for parameter in operation["parameters"]] == ["factor"]
                assert operation["requestBody"]["content"]["application/json"]["schema"][
                    "$ref"
                ].endswith("/SyncInput")

    asyncio.run(scenario())


def test_router_builds_use_their_own_resource() -> None:
    class ItemApi(ModelApi[Item]):
        resource = Items

    class CompactItems(ModelResource[Item]):
        model = Item
        fields = ["name"]

        def prepare_write(
            self, values: dict[str, Any], obj: Item | None, actor: Any
        ) -> dict[str, Any]:
            return {**values, "price": Decimal("2")} if obj is None else values

    async def scenario() -> None:
        async with configured():
            app = FastAPI(openapi_url=None)
            Obox(app)
            app.dependency_overrides[get_principal] = resolve
            api = ItemApi()
            app.include_router(ItemApi.as_router("/first"))
            app.include_router(api.build_resource_router("/second", CompactItems()))
            assert vars(api) == {}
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


def test_crud_api_uses_its_create_schema_and_links_to_the_record() -> None:
    class ItemCreate(ApiRequest):
        name: str
        price: Decimal

    class ItemApi(ModelApi[Item]):
        resource = Items
        create_schema = ItemCreate

    async def scenario() -> None:
        async with configured():
            app = FastAPI(openapi_url=None)
            Obox(app)
            app.include_router(
                ItemApi().build_resource_router(ITEMS, Items(), permission_prefix="admin.item")
            )
            app.dependency_overrides[get_principal] = resolve
            assert set(app.openapi()["paths"]) == {ITEMS, ITEMS + "/{id}", ITEMS + ":groups"}
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"x-test-permissions": "admin.item.create"},
            ) as client:
                created = await client.post(ITEMS, json={"name": "only", "price": "2"})
                assert created.status_code == 201
                assert created.headers["Location"] == f"{ITEMS}/{created.json()['id']}"

    asyncio.run(scenario())


def test_model_api_router_validates_its_resource_and_prefix() -> None:
    with pytest.raises(ImproperlyConfigured, match="ModelResource"):
        ModelApi.as_router("/missing")

    class ItemsApi(ModelApi[Item]):
        resource = Items

    with pytest.raises(ImproperlyConfigured, match="absolute API prefix"):
        ItemsApi.as_router("items")


def test_public_write_configuration_is_rejected() -> None:
    with pytest.raises(ImproperlyConfigured, match="Removed ModelApi options: permissions"):
        type("Unsafe", (ModelApi,), {"permissions": {"delete": PUBLIC}})


def test_invalid_model_api_routes_and_error_policies_are_rejected() -> None:
    with pytest.raises(ImproperlyConfigured, match=r"PUBLIC.*GET and HEAD"):
        action("POST", "/unsafe", permission=PUBLIC)
    with pytest.raises(ImproperlyConfigured, match="Invalid ModelApi route path"):
        action("GET", "/{id:no_such_converter}", permission=PUBLIC)
    with pytest.raises(
        ImproperlyConfigured, match="Removed ModelApi options: error_status_overrides"
    ):
        type("Invalid", (ModelApi,), {"error_status_overrides": {NotFound: 200}})

    class ConflictingApi(ModelApi[Item]):
        resource = Items

        @action("GET", "/{alias}", permission=PUBLIC)
        def lookup(self, alias: int) -> int:
            return alias

    with pytest.raises(ImproperlyConfigured, match="Duplicate API route"):
        ConflictingApi.as_router("/items")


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
def test_model_action_and_commit_callback_typing(tmp_path: Path, checker: str) -> None:
    source = tmp_path / "model_api_types.py"
    example = """
from typing import assert_type
from obox import ModelResource
from obox.api import PUBLIC, Context, ModelApi, action

class Items(ModelApi[int]):
    @action("GET", "/status", permission=PUBLIC)
    async def status(self, ctx: Context, count: int) -> str:
        return str(count)

def notify(record_id: int, *, subject: str) -> None:
    pass

async def run(ctx: Context, resource: ModelResource[int]) -> None:
    assert_type(await Items().status(ctx, 1), str)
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
        + '    await Items().status(ctx, "bad")\n'
        + '    ctx.on_commit(notify, "bad", subject="deleted")\n'
        + "    resource.on_commit(notify, 1, subject=2)\n"
    )
    result = subprocess.run([*command, str(source)], capture_output=True, text=True, check=False)  # noqa: S603
    assert result.returncode != 0
    diagnostics = os.path.normcase(result.stdout)
    first_invalid_line = example.count("\n") + 1
    for line in range(first_invalid_line, first_invalid_line + 3):
        assert os.path.normcase(f"{source}:{line}:") in diagnostics, result.stdout
