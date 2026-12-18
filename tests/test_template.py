import json

from test_app import create

BASE = "/checksheet/template"
EDIT = BASE + "/1/edit"


async def test_create_and_continue(client):
    response = await client.post(
        BASE + "/new",
        headers={"HX-Request": "true"},
        data={
            "name": "Monthly",
            "items-new-1-id": "",
            "items-new-1-name": "Battery",
            "items-new-1-order": 1,
            "_save": "update",
        },
    )
    assert response.status_code == 204
    saved = json.loads(response.headers["HX-Trigger"])["obox:saved"]
    assert saved["next_url"] == BASE + "/2/edit"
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
            "_save": "create",
        },
    )
    assert response.headers["location"] == BASE + "/new"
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
