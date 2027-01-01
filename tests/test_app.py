import asyncio
import json
import re
from datetime import date

from checksheet.models import Execution
from sqlalchemy import func, select

PASSWORD = "test-password"


async def login(c, name):
    c.cookies.clear()
    c.headers.pop("X-CSRF-Token", None)
    body = (await c.get("/auth/login")).text
    c.headers["X-CSRF-Token"] = re.search('name="csrf" value="([^"]+)', body)[1]
    if name:
        r = await c.post("/auth/login", data={"username": name, "password": PASSWORD})
        assert r.status_code == 303, r.text
        body = (await c.get("/auth/password")).text
        c.headers["X-CSRF-Token"] = re.search('name="csrf" value="([^"]+)', body)[1]


BASE = "/checksheet/execution"
EDIT = BASE + "/1/update"


async def create(c):
    r = await c.post(
        BASE + "/create", data={"item_id": 1, "template_id": 1, "planned_date": str(c.today)}
    )
    assert r.status_code == 303, r.text


def form(c):
    return {
        "items-0-id": 1,
        "items-1-id": 2,
        "items-0-status": "OK",
        "items-1-status": "NG",
        "check_date": str(c.today),
    }


async def test_radio_override(client, monkeypatch):
    from checksheet.views import ExecutionCreate
    from obox.ui import RadioGroup

    monkeypatch.setattr(ExecutionCreate, "form_overrides", {"item_id": RadioGroup})
    html = (await client.get(BASE + "/create")).text
    assert 'id="radio-item_id-1"' in html
    assert 'for="radio-item_id-1"' in html
    assert "Motor" in html
    response = await client.post(BASE + "/create", data={"item_id": "999"})
    assert response.status_code == 422
    assert "item_id" in response.text
    await create(client)


async def test_mixed_fields(client, monkeypatch):
    from checksheet.views import ExecutionUpdate

    await create(client)
    monkeypatch.setattr(ExecutionUpdate, "template_name", "record.html")
    monkeypatch.setattr(ExecutionUpdate, "fields", ["item.name", "check_date", "planned_date"])
    page = (await client.get(EDIT)).text
    assert page.index("Motor") < page.index('name="check_date"') < page.index("Ngày kế hoạch")
    assert "Safety" not in page


async def test_inline_layout(client, monkeypatch, tmp_path):
    from checksheet.views import ExecutionRead

    await create(client)
    inline = ExecutionRead.inlines[0]
    monkeypatch.setattr(inline, "headers", ["Item", "Result", "Files"])
    monkeypatch.setattr(inline, "columns", "2fr auto 1fr")
    monkeypatch.setattr(inline, "readonly_fields", ["template_item.name", "template_item.order"])
    monkeypatch.setattr(inline.widgets["status"], "empty_value", "Pending")
    page = (await client.get(BASE + "/1")).text
    assert '--inline-columns:2fr auto 1fr' in page
    assert page.count("checkrow-header") == 1
    assert "<span>Result</span>" in page
    assert 'Oil</span><span class="d-block">1</span>' in page
    assert page.count(">Pending</span>") == 2
    assert (await client.post(EDIT, data=form(client))).status_code == 303
    page = (await client.get(BASE + "/1")).text
    assert 'bg-success text-white">OK</span>' in page
    assert 'bg-danger text-white">NG</span>' in page

    loader = client.reg.env.loader
    monkeypatch.setattr(loader, "searchpath", [str(tmp_path), *loader.searchpath])
    (tmp_path / "items.html").write_text(
        "{{ inline.relation }}:{{ rows|length }} {{ control(rows[0][2][0]) }}"
    )
    monkeypatch.setattr(inline, "template_name", "items.html")
    page = (await client.get(EDIT)).text
    assert "items:2" in page
    assert 'name="items-0-status"' in page
    assert "checkrow-header" not in page


async def test_sheet(client):
    c = client
    await create(c)
    page = (await c.get(EDIT)).text
    assert page.count("Motor") == 1
    assert 'name="planned_date"' not in page
    data = {**form(c), "planned_date": "invalid"}
    r = await c.post(
        EDIT,
        data={**data, "intent": "approve", "items-1-status": ""},
        files={"items-0-attachments": ("x.txt", b"a")},
    )
    assert r.status_code == 422, r.text
    assert not list(c.reg.settings.MEDIA_ROOT.glob("*/*/*"))
    assert (await c.post(EDIT, data={**data, "items-0-id": 2})).status_code == 422
    r = await c.post(
        EDIT,
        data=data,
        files=[("items-0-attachments", ("x.txt", b"a")), ("items-0-attachments", ("y.txt", b"b"))],
    )
    assert r.status_code == 303, r.text
    file_url = re.search(r'href="(/_files/\d+)"[^>]*>x.txt', (await c.get(EDIT)).text)[1]
    assert (await c.get(file_url)).content == b"a"
    assert "Phê duyệt" in (await c.get("/checksheet/execution")).text
    r = await c.post(EDIT, data={**data, "intent": "approve"}, headers={"HX-Request": "true"})
    assert r.status_code == 204
    assert "approve" in r.headers["HX-Trigger"]
    assert "stamp" in (await c.get(EDIT)).text
    assert (await c.post(EDIT, data=data)).status_code == 409
    assert (await c.post(BASE + "/1/delete", data=data)).status_code == 409
    await login(c, "inspector")
    assert (await c.get(file_url)).status_code == 404
    assert (await c.get(EDIT)).status_code == 404
    assert (await c.post(EDIT, data={**data, "intent": "approve"})).status_code == 403


async def test_race(client):
    c = client
    await create(c)
    r = await asyncio.gather(
        *(c.post(EDIT, data={**form(c), "intent": "approve"}) for _ in range(2))
    )
    assert sorted(x.status_code for x in r) == [303, 409]


async def test_bar_date_filter(client, monkeypatch):
    from checksheet.views import Dashboard
    from obox.query import Count

    client.today = date(2026, 12, 1)
    await create(client)
    chart = Dashboard.monthly
    monkeypatch.setattr(
        chart, "where", {"planned_date": {"gte": date(2026, 11, 1), "lt": date(2027, 2, 1)}}
    )
    url = "/checksheet/dashboard/_c/monthly"

    async def points():
        html = (await client.get(url)).text
        return json.loads(re.search("data-chart='([^']+)'", html)[1])

    single = await points()
    assert single[0] == ["2026-11", 0, None]
    assert single[1][:2] == ["2026-12", 1]
    assert single[2] == ["2027-01", 0, None]
    monkeypatch.setattr(
        chart, "y", {"all": Count(), "done": Count(where={"check_date": {"not": None}})}
    )
    grouped = await points()
    assert grouped["labels"] == [row[0] for row in single]
    assert [item["data"] for item in grouped["datasets"]] == [[0, 1, 0], [0, 0, 0]]
    assert grouped["urls"][1] == [None] * 3
    assert "Motor" in (await client.get(grouped["urls"][0][1])).text

    monkeypatch.setattr(
        chart,
        "where",
        lambda ctx, qs: {
            "AND": [
                {"planned_date": {"gte": "2027-04-01"}},
                {"planned_date": {"lte": "2028-03-31"}},
            ]
        },
    )
    fiscal = await points()
    assert len(fiscal["labels"]) == 12
    assert fiscal["labels"][0] == "2027-04"
    assert fiscal["labels"][-1] == "2028-03"
    assert fiscal["datasets"][0]["data"] == [0] * 12


async def test_dashboard(client):
    c = client
    await create(c)
    for path in [
        "/checksheet/dashboard",
        "/checksheet/query",
        "/checksheet/execution/calendar",
        "/checksheet/item",
        "/checksheet/lookup",
    ]:
        r = await c.get(path)
        assert r.status_code == 200, r.text
    base = "/checksheet/dashboard/_c/"
    for name in ("due", "overdue", "pending", "monthly", "categories"):
        r = await c.get(base + name)
        assert r.status_code == 200, r.text
        if name == "due":
            assert ">1</a>" in r.text
            url = re.search('href="([^"]+)"', r.text)[1]
            assert "Motor" in (await c.get(url)).text
    query = "/checksheet/query/_c/"
    assert "waiting" in (await c.get(query + "devices")).text
    assert "Motor" in (await c.get(query + "devices?category=A")).text
    assert (await c.get(query + "results")).status_code == 422
    r = await c.get(
        query + "results",
        params={
            "category": "A",
            "devices": "AX",
            "period-start": str(c.today),
            "period-end": str(c.today),
        },
    )
    assert "Oil" in r.text, r.text
    assert "Noise" in r.text, r.text
    assert "Motor" in (await c.get("/checksheet/lookup/_c/device/options?q=Mo")).text
    await login(c, "inspector")
    assert ">0</a>" in (await c.get(base + "due")).text
    assert "Motor" not in (await c.get("/checksheet/execution")).text


async def test_schedule(client):
    c = client
    base = "/checksheet/schedule"
    page = await c.get(base + "/create")
    assert re.search(r'<textarea[^>]*name="interval_pattern" required>', page.text)
    data = {
        "template_id": 1,
        "item_id": 1,
        "interval_pattern": f"DTSTART:{c.today:%Y%m%d}\nRRULE:FREQ=DAILY;COUNT=3",
    }
    assert (await c.post(base + "/create", data=data)).status_code == 303
    async with c.reg.database.session() as db:
        assert await db.scalar(select(func.count()).select_from(Execution)) == 3
    assert (await c.post(EDIT, data=form(c))).status_code == 303
    assert (await c.post(base + "/1/delete", data={"x": 1})).status_code == 303
    async with c.reg.database.session() as db:
        row = (await db.scalars(select(Execution))).one()
        assert row.schedule_id is None


async def test_public(client):
    c = client
    await login(c, None)
    path = "/checksheet/survey/create"
    assert (await c.post(path, data={"feedback": "ok"})).status_code == 200
    assert (await c.get("/checksheet/survey")).status_code == 303
    c.headers.clear()
    assert (await c.post(path, data={"feedback": "ok"})).status_code == 403
