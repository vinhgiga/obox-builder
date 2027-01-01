import json

from obox import ViewNode
from obox.ui import Save, graph
from test_app import EDIT as EXECUTION_EDIT
from test_app import create, form

BASE = "/checksheet/template"
EDIT = BASE + "/1/update"


async def test_record_neighbors(client):
    await create(client)
    response = await client.get("/checksheet/execution?sort=item.code&_neighbors=1")
    assert response.json() == [None, None]
    await client.post(BASE + "/create", data={"name": "Monthly"})
    assert (await client.get(BASE + "?sort=name&_neighbors=1")).json() == [BASE + "/2/update", None]
    assert (await client.get(BASE + "?sort=-name&_neighbors=1")).json() == [
        None,
        BASE + "/2/update",
    ]
    assert (await client.get(BASE + "?_neighbors=99")).json() == [None, None]


async def test_named_saves(client, monkeypatch):
    await create(client)

    class NamedSaves(ViewNode):
        save = Save("Stay", destination="update")
        save_and_next = Save("Next", destination="next")

    view = client.reg.routes["checksheet.execution.update"].view
    monkeypatch.setattr(view, "bottom_toolbar", NamedSaves)
    monkeypatch.setitem(client.reg.nodes, view, graph(view, NamedSaves))
    page = (await client.get(EXECUTION_EDIT)).text
    assert 'value="save_and_next"' in page
    assert "Stay" in page
    for destination, expected in [
        ("save", {"next_url": EXECUTION_EDIT}),
        ("save_and_next", {"next_list": "/checksheet/execution"}),
    ]:
        response = await client.post(
            EXECUTION_EDIT,
            headers={"HX-Request": "true"},
            data={**form(client), "intent": destination},
        )
        assert json.loads(response.headers["HX-Trigger"])["obox:saved"] == expected


async def test_create_and_continue(client):
    response = await client.post(
        BASE + "/create",
        headers={"HX-Request": "true"},
        data={
            "name": "Monthly",
            "items-new-1-id": "",
            "items-new-1-name": "Battery",
            "items-new-1-order": 1,
            "intent": "save_continue",
        },
    )
    assert response.status_code == 204
    saved = json.loads(response.headers["HX-Trigger"])["obox:saved"]
    assert saved["next_url"] == BASE + "/2/update"
    page = (await client.get(saved["next_url"])).text
    assert 'value="Battery"' in page
    assert 'name="items-0-id"' in page
    assert "Lưu và thêm mới" in page
    assert "Lưu và tiếp tục chỉnh sửa" in page


async def test_edit_reorder_and_replace(client):
    data = {
        "name": "Safety",
        "items-0-id": 2,
        "items-0-name": "Oil level",
        "items-0-order": 2,
        "items-1-id": 1,
        "items-1-name": "Noise",
        "items-1-order": 1,
    }
    assert (await client.post(EDIT, data=data)).headers["location"] == BASE
    page = (await client.get(EDIT)).text
    assert page.index("Noise") < page.index("Oil level")
    response = await client.post(
        EDIT,
        data={
            "name": "Monthly",
            "items-0-id": 1,
            "items-0-delete": "on",
            "items-1-id": 2,
            "items-1-name": "Oil level",
            "items-1-order": 2,
            "items-new-0-id": "",
            "items-new-0-name": "Battery",
            "items-new-0-order": 1,
            "intent": "save_add",
        },
    )
    assert response.headers["location"] == BASE + "/create"
    page = (await client.get(BASE + "/1")).text
    assert "Noise" not in page
    assert page.index("Battery") < page.index("Oil level")
    assert "Thêm hạng mục" not in page


async def test_invalid_or_referenced_items_roll_back(client):
    await create(client)
    data = {
        "name": "Unsaved",
        "items-0-id": 2,
        "items-0-name": "Changed",
        "items-0-order": 1,
        "items-1-id": 1,
        "items-1-name": "Noise",
        "items-1-order": 2,
    }
    for invalid in [{"items-1-id": 99}, {"items-1-order": 1}, {"items-1-delete": "on"}]:
        assert (await client.post(EDIT, data=data | invalid)).status_code == 422
    page = (await client.get(EDIT)).text
    assert "Safety" in page
    assert "Oil" in page
    assert "Noise" in page
