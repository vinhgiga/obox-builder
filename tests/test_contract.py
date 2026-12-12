from html import unescape
from unittest.mock import Mock

import httpx
import pytest
from obox import (
    AppConfig,
    CreateView,
    DetailView,
    GridView,
    Html,
    ModelResource,
    ModelView,
    Obox,
    Schema,
    action,
    computed,
    field,
)
from obox.apps.registry import ModelRoute, Registry
from obox.conf import Settings
from obox.core.errors import RequestError
from pydantic import Field

from tests.conftest import serve
from tests.fixture_app.apps import FixtureConfig
from tests.fixture_app.models import Kit, Notice
from tests.test_foundation import login


class Titles(Schema):
    title_text: str = Field(alias="headline")


class Recent(GridView):
    schema = Titles
    fields = ["title_text", "actions"]
    where = {"title_text": {"contains": "New"}}


class Everything(GridView):
    name = "everything"


class Notices(ModelView[Notice]):
    views = [Recent, Everything]

    @action(permission="sync")
    async def sync_data(self):
        return {}

    @field("actions", label="Tools")
    def actions(self, obj):
        return Html("<b>View</b>")


def registry(monkeypatch, *views):
    monkeypatch.setattr(FixtureConfig, "routes", list(views))
    return Registry(Settings(apps=["tests.fixture_app"], _env_file=None))


async def test_dependency_lifecycle(monkeypatch):
    events = []

    async def startup(self):
        events.append("+" + self.name)

    async def shutdown(self):
        events.append("-" + self.name)

    monkeypatch.setattr(AppConfig, "startup", startup)
    monkeypatch.setattr(AppConfig, "shutdown", shutdown)
    monkeypatch.setattr(FixtureConfig, "depends_on", ["history"])
    app = Obox(
        Settings(
            apps=["tests.fixture_app", "obox.contrib.history", "obox.contrib.auth"], _env_file=None
        )
    )
    async with serve(app):
        assert events == ["+auth", "+history", "+fixture_app"]
    assert events[3:] == ["-fixture_app", "-history", "-auth"]


def test_service_and_allowlists(monkeypatch):
    monkeypatch.setattr(FixtureConfig, "name", "test_service")
    reg = registry(monkeypatch, Notices)
    routes = [r for r in reg.routes if isinstance(r, ModelRoute)]
    assert {r.path for r in routes} == {
        "/test-service/notice",
        "/test-service/notice:query",
        "/test-service/notice/grid/everything",
        "/test-service/notice/grid/everything:query",
    }
    assert {r.permission for r in routes} == {"test_service.notice.list"}
    assert all(r.surface == "html" for r in routes)
    monkeypatch.setattr(Notices, "apis", ["list", "sync_data"])
    reg = registry(monkeypatch, Notices)
    assert {
        (r.method, r.path, r.permission)
        for r in reg.routes
        if isinstance(r, ModelRoute) and r.surface == "api"
    } == {
        ("GET", "/v0/test-service/notice", "test_service.notice.list"),
        ("POST", "/v0/test-service/notice:query", "test_service.notice.list"),
        ("POST", "/v0/test-service/notice/sync-data", "test_service.notice.sync"),
    }


def test_reject_invalid_declarations(monkeypatch):
    with pytest.raises(ValueError, match="duplicate view"):
        registry(monkeypatch, Notices, Notices)

    class OtherResource(ModelResource):
        model = Kit

    class Mismatch(Notices):
        resource = OtherResource

    with pytest.raises(ValueError, match="conflicts"):
        registry(monkeypatch, Mismatch)
    monkeypatch.setattr(Notices, "apis", ["query"])
    with pytest.raises(ValueError, match="unknown API action"):
        registry(monkeypatch, Notices)
    monkeypatch.setattr(Notices, "apis", [])
    monkeypatch.setattr(Recent, "where", {"actions": "x"})
    with pytest.raises(ValueError, match="invalid grid filter"):
        registry(monkeypatch, Notices)


def test_public_relation_uses_the_exposed_schema(monkeypatch):
    class PublicDetail(DetailView):
        schema = Titles

    class PublicNotices(ModelView[Notice]):
        views = public_views = [PublicDetail]
        apis = ["read"]

    reg = registry(monkeypatch, PublicNotices)
    guest = Mock()
    guest.allows.return_value = False
    public = reg.resolve_relation(Notice, "read", ctx=guest, surface="html")
    assert public.schemas["read"] is Titles
    assert "internal_text" in reg.pages[0].resource.aliases
    with pytest.raises(RequestError) as denied:
        reg.resolve_relation(Notice, "read", ctx=guest, surface="api")
    assert denied.value.status == 403


def test_grid_isolation(monkeypatch):
    from tests.fixture_app.models import Article, Tag

    class Title(Schema):
        title: str

    class WithTags(GridView):
        fields = ["tags"]
        where = {"score": {"gte": 0}}

    class Articles(ModelView[Article]):
        read_schema = Title
        views = [WithTags, "grid"]
        apis = ["list"]

    class Tags(ModelView[Tag]):
        apis = ["list"]

    with pytest.raises(ValueError, match="invalid grid filter"):
        registry(monkeypatch, Articles, Tags)

    class WithScore(Title):
        score: int

    monkeypatch.setattr(WithTags, "schema", WithScore)
    page = registry(monkeypatch, Articles, Tags).pages[0]
    first, second = [r.resource for r in page.routes if r.surface == "html" and r.method == "GET"]
    assert first.relation_names == {"tags"}
    assert first.allowed["filter"] == {"title", "score"}
    for resource in [second, page.resource]:
        assert not resource.relation_names
        assert resource.allowed["filter"] == {"title"}


async def test_bound_schemas_and_hooks(framework, monkeypatch):
    events = []

    class PublicTitle(Schema):
        id: int
        title_text: str = Field(alias="apiTitle")

    class Detail(DetailView):
        schema = Titles
        labels = {"title_text": "Local title"}

    class Add(CreateView):
        schema = Titles

    class NoticesResource(ModelResource):
        model = Notice
        hidden = ["internal_text"]

        async def save_model(self, item, data, *, operation):
            await super().save_model(item, data, operation=operation)
            events.append(operation)

        async def perform_delete(self, item):
            events.append("before")
            await super().perform_delete(item)
            if item.title_text == "New":
                raise RequestError(409, "CONFLICT", "Protected")
            events.append("after")

    class Page(Notices):
        resource = NoticesResource
        read_schema = PublicTitle
        views = [Recent, Everything, Detail, Add, "delete"]
        apis = ["list", "read", "create", "delete"]
        caption = computed(Notice.title_text + "!")

    class Kits(ModelView[Kit]):
        views = ["grid"]

    monkeypatch.setattr(FixtureConfig, "routes", [Kits, Page])
    app = Obox(framework.config)
    url = "/fixture-app/notice"
    api = "/v0" + url
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            headers = await login(client)
            for title in ("New", "Old"):
                response = await client.post(api, headers=headers, json={"titleText": title})
                assert response.status_code == 201, response.text
                assert response.json()["apiTitle"] == title
            grid = (await client.get(url)).text
            assert grid.index("/fixture-app/kit") < grid.index(url)
            assert "<b>View</b>" in grid
            assert ">Old<" not in grid
            assert '"headline":{"contains":"New"}' in unescape(grid)
            assert ">Old<" in (await client.post(url + ":query", json={})).text
            secondary = url + "/grid/everything"
            secondary_grid = await client.get(secondary)
            assert ">Old<" in secondary_grid.text
            assert f'data-path="{secondary}:query"' in secondary_grid.text
            assert ">Old<" in (await client.post(secondary + ":query", json={})).text
            assert "Local title" in (await client.get(url + "/1")).text
            assert (await client.get(api + "/1")).json() == {"id": 1, "apiTitle": "New"}
            rows = await client.post(
                api + ":query",
                json={
                    "where": {"caption": "Old!"},
                    "orderBy": [{"caption": "asc"}],
                    "search": {"fields": ["caption"], "query": "Old!"},
                },
            )
            assert rows.json()["data"] == [{"id": 2, "apiTitle": "Old", "caption": "Old!"}]
            assert (
                await client.post(api + ":query", json={"where": {"actions": "x"}})
            ).status_code == 400
            assert (await client.delete(api + "/1", headers=headers)).status_code == 409
            assert (await client.get(api + "/1")).status_code == 200
            csrf = headers["X-CSRF-Token"]
            assert (
                await client.post(url + "/new", data={"_csrf": csrf, "title_text": "Another"})
            ).status_code == 303
            assert (await client.post(url + "/2/delete", data={"_csrf": csrf})).status_code == 303
            assert events == ["create", "create", "before", "create", "before", "after"]
    finally:
        await app.engine.dispose()
