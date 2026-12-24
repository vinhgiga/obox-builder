import asyncio
import re

from checksheet.views import ExecutionUpdate, QueryPage
from test_app import EDIT, create, form, login


async def test_edit_during_approval(client, monkeypatch):
    c = client
    await create(c)
    entered = asyncio.Event()
    release = asyncio.Event()
    approve = ExecutionUpdate.approve.onclick

    async def hold(ctx, queryset):
        entered.set()
        await asyncio.wait_for(release.wait(), 5)
        approve(ctx, queryset)

    monkeypatch.setattr(ExecutionUpdate.approve, "onclick", hold)
    approval = asyncio.create_task(c.post(EDIT, data={**form(c), "intent": "approve"}))
    await asyncio.wait_for(entered.wait(), 5)
    edit = asyncio.create_task(c.post(EDIT, data={**form(c), "items-0-status": "NG"}))
    await asyncio.sleep(0.05)
    release.set()
    assert (await approval).status_code == 303
    assert (await edit).status_code == 409
    assert "stamp" in (await c.get(EDIT)).text


async def test_live_pagination_and_navigation(client, monkeypatch):
    c = client
    await create(c)
    await create(c)
    r = await c.get("/checksheet")
    assert r.headers["location"] == "/checksheet/execution/calendar"
    calendar = await c.get(r.headers["location"])
    assert "initial.planned_date=" + str(c.today) in calendar.text
    assert calendar.text.count('class="badge bg-blue-lt event"') == 2
    assert calendar.text.index("Thực hiện") < calendar.text.index("Thống kê")
    base = "/checksheet/query/_c/results"
    monkeypatch.setattr(QueryPage.results, "keys", QueryPage.results.keys[:-1])
    monkeypatch.setattr(QueryPage.results, "page_size", 1)
    r = await c.get(base)
    assert r.status_code == 200
    assert 'data-state="waiting"' in r.text
    params = {
        "category": "A",
        "devices": "AX",
        "period-start": str(c.today),
        "period-end": str(c.today),
    }
    first = await c.get(base, params=params)
    second = await c.get(base, params={**params, "results_page": 2})
    assert first.text.index("Oil") < first.text.index("Noise")
    assert "Overall" in first.text
    assert re.findall('href="(/checksheet/execution/[^"]+)"', first.text) == [
        "/checksheet/execution/1"
    ]
    assert re.findall('href="(/checksheet/execution/[^"]+)"', second.text) == [
        "/checksheet/execution/2"
    ]
    await login(c, "inspector")
    page = await c.get("/checksheet/execution")
    assert "Biểu mẫu</a>" not in page.text.split("</nav>")[0]
    assert "Lịch định kỳ" not in page.text
    assert (await c.get("/checksheet/schedule")).status_code == 403
