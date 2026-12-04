import asyncio
from typing import Any

import httpx
import pytest
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import PlainTextResponse
from obox import Obox, permission_required
from obox.api import ModelApi
from obox.apps import AppConfig
from obox.conf import settings
from obox.contrib.auth.models import Base as AuthBase
from obox.contrib.auth.models import User
from obox.contrib.auth.passwords import hash_password
from obox.core.exceptions import ImproperlyConfigured
from obox.views.generic import DetailView, GridView, ModelView

from tests.test_auth_api import PASSWORD, issue, login
from tests.test_forms_integration import configured
from tests.test_resources import Items, authenticated_app

INVENTORY_API = "/v0/inventory/item"


class InventoryConfig(AppConfig):
    name = "inventory"
    routes = [Items]


class ItemViews(ModelView):
    name = "stock_items"
    routes = [Items.as_view()]


def test_app_routes_replace_registration_method() -> None:
    config = InventoryConfig("tests")
    assert config.routes == [Items]
    assert not hasattr(config, "register")


def test_installed_app_exposes_shared_resource_views_and_api() -> None:
    async def scenario() -> None:
        async with configured():
            settings.INSTALLED_APPS = [InventoryConfig("tests")]
            app = authenticated_app()
            Obox(app)
            assert INVENTORY_API in app.openapi()["paths"]
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://test",
                    headers={"x-test-user": "admin"},
                ) as client,
            ):
                assert (await client.get("/inventory/item/new")).status_code == 200
                data = {
                    "csrfmiddlewaretoken": client.cookies["csrftoken"],
                    "name": " Alpha ",
                    "price": "1.00",
                }
                assert (
                    "Total must be at least 2."
                    in (await client.post("/inventory/item/new", data=data)).text
                )
                created = await client.post("/inventory/item/new", data={**data, "price": "2.00"})
                assert (created.status_code, created.headers["location"]) == (
                    303,
                    "/inventory/item",
                )
                listing = await client.get(INVENTORY_API)
                assert [item["name"] for item in listing.json()["items"]] == ["alpha"]
                row = listing.json()["items"][0]
                assert "alpha" in (await client.get(f"/inventory/item/{row['id']}/edit")).text

    asyncio.run(scenario())


def test_app_declarations_accept_a_model_view() -> None:
    class ItemPages(ModelView):
        name = "item"
        routes = [Items.as_view(actions=["list", "read"])]

    class Inventory(AppConfig):
        name = "inventory"
        routes = [ItemPages]

    async def scenario() -> None:
        async with configured():
            settings.INSTALLED_APPS = [Inventory("tests")]
            app = authenticated_app()
            Obox(app)
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://test",
                    headers={"x-test-user": "admin"},
                ) as client,
            ):
                assert (await client.get("/inventory/item")).status_code == 200
                assert (await client.get("/inventory/item/new")).status_code == 404
                assert (await client.get(INVENTORY_API)).status_code == 404

    asyncio.run(scenario())


def test_custom_model_view_and_native_router_use_application_prefixes() -> None:
    class ItemDetail(DetailView):
        async def render(self, request: Request, **context: Any) -> PlainTextResponse:
            return PlainTextResponse(context["object"].name)

    router = APIRouter()

    @router.get("/status", name="status")
    async def status() -> dict[str, str]:
        return {"state": "ready"}

    class StockViews(ItemViews):
        routes = [ItemDetail, Items.as_view(), router]

    class StockApi(ModelApi):
        name = "stock_items"
        resource = Items

    class Inventory(AppConfig):
        name = "inventory"
        routes = [StockViews, StockApi]

    async def scenario() -> None:
        async with configured():
            settings.INSTALLED_APPS = [Inventory("tests")]
            app = authenticated_app()
            obox = Obox(app)
            assert "inventory.stock_items.status" in obox._runtime.permissions
            schema = app.openapi()["paths"]
            api_path = "/v0/inventory/stock_items"
            assert set(schema[api_path]) == {"get", "post"}
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://test",
                    headers={"x-test-user": "admin"},
                ) as client,
            ):
                root = "/inventory/stock_items"
                assert (await client.get(f"{root}/new")).status_code == 200
                created = await client.post(
                    f"{root}/new",
                    data={
                        "csrfmiddlewaretoken": client.cookies["csrftoken"],
                        "name": "Alpha",
                        "price": "2.00",
                    },
                )
                assert created.headers["location"] == root
                rest = await client.get(api_path)
                row = rest.json()["items"][0]
                assert (await client.get(f"{root}/{row['id']}")).text == "alpha"
                assert (await client.get(f"{root}/status")).json() == {"state": "ready"}
                assert (
                    await client.get(f"{root}/status", headers={"x-test-user": ""})
                ).status_code == 401
                assert (await client.get(api_path, headers={"x-test-user": ""})).status_code == 401

    asyncio.run(scenario())


def test_token_auth_applies_to_installed_api_routes() -> None:
    router = APIRouter()
    guard = [Depends(permission_required("tests.view_item"))]

    async def status() -> dict[str, str]:
        return {"state": "ready"}

    router.add_api_route("/status", status, methods=["GET"], dependencies=guard)

    class Inventory(AppConfig):
        name = "inventory"
        routes = [Items, router]

    class Shop(AppConfig):
        name = "shop"
        routes = [Items]

    async def scenario() -> None:
        async with configured():
            settings.INSTALLED_APPS = [
                "obox.contrib.auth.apps.AuthConfig",
                Inventory("tests"),
                Shop("obox"),
            ]
            settings.AUTH = {"api_tokens": True, "secure": False}
            app = FastAPI(openapi_url=None)
            app.add_api_route("/inventory/raw", status, methods=["GET"], dependencies=guard)
            obox = Obox(app)
            sessions = obox._runtime.session_factory
            async with app.router.lifespan_context(app):
                async with sessions.kw["bind"].begin() as connection:
                    await connection.run_sync(AuthBase.metadata.create_all)
                async with sessions.begin() as session:
                    session.add(
                        User(
                            username="alice",
                            password_hash=await hash_password(PASSWORD),
                            is_superuser=True,
                        )
                    )
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    await login(client)
                    token = (await issue(client, ["tests.view_item", "inventory.item.list"]))[
                        "token"
                    ]
                async with httpx.AsyncClient(
                    transport=transport,
                    base_url="http://test",
                    headers={"authorization": f"Bearer {token}"},
                ) as bearer:
                    api_path = "/v0/inventory/item"
                    assert (await bearer.get(api_path)).status_code == 200
                    assert (await bearer.get("/v0/shop/item")).status_code == 403
                    assert (await bearer.get("/v0/inventory/status")).status_code == 200
                    assert (await bearer.get("/inventory/item")).status_code == 401
                    assert (await bearer.get("/inventory/raw")).status_code == 401
                    assert (await bearer.post(api_path, json={})).status_code == 403

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"views": [Items, ItemViews]}, "AppConfig.name and AppConfig.routes"),
        ({"routes": [GridView]}, "mapped SQLAlchemy model"),
        ({"routes": ["tests.test_resources.Items"]}, "mapped SQLAlchemy model"),
        ({"apis": [Items]}, "AppConfig.name and AppConfig.routes"),
        ({"ui_prefix": "manage"}, "AppConfig.name and AppConfig.routes"),
        ({"api_prefix": "/{app}"}, "AppConfig.name and AppConfig.routes"),
    ],
)
def test_invalid_declarative_app_configuration_fails_at_startup(
    fields: dict[str, Any], message: str
) -> None:
    async def scenario() -> None:
        async with configured():
            config = type("Inventory", (AppConfig,), fields)
            settings.INSTALLED_APPS = [config("tests")]
            with pytest.raises(ImproperlyConfigured, match=message):
                Obox(authenticated_app())

    asyncio.run(scenario())
