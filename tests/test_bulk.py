from checksheet.models import Execution, ExecutionItem, Item, Schedule
from checksheet.services import ScheduleService
from checksheet.views import ItemCrud
from fastapi import HTTPException
from obox import ViewNode
from obox.ui import Button
from sqlalchemy import select
from test_app import login

GRID = "/checksheet/item"
BULK = GRID + "/_c/add_schedules"


async def test_bulk_schedule(client, monkeypatch):
    async with client.reg.database.session() as db:
        db.add_all(
            [
                Item(code="AY", name="Pump", category="A"),
                Item(code="BZ", name="Mixer", category="B"),
            ]
        )
        await db.commit()
    monkeypatch.setattr(ItemCrud, "page_size", 1, raising=False)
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
        patch.setattr(ItemCrud, "where", {"category": "A"})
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


async def test_custom_bulk_action(client, monkeypatch):
    async def rename(ctx, queryset):
        for item in await ctx.db.scalars(queryset):
            item.name = "Renamed"

    action = Button(
        "Rename", name="rename", perm="checksheet.item.update", selection=True, onclick=rename
    )
    monkeypatch.setitem(client.reg.nodes[ItemCrud], "rename", action)
    url = GRID + "/_c/rename"
    assert (await client.post(url, data={"_ids": "[1]"})).status_code == 204
    assert "Renamed" in (await client.get(GRID)).text

    action.form = ViewNode
    assert "Renamed" in (await client.post(url, data={"_ids": "[1]"})).text
    assert (await client.post(url, data={"_apply": "1", "_selected": [1]})).status_code == 204
    assert "Renamed" in (await client.get(GRID)).text
