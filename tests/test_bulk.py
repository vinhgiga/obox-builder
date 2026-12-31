import json
import sys
from types import ModuleType

import obox
import pytest
from checksheet.models import Execution, ExecutionItem, Item, Schedule
from checksheet.services import ScheduleService
from checksheet.views import ItemGrid
from fastapi import HTTPException
from obox import Context, Form, GridView, Settings, grid, route
from obox.testing import TestApp
from obox.ui import MultiSelect, TextInput
from sqlalchemy import select
from test_app import login

GRID = "/checksheet/item"
BULK = GRID + "/_a/add_schedules"


def _register_temp_app(monkeypatch, name: str, views_map: dict[str, object]) -> None:
    pkg = ModuleType(name)
    pkg.__path__ = []  # type: ignore[attr-defined]
    pkg.__file__ = __file__
    views_mod = ModuleType(f"{name}.views")
    for attr, obj in views_map.items():
        if hasattr(obj, "__module__"):
            obj.__module__ = views_mod.__name__
        setattr(views_mod, attr, obj)
    monkeypatch.setitem(sys.modules, name, pkg)
    monkeypatch.setitem(sys.modules, views_mod.__name__, views_mod)


async def test_bulk_schedule(client, monkeypatch):
    async with client.reg.database.session() as db:
        db.add_all(
            [
                Item(code="AY", name="Pump", category="A"),
                Item(code="BZ", name="Mixer", category="B"),
            ]
        )
        await db.commit()
    monkeypatch.setattr(ItemGrid, "page_size", 1, raising=False)
    url = BULK + "?f.category=A"
    preview = await client.post(url, data={"_ids": "[]", "_all": "1"})
    assert preview.status_code == 200
    assert 'name="items"' in preview.text
    assert "Safety" in preview.text
    assert "Lưu lịch" in preview.text
    assert preview.text.count("checked") == 2
    assert 'value="3" checked' not in preview.text
    assert "Mixer" in preview.text
    preview = await client.post(url, data={"_ids": "[1]", "_all": "1"})
    assert preview.text.count("checked") == 1
    assert 'value="2" checked' in preview.text
    preview = await client.post(BULK + "?q=Mixer", data={"_ids": "[]", "_all": "1"})
    assert preview.text.count("checked") == 1
    assert 'value="3" checked' in preview.text

    data = {
        "_apply": "1",
        "items": [1, 3, 3],
        "template_id": 1,
        "interval_pattern": f"DTSTART:{client.today:%Y%m%d}\nRRULE:FREQ=DAILY;COUNT=1",
    }
    for invalid_fields in ({"template_id": 999}, {"interval_pattern": " "}):
        assert (await client.post(BULK, data={**data, **invalid_fields})).status_code == 422
    for invalid in ([], [1, 999]):
        assert (await client.post(BULK, data={**data, "items": invalid})).status_code == 422

    with monkeypatch.context() as patch:
        patch.setattr(ItemGrid, "where", {"category": "A"})
        assert (await client.post(BULK, data=data)).status_code == 422
        preview = await client.post(BULK, data={"_ids": "[1]"})
        assert "Mixer" not in preview.text

    async def fail_second(ctx, schedule):
        if schedule.item_id == 3:
            raise HTTPException(422, "second")
        await generate(ctx, schedule)

    generate = ScheduleService.generate
    with monkeypatch.context() as patch:
        patch.setattr(ScheduleService, "generate", fail_second)
        response = await client.post(BULK, data=data)
        assert response.status_code == 422
        assert "second" in response.text
    async with client.reg.database.session() as db:
        for model in (Schedule, Execution, ExecutionItem):
            assert await db.scalar(select(model)) is None

    assert (await client.post(BULK, data=data)).status_code == 204
    async with client.reg.database.session() as db:
        for model in (Schedule, Execution):
            assert sorted(await db.scalars(select(model.item_id))) == [1, 3]
        assert len(list(await db.scalars(select(ExecutionItem)))) == 4

    await login(client, "inspector")
    assert "data-select-all" not in (await client.get(GRID)).text
    assert (await client.post(BULK, data={"_ids": "[1]"})).status_code == 403
    assert (await client.post(BULK, data=data)).status_code == 403


async def test_grid_actions_modes_and_method_binding(monkeypatch, tmp_path):
    called: list[tuple[str, list[str]]] = []

    @grid.action("Quick rename", perm="checksheet.item.update")
    async def rename(ctx: Context, queryset):
        for item in await ctx.db.scalars(queryset):
            item.name = "Renamed"

    @grid.action(
        "Archive",
        perm="checksheet.item.update",
        confirm="Archive selected items?",
        submit_label="Confirm archive",
    )
    async def archive(ctx: Context, queryset):
        codes = [item.code for item in await ctx.db.scalars(queryset)]
        called.append(("archive", codes))

    class TagForm(Form):
        tag = TextInput("Tag", required=True)

    @grid.action("Apply tag", form=TagForm, submit_label="Tag now")
    async def tag_items(ctx: Context, queryset, form):
        codes = [item.code for item in await ctx.db.scalars(queryset)]
        called.append((form.tag, codes))

    @route(path="/gact/item", name="gact.item.list")
    class ActionItemGrid(GridView):
        model = Item
        fields = ["code", "name", "category"]
        filters = ["category"]

        @grid.action("Method mark")
        async def mark(self, ctx: Context, queryset):
            codes = [item.code for item in await ctx.db.scalars(queryset)]
            called.append((f"method:{type(self).__name__}", codes))

        actions = [rename, archive, tag_items, mark]

    _register_temp_app(monkeypatch, "gact", {"ActionItemGrid": ActionItemGrid})
    cfg = Settings(SECRET_KEY="test-gact", INSTALLED_APPS=["checksheet", "gact"])
    async with TestApp(cfg, tmp_path=tmp_path) as t:
        admin = await t.create_user("admin", superuser=True)
        await t.force_login(admin)

        async with t.session() as db:
            i1 = Item(code="A1", name="Pump", category="A")
            i2 = Item(code="B1", name="Mixer", category="B")
            db.add_all([i1, i2])
            await db.commit()
            id1 = i1.id

        grid_res = await t.get("/gact/item")
        assert grid_res.status_code == 200
        assert "/gact/item/_a/rename" in grid_res.text
        assert "/gact/item/_a/archive" in grid_res.text
        assert "/gact/item/_a/tag_items" in grid_res.text
        assert "/gact/item/_a/mark" in grid_res.text

        # Unknown action -> 404
        missing = await t.post("/gact/item/_a/nope", data={"_ids": json.dumps([id1])})
        assert missing.status_code == 404

        # Immediate action (no form, no confirm)
        res = await t.post("/gact/item/_a/rename", data={"_ids": json.dumps([id1])})
        assert res.status_code == 204
        assert "Renamed" in (await t.get("/gact/item")).text

        # Confirm-only action preserves _all=1 and active filter query string
        confirm_url = "/gact/item/_a/archive?f.category=A"
        preview = await t.post(confirm_url, data={"_ids": "[]", "_all": "1"})
        assert preview.status_code == 200
        assert "Archive selected items?" in preview.text
        assert "Confirm archive" in preview.text
        assert 'hx-post="/gact/item/_a/archive?f.category=A"' in preview.text
        done = await t.post(
            confirm_url,
            data={"_apply": "1", "_ids": "[]", "_all": "1"},
        )
        assert done.status_code == 204
        assert called[-1] == ("archive", ["A1"])

        # Form action without selection_field renders labels automatically & preserves _all=1
        tag_url = "/gact/item/_a/tag_items?f.category=B"
        form_preview = await t.post(tag_url, data={"_ids": "[]", "_all": "1"})
        assert form_preview.status_code == 200
        assert '<label class="form-label" for="input-tag">' in form_preview.text
        assert "Tag now" in form_preview.text
        bad = await t.post(tag_url, data={"_apply": "1", "_ids": "[]", "_all": "1", "tag": ""})
        assert bad.status_code == 422
        ok = await t.post(tag_url, data={"_apply": "1", "_ids": "[]", "_all": "1", "tag": "urgent"})
        assert ok.status_code == 204
        assert called[-1] == ("urgent", ["B1"])

        # Action defined as a method on GridView receives self
        m_res = await t.post("/gact/item/_a/mark", data={"_ids": json.dumps([id1])})
        assert m_res.status_code == 204
        assert called[-1] == ("method:ActionItemGrid", ["A1"])


def test_grid_action_validation(monkeypatch):
    def bare(ctx, queryset):
        return None

    with pytest.raises(TypeError, match="form must be a Form subclass"):

        @grid.action("Bad", form=Item)  # type: ignore[arg-type]
        def bad_form(ctx, queryset, form):
            return None

    with pytest.raises(ValueError, match="selection_field requires form"):

        @grid.action("Bad", selection_field="items")
        def bad_sel(ctx, queryset):
            return None

    class BadSelForm(Form):
        note = TextInput("Note")

    @grid.action("Bad sel", form=BadSelForm, selection_field="note")
    def bad_sel_field(ctx, queryset, form):
        return None

    @grid.action("Dup", name="same")
    def dup_a(ctx, queryset):
        return None

    @grid.action("Dup", name="same")
    def dup_b(ctx, queryset):
        return None

    class OkForm(Form):
        items = MultiSelect("Items", data=Item)

    @grid.action("Missing sel", form=OkForm, selection_field="missing")
    def missing_sel(ctx, queryset, form):
        return None

    for idx, (acts, exc_type, match) in enumerate(
        [
            ([bare], TypeError, "decorated with @grid.action"),
            ([dup_a, dup_b], ValueError, "duplicate action"),
            ([bad_sel_field], ValueError, "selection_field 'note'"),
            ([missing_sel], ValueError, "selection_field 'missing'"),
        ]
    ):

        @route(path=f"/badact{idx}/item", name=f"badact{idx}.item.list")
        class BadGrid(GridView):
            model = Item
            actions = acts

        _register_temp_app(monkeypatch, f"badact{idx}", {"BadGrid": BadGrid})
        with pytest.raises(exc_type, match=match):
            obox.create_app(
                Settings(SECRET_KEY="test", INSTALLED_APPS=["checksheet", f"badact{idx}"])
            )
