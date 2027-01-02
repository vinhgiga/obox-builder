from datetime import UTC, datetime

import pytest
import settings
from obox.contrib.attachments import Attachment
from obox.core import Context
from obox.data import Count, Day, Query
from sample.models import Category, Entry
from sample.views import EntryCreate, EntryUpdate
from sqlalchemy import insert, select
from test_app import login

BASE = "/sample/entry"
DATA = {"category_id": "1", "at": "2026-12-25 00:05"}


@pytest.fixture
async def shop(make_client):
    async with make_client(INSTALLED_APPS=[*settings.INSTALLED_APPS, "sample"]) as c:
        await login(c, "admin")
        async with c.reg.database.session() as db:
            db.add(Category(name="Đóng Máy"))
            await db.commit()
        yield c


async def test_files(shop, monkeypatch):
    c = shop
    data = {**DATA, "lines-new-1-id": "", "lines-new-1-name": "test"}
    files = {"attachments": ("root.txt", b"a"), "lines-new-1-attachments": ("line.txt", b"b")}
    result = await c.post(BASE + "/create", data=data, files=files)
    assert result.status_code == 303, result.text
    for suffix in ("", "/create", "/1", "/1/update"):
        assert (await c.get(BASE + suffix)).status_code == 200
    async with c.reg.database.session() as db:
        urls = {f.filename: "/_files/" + str(f.id) for f in await db.scalars(select(Attachment))}
    assert set(urls) == {"root.txt", "line.txt"}
    c.reg.routes.pop("sample.entry.detail")
    for url in urls.values():
        assert (await c.get(url)).status_code == 200
    monkeypatch.setattr(EntryUpdate, "filtering", {"id": 99})
    for url in urls.values():
        assert (await c.get(url)).status_code == 404
    monkeypatch.setattr(EntryUpdate, "filtering", None)
    monkeypatch.setattr(
        EntryUpdate, "get_queryset", lambda self, ctx, q: q.where(Entry.id == 2), raising=False
    )
    assert (await c.get(urls["line.txt"])).status_code == 404
    monkeypatch.delattr(EntryUpdate, "get_queryset")
    response = await c.post(
        BASE + "/1/update", data={**DATA, "lines-0-id": 1, "lines-0-delete": "on"}
    )
    assert response.status_code == 303
    assert (await c.get(urls["line.txt"])).status_code == 404
    async with c.reg.database.session() as db:
        assert list(await db.scalars(select(Attachment.filename))) == ["root.txt"]
    response = await c.post(
        BASE + "/1/update", data=data, files={"lines-new-1-attachments": ("new.txt", b"new")}
    )
    assert response.status_code == 303
    async with c.reg.database.session() as db:
        assert set(await db.scalars(select(Attachment.filename))) == {"root.txt", "new.txt"}
        await Context(c.reg, db).delete(Entry, {"id": 1})
        await db.commit()
        assert not await db.scalar(select(Attachment))


async def test_scoped_write_and_hook_error(shop, monkeypatch):
    from obox.data.service import _SERVICE_REGISTRY, ModelService

    class EntryScopeService(ModelService[Entry]):
        __abstract__ = True
        model = Entry

        def scope(self, user):
            return {"category_id": 1}

    monkeypatch.setitem(_SERVICE_REGISTRY, Entry, EntryScopeService)
    assert (await shop.post("/sample/category/create", data={"name": "B"})).status_code == 303
    assert (await shop.post(BASE + "/create", data=DATA)).status_code == 303
    for suffix in ("/create", "/1/update"):
        response = await shop.post(
            BASE + suffix,
            data={**DATA, "category_id": "2"},
            files={"attachments": ("bad.txt", b"bad")},
        )
        assert response.status_code == 403
    async with shop.reg.database.session() as db:
        assert list(await db.scalars(select(Entry.category_id))) == [1]
        assert not await db.scalar(select(Attachment))
    assert not list(shop.reg.settings.MEDIA_ROOT.glob("*/*/*"))

    def broken(self, ctx, obj):
        raise ValueError("broken hook")

    monkeypatch.setattr(EntryCreate, "clean", broken, raising=False)
    with pytest.raises(ValueError, match="broken hook"):
        await shop.post(BASE + "/create", data=DATA)


async def test_dates_labels_and_navigation(shop):
    assert (await shop.get("/sample")).status_code == 303
    assert (await shop.post(BASE + "/create", data=DATA)).status_code == 303
    html = (await shop.get(BASE + "/1/update")).text
    assert 'value="2026-12-25 00:05"' in html
    assert "Đóng Máy" in (await shop.get(BASE + "/1")).text
    async with shop.reg.database.session() as db:
        assert await db.scalar(select(Entry.at)) == datetime(2026, 12, 24, 17, 5, tzinfo=UTC)
        stmt = Query(Entry, group_by=[Day("at")], aggregates={"n": Count()}).compile(
            Context(shop.reg, db)
        )
        assert await db.scalar(stmt) == "2026-12-25"
        if shop.reg.database.engines["default"].dialect.name == "sqlite":
            for q in ("đóng", "MÁY"):
                assert "Đóng Máy" in (await shop.get("/sample/category", params={"q": q})).text
    grid = await shop.get(BASE, params={"f.at": "2026-12-25..2026-12-25"})
    assert "Đóng Máy" in grid.text
    assert "Category" in grid.text
    for _ in range(2):
        assert (await shop.post(BASE + "/create", data=DATA)).status_code == 303
    many = await shop.get(BASE, params={"f.at": "2026-12-25..2026-12-25"})
    assert many.headers["X-Obox-Queries"] == grid.headers["X-Obox-Queries"]
    assert "Đóng Máy" not in (await shop.get(BASE, params={"f.at": "2026-12-24"})).text
    duplicate = await shop.post(
        "/sample/category/create", data={"name": "Đóng Máy"}, headers={"HX-Request": "true"}
    )
    assert duplicate.status_code == 422
    assert 'data-field-error="name"' in duplicate.text


async def test_lookup(shop, monkeypatch):
    async with shop.reg.database.session() as db:
        await db.execute(insert(Category), [{"name": f"Category {i}"} for i in range(20000)])
        await db.commit()
    url = BASE + "/create"
    html = (await shop.get(url)).text
    assert "obox-lookup" in html
    assert len(html) < 30000
    options = (
        await shop.get(url, params={"_options": "category_id", "q": "Category 19999"})
    ).json()
    assert options == [[20001, "Category 19999"]]
    assert (await shop.post(url, data={**DATA, "category_id": "20001"})).status_code == 303
    assert "Category 19999" in (await shop.get(BASE + "/1/update")).text
    assert (await shop.post(url, data={**DATA, "category_id": "30000"})).status_code == 422

    from obox.data.service import _SERVICE_REGISTRY, ModelService

    class CategoryScopeService(ModelService[Category]):
        __abstract__ = True
        model = Category

        def scope(self, user):
            return {"id": 1}

    monkeypatch.setitem(_SERVICE_REGISTRY, Category, CategoryScopeService)
    assert "Category 19999" not in (await shop.get(BASE)).text
    assert (await shop.post(url, data={**DATA, "category_id": "20001"})).status_code == 422


def test_scaffold(tmp_path, monkeypatch):
    from types import ModuleType

    from obox.cli import cli
    from obox.core import settings_from
    from typer.testing import CliRunner

    monkeypatch.chdir(tmp_path)
    assert CliRunner().invoke(cli, ["createproject", "demo"]).exit_code == 0
    monkeypatch.chdir("demo")
    assert "OBOX_DEBUG=true" in (tmp_path / "demo/.env").read_text()
    assert "DEBUG" not in (tmp_path / "demo/settings.py").read_text()
    monkeypatch.setenv("OBOX_DEBUG", "false")
    assert not settings_from(ModuleType("settings")).DEBUG
