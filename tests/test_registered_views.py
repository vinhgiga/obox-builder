import asyncio
import json
import re
from datetime import UTC, date, datetime, time
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from obox import ModelResource
from obox.api import ModelApi, CrudApi
from obox.conf import settings
from obox.core.exceptions import ImproperlyConfigured
from obox.core.principal import ANONYMOUS, Principal
from obox.db.session import session_scope
from obox.runtime.config import RuntimeConfig
from obox.views.generic import (
    CreateView,
    DeleteView,
    DetailView,
    GridView,
    ModelView,
    UpdateView,
)
from sqlalchemy.orm import Mapped, mapped_column

from tests.runtime import (
    CRUD_OPERATIONS,
    build_runtime,
    configured_obox,
    crud_api,
    declarations,
    model_views,
    resource_for,
    runtime_lifespan,
)
from tests.test_forms_integration import Base, Item, ItemForm, ItemResource, configured


class Actors:
    def __init__(self, app: Any, actor: Any) -> None:
        self.app, self.actor = app, actor

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        scope["user"] = self.actor
        await self.app(scope, receive, send)


def install_views(*targets: type[ModelView] | type[CrudApi]) -> None:
    settings.INSTALLED_APPS = [declarations(*targets, name="tests")]


def test_registration_uses_generic_views_and_preserves_route_names() -> None:
    async def scenario() -> None:
        async with configured():
            item = model_views("item", resource_for(Item))

            class MissingPages(ModelView):
                pass

            class MissingResource(ModelView):
                name = "missing"
                views = [GridView]

            for target, error in (
                (GridView, "ModelView"),
                (model_views("../unsafe", resource_for(Item)), "lowercase identifiers"),
                (MissingPages, "lowercase identifiers"),
                (MissingResource, "ModelResource"),
                (item, "already registered"),
            ):
                config = declarations(item)
                config.views = [item, target]
                with pytest.raises(ImproperlyConfigured, match=error):
                    build_runtime(FastAPI(), RuntimeConfig.from_settings(), app_configs=[config])

            app = FastAPI(openapi_url=None)
            obox = configured_obox(app, declarations(item, crud_api("item", resource_for(Item))))
            assert str(app.url_path_for("obox:views:admin.item.list")) == "/admin/item"
            assert obox._runtime.permissions.keys() >= {
                f"admin.item.{action}"
                for action in ("list", "read", "create", "update", "patch", "delete")
            }

    asyncio.run(scenario())


def test_registered_views_call_form_and_resource_hooks() -> None:
    events: list[tuple[str, int | bool]] = []

    class ItemList(GridView):
        field = ["id", "name"]

    class ItemCreate(CreateView):
        form_class = ItemForm

    class ItemUpdate(UpdateView):
        form_class = ItemForm

    class ItemsResource(ModelResource[Item]):
        model = Item
        readonly_fields = ["quantity"]

        async def perform_create(self, data: dict[str, Any]) -> Item:
            events.append(("save", False))
            return await super().perform_create(data)

        async def perform_update(self, obj: Item, data: dict[str, Any]) -> Item:
            events.append(("save", True))
            return await super().perform_update(obj, data)

        async def can(self, action: str, obj: Item | None, actor: Any) -> bool:
            if action == "delete" and obj is not None:
                events.append(("delete", obj.id))
            return True

    class ItemViews(ModelView):
        name = "item"
        resource = ItemsResource
        views = [ItemList, ItemCreate, ItemUpdate, DetailView, DeleteView]

    class ItemApi(ModelApi):
        name = "item"
        resource = ItemsResource
        operations = CRUD_OPERATIONS

    async def scenario() -> None:
        async with configured():
            app = FastAPI(openapi_url=None)
            app.add_middleware(
                Actors,
                actor=Principal(id=1, is_authenticated=True, is_superuser=True),
            )
            install_views(ItemViews, ItemApi)
            configured_obox(app)
            async with (
                runtime_lifespan(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):
                assert (await client.get("/v0/tests/item")).status_code == 200
                page = await client.get("/tests/item/new")
                assert page.status_code == 200
                assert "Title" in page.text
                assert 'name="quantity"' not in page.text
                token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.text)
                assert token is not None
                data = {"csrfmiddlewaretoken": token[1], "name": "Alpha", "price": "1.00"}
                saved = await client.post("/tests/item/new", data=data)
                assert saved.status_code == 303
                assert (await client.get("/tests/item")).status_code == 200
                assert (await client.get("/tests/item?q=absent")).status_code == 200
                assert (
                    await client.post("/tests/item/1/edit", data={**data, "name": "Beta"})
                ).status_code == 303
                deleted = await client.post(
                    "/tests/item/1/delete", data={"csrfmiddlewaretoken": token[1]}
                )
                assert (deleted.status_code, deleted.headers["location"]) == (
                    303,
                    "/tests/item",
                )
                assert events == [("save", False), ("save", True), ("delete", 1), ("delete", 1)]
                assert (await client.get("/tests/item/1/edit")).status_code == 404

    asyncio.run(scenario())


def test_view_only_actor_sees_readonly_values_and_cannot_change() -> None:
    async def scenario() -> None:
        async with configured():
            async with session_scope() as session:
                await ItemResource(session, ANONYMOUS).create({"name": "original", "price": "1"})
            app = FastAPI(openapi_url=None)
            app.add_middleware(
                Actors,
                actor=Principal(
                    id=1,
                    is_authenticated=True,
                    permissions=frozenset({"admin.item.list"}),
                ),
            )
            configured_obox(app, declarations(model_views("item", ItemResource)))
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                listing = await client.get("/admin/item")
                assert listing.status_code == 200
                assert listing.text.count('class="numeric-cell"') == 6
                assert (await client.get("/admin/item/1")).status_code == 403
                denied = await client.post(
                    "/admin/item/1/edit",
                    data={"name": "changed", "price": "1", "csrfmiddlewaretoken": ""},
                )
                assert denied.status_code == 403

    asyncio.run(scenario())


def test_registered_api_separates_list_and_read_permissions() -> None:
    class HeaderActors:
        def __init__(self, app: Any) -> None:
            self.app = app

        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            headers = dict(scope["headers"])
            permissions = frozenset(headers.get(b"x-permissions", b"").decode().split())
            scope["user"] = Principal(id=1, is_authenticated=True, permissions=permissions)
            await self.app(scope, receive, send)

    async def scenario() -> None:
        async with configured():
            app = FastAPI(openapi_url=None)
            app.add_middleware(HeaderActors)
            configured_obox(app, declarations(crud_api("item", ItemResource)))
            collection = "/v0/admin/item"
            async with (
                runtime_lifespan(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):
                assert (
                    await client.get(collection, headers={"x-permissions": "admin.item.list"})
                ).status_code == 200
                assert (
                    await client.get(collection, headers={"x-permissions": "admin.item.read"})
                ).status_code == 403
                assert (
                    await client.get(
                        collection + "/1", headers={"x-permissions": "admin.item.list"}
                    )
                ).status_code == 403
                assert (
                    await client.get(
                        collection + "/1", headers={"x-permissions": "admin.item.read"}
                    )
                ).status_code == 404

    asyncio.run(scenario())


def test_registered_grid_links_and_pagination() -> None:
    async def scenario() -> None:
        async with configured():
            async with session_scope() as session:
                resource = ItemResource(session, ANONYMOUS)
                for name in ("alpha", "beta", "gamma"):
                    await resource.create({"name": name, "price": "1"})

            class Items(GridView):
                field = ["name"]
                page_size = 2

            class LockedItems(ModelResource[Item]):
                model = Item

                async def can(self, action: str, obj: Item | None, actor: Any) -> bool:
                    return not (action == "delete" and obj is not None and obj.name == "gamma")

            class LockedItemViews(ModelView):
                name = "item"
                resource = LockedItems
                views = [Items, DetailView, CreateView, UpdateView, DeleteView]

            app = FastAPI(openapi_url=None)
            app.add_middleware(
                Actors,
                actor=Principal(id=1, is_authenticated=True, is_superuser=True),
            )
            install_views(LockedItemViews)
            configured_obox(app)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.get("/tests/item")
                assert "alpha" in response.text
                assert "gamma" not in response.text
                assert 'href="/tests/item/1"' in response.text
                assert 'name="q"' in response.text
                assert (await client.post("/tests/item")).status_code == 405
                protected = await client.get("/tests/item/3")
                assert protected.status_code == 200
                assert 'href="/tests/item/3/edit"' in protected.text
                assert 'href="/tests/item/3/delete"' not in protected.text
                assert "gamma" in (await client.get("/tests/item?page=2")).text

    asyncio.run(scenario())


def test_grid_shares_filters_search_and_scope_with_rest() -> None:
    from obox.db.filters import FilterGroup, FilterTerm

    class VisibleItems(ModelResource[Item]):
        model = Item
        fields = ["name", "price", "quantity"]
        search_fields = ["name"]

        def get_queryset(self) -> sa.Select[tuple[Item]]:
            return super().get_queryset().where(Item.name != "private")

    class Items(GridView):
        field = ["name"]
        page_size = 2
        filter = FilterGroup(children=(FilterTerm("quantity", "is", 1),))
        sort = ["-name"]
        group = ["quantity"]

    class ItemViews(ModelView):
        name = "inventory"
        resource = VisibleItems
        views = [Items, DetailView, CreateView, UpdateView, DeleteView]

    class ItemApi(ModelApi):
        name = "inventory"
        resource = VisibleItems
        operations = CRUD_OPERATIONS

    async def scenario() -> None:
        async with configured():
            async with session_scope() as session:
                resource = ItemResource(session, ANONYMOUS)
                for name, quantity in (("alpha", 1), ("alpine", 2), ("beta", 1), ("private", 1)):
                    await resource.create({"name": name, "price": "1", "quantity": quantity})
            app = FastAPI(openapi_url=None)
            app.add_middleware(
                Actors, actor=Principal(id=1, is_authenticated=True, is_superuser=True)
            )
            configured_obox(app, declarations(ItemViews, ItemApi))
            async with (
                runtime_lifespan(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):
                path = "/admin/inventory"
                detail = await client.get("/admin/inventory/1")
                assert detail.status_code == 200
                assert (await client.get("/admin/inventory/1/history")).status_code == 404
                first = await client.get(path)
                assert first.status_code == 200
                assert first.text.index(">beta<") < first.text.index(">alpha<")
                assert "alpine" not in first.text
                assert 'class="group-count">2 records' in first.text
                sort_form = re.search(
                    r'<form[^>]*data-order-query="ordering".*?</form>', first.text, re.DOTALL
                )
                assert sort_form is not None
                assert re.search(r'<option value="name"\s+selected>', sort_form[0])
                assert re.search(r'<option value="-"\s+selected>Descending', sort_form[0])
                group_form = re.search(
                    r'<form[^>]*data-order-query="group".*?</form>', first.text, re.DOTALL
                )
                assert group_form is not None
                assert re.search(r'<option value="quantity"\s+selected>', group_form[0])
                assert "Add subgroup" in group_form[0]
                config = re.search(
                    r'<script type="application/json"\s+data-list-config>(.*?)</script>',
                    first.text,
                    re.DOTALL,
                )
                assert config is not None
                assert json.loads(config[1])["filter"]["children"] == [
                    {"field": "quantity", "op": "is", "value": 1}
                ]
                ungrouped = await client.get(
                    path, params={"filter": "", "ordering": "name", "group": ""}
                )
                assert ungrouped.status_code == 200
                assert ungrouped.text.index(">alpha<") < ungrouped.text.index(">alpine<")
                assert 'class="group-count"' not in ungrouped.text
                group_form = re.search(
                    r'<form[^>]*data-order-query="group".*?</form>', ungrouped.text, re.DOTALL
                )
                assert group_form is not None
                assert "Add group" in group_form[0]
                assert "No field" not in group_form[0]
                response = await client.get("/v0/admin/inventory")
                assert [row["name"] for row in response.json()["items"]] == [
                    "alpha",
                    "alpine",
                    "beta",
                ]
                filter_json = json.dumps(
                    FilterGroup(children=(FilterTerm("quantity", "in", [2]),)).to_dict()
                )
                params = {"q": "alp", "filter": filter_json, "ordering": "-name"}
                grid = await client.get(path, params=params)
                assert grid.status_code == 200
                assert "alpine" in grid.text
                assert "alpha" not in grid.text
                response = await client.get("/v0/admin/inventory", params=params)
                assert [row["name"] for row in response.json()["items"]] == ["alpine"]
                cleared = await client.get(
                    path, params={"filter": "", "group": "price", "page": "2"}
                )
                assert cleared.status_code == 200
                assert 'class="group-count">3 records' in cleared.text
                for invalid in (
                    {"filter": "{"},
                    {"quantity__exact": "1"},
                    {"ordering": "unknown"},
                    {"group": "unknown"},
                    {"q": "alpha " * 11},
                ):
                    assert (await client.get(path, params=invalid)).status_code == 422
                assert (
                    await client.get(path, params={"filter": "", "q": "private"})
                ).status_code == 200
                assert "private" not in (await client.get(path, params={"filter": ""})).text

    asyncio.run(scenario())


def test_grid_displays_default_resource_order() -> None:
    class OrderedItems(ModelResource[Item]):
        model = Item
        ordering_fields = ["name"]
        ordering = [Item.name.desc()]

    class ItemList(GridView):
        field = ["name"]

    class ItemViews(ModelView):
        name = "ordered_items"
        resource = OrderedItems
        views = [ItemList, DetailView, CreateView, UpdateView, DeleteView]

    async def scenario() -> None:
        async with configured():
            async with session_scope() as session:
                resource = ItemResource(session, ANONYMOUS)
                await resource.create({"name": "alpha", "price": "3"})
                await resource.create({"name": "beta", "price": "1"})
            app = FastAPI(openapi_url=None)
            app.add_middleware(
                Actors, actor=Principal(id=1, is_authenticated=True, is_superuser=True)
            )
            configured_obox(app, declarations(ItemViews))
            async with (
                runtime_lifespan(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):
                page = await client.get("/admin/ordered_items")
                assert page.status_code == 200
                assert page.text.index(">beta<") < page.text.index(">alpha<")
                ordering = re.search(
                    r'<form[^>]*data-order-query="ordering".*?</form>', page.text, re.DOTALL
                )
                assert ordering is not None
                assert re.search(r'<option value="name"\s+selected>Name</option>', ordering[0])
                assert re.search(r'<option value="-"\s+selected>Descending</option>', ordering[0])
                cleared = await client.get("/admin/ordered_items", params={"ordering": ""})
                ordering = re.search(
                    r'<form[^>]*data-order-query="ordering".*?</form>', cleared.text, re.DOTALL
                )
                assert ordering is not None
                assert 'value="name" selected' not in ordering[0]

    asyncio.run(scenario())


def test_grid_summaries_cover_filtered_records() -> None:
    class SummaryItems(ModelResource[Item]):
        model = Item
        fields = ["name", "price", "quantity"]
        search_fields = ["name"]

    class SummaryGrid(GridView):
        field = ["name", "price", "quantity"]
        page_size = 1
        summaries = {"price": "sum", "name": "count", "quantity": "max"}

    class ItemViews(ModelView):
        name = "summary"
        resource = SummaryItems
        views = [SummaryGrid, DetailView, CreateView, UpdateView, DeleteView]

    async def scenario() -> None:
        async with configured():
            async with session_scope() as session:
                resource = ItemResource(session, ANONYMOUS)
                await resource.create({"name": "alpha", "price": "1.25", "quantity": 1})
                await resource.create({"name": "beta", "price": "2.75", "quantity": 1})
                await resource.create({"name": "gamma", "price": "8.00", "quantity": 2})
            app = FastAPI(openapi_url=None)
            app.add_middleware(
                Actors, actor=Principal(id=1, is_authenticated=True, is_superuser=True)
            )
            configured_obox(app, declarations(ItemViews))
            async with (
                runtime_lifespan(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):
                response = await client.get("/admin/summary")
                assert response.status_code == 200
                footer = response.text.split('<footer class="grid-footer grid-footer-grid"', 1)[
                    1
                ].split("</footer>", 1)[0]
                assert 'data-grid-footer-field="price"' in footer
                assert re.search(
                    r'grid-footer-summary-label">Sum</span>\s*<output[^>]*>12(?:\.00)?</output>',
                    footer,
                )
                assert re.search(
                    r'grid-footer-summary-label">Count</span>\s*<output[^>]*>3</output>',
                    footer,
                )
                assert re.search(
                    r'grid-footer-summary-label">Maximum</span>\s*<output[^>]*>2</output>',
                    footer,
                )
                assert "data-summary-select" not in response.text
                assert "Download CSV" not in footer
                footer_start = response.text.index('<footer class="grid-footer grid-footer-grid"')
                footer_end = response.text.index("</footer>", footer_start)
                assert footer_end < response.text.index("data-horizontal-scroll")

                fragment = await client.get(
                    "/admin/summary", params={"grid_rows": 1, "page": 2, "q": "a"}
                )
                assert fragment.status_code == 200
                assert fragment.headers["cache-control"] == "private, no-store"
                assert 'data-grid-page="2"' in fragment.text
                assert 'data-grid-total="3"' in fragment.text
                assert 'data-grid-next="http://test/admin/summary?page=3&amp;q=a"' in fragment.text
                assert fragment.text.count("data-grid-row") == 1
                assert 'aria-rowindex="3"' in fragment.text
                assert ">beta<" in fragment.text
                assert "<footer" not in fragment.text
                assert "/admin/summary/2" in fragment.text
                last = await client.get("/admin/summary", params={"grid_rows": 1, "page": 3})
                assert 'data-grid-next=""' in last.text
                assert ">gamma<" in last.text
                missing = await client.get("/admin/summary", params={"grid_rows": 1, "page": 4})
                assert missing.status_code == 404

                filtered = await client.get("/admin/summary", params={"q": "beta"})
                filtered_footer = filtered.text.split(
                    '<footer class="grid-footer grid-footer-grid"', 1
                )[1].split("</footer>", 1)[0]
                assert re.search(
                    r'grid-footer-summary-label">Sum</span>\s*<output[^>]*>2\.75</output>',
                    filtered_footer,
                )
                assert re.search(
                    r'grid-footer-summary-label">Count</span>\s*<output[^>]*>1</output>',
                    filtered_footer,
                )

    asyncio.run(scenario())


def test_grid_displays_default_queryset_order() -> None:
    class OrderedItems(ModelResource[Item]):
        model = Item
        fields = ["name", "price"]
        ordering_fields = ["name", "price"]
        ordering = ["name"]

        def get_queryset(self) -> sa.Select[tuple[Item]]:
            return super().get_queryset().order_by(Item.price.desc())

    class ItemList(GridView):
        field = ["name"]

    class ItemViews(ModelView):
        name = "ordered_items"
        resource = OrderedItems
        views = [ItemList, DetailView, CreateView, UpdateView, DeleteView]

    async def scenario() -> None:
        async with configured():
            async with session_scope() as session:
                resource = ItemResource(session, ANONYMOUS)
                await resource.create({"name": "alpha", "price": "3"})
                await resource.create({"name": "beta", "price": "1"})
            app = FastAPI(openapi_url=None)
            app.add_middleware(
                Actors, actor=Principal(id=1, is_authenticated=True, is_superuser=True)
            )
            configured_obox(app, declarations(ItemViews))
            async with (
                runtime_lifespan(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):
                page = await client.get("/admin/ordered_items")
                assert page.status_code == 200
                assert page.text.index(">alpha<") < page.text.index(">beta<")
                ordering = re.search(
                    r'<form[^>]*data-order-query="ordering".*?</form>', page.text, re.DOTALL
                )
                assert ordering is not None
                assert re.search(r'<option value="price"\s+selected>', ordering[0])
                assert re.search(r'<option value="-"\s+selected>Descending', ordering[0])
                assert 'value="name" selected' not in ordering[0]

    asyncio.run(scenario())


def test_grid_formats_date_and_datetime_columns() -> None:
    class DatedRecord(Base):
        __tablename__ = "v01_registered_view_dated_records"

        id: Mapped[int] = mapped_column(primary_key=True)
        day: Mapped[date] = mapped_column(sa.Date())
        updated: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
        starts_at: Mapped[time] = mapped_column(sa.Time())

    class DatedResource(ModelResource[DatedRecord]):
        model = DatedRecord

    class DatedGrid(GridView):
        field = ["day", "updated", "starts_at"]

    class DatedViews(ModelView):
        name = "dated_records"
        resource = DatedResource
        views = [DatedGrid, DetailView, CreateView, UpdateView, DeleteView]

    async def scenario() -> None:
        async with configured():
            settings.TIME_ZONE = "UTC"
            async with session_scope() as session:
                session.add(
                    DatedRecord(
                        day=date(2022, 3, 16),
                        updated=datetime(2022, 3, 16, 22, 26, 52, 370895, tzinfo=UTC),
                        starts_at=time(13, 5, 59),
                    )
                )
            app = FastAPI(openapi_url=None)
            app.add_middleware(
                Actors, actor=Principal(id=1, is_authenticated=True, is_superuser=True)
            )
            configured_obox(app, declarations(DatedViews))
            async with (
                runtime_lifespan(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):
                page = await client.get("/admin/dated_records")
                assert page.status_code == 200
                assert "Mar 16, 2022" in page.text
                assert "Mar 16, 2022 22:26" in page.text
                assert "13:05" in page.text
                assert ".370895" not in page.text
                assert "+00:00" not in page.text

    asyncio.run(scenario())
