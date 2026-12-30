import asyncio
import re

from checksheet.views import ExecutionBottomToolbar, ExecutionCalendar, QueryPage
from obox import CalendarEvent
from test_app import EDIT, create, form, login


async def test_edit_during_approval(client, monkeypatch):
    c = client
    await create(c)
    entered = asyncio.Event()
    release = asyncio.Event()
    approve = ExecutionBottomToolbar.approve.onclick

    async def hold(ctx, queryset):
        entered.set()
        await asyncio.wait_for(release.wait(), 5)
        approve(ctx, queryset)

    monkeypatch.setattr(ExecutionBottomToolbar.approve, "onclick", hold)
    approval = asyncio.create_task(c.post(EDIT, data={**form(c), "intent": "approve"}))
    await asyncio.wait_for(entered.wait(), 5)
    edit = asyncio.create_task(c.post(EDIT, data={**form(c), "items-0-status": "NG"}))
    await asyncio.sleep(0.05)
    release.set()
    assert (await approval).status_code == 303
    assert (await edit).status_code == 409
    assert "stamp" in (await c.get(EDIT)).text


async def test_calendar_events(client, monkeypatch):
    await create(client)
    await create(client)
    monkeypatch.setattr(ExecutionCalendar, "modal", False)
    monkeypatch.setattr(ExecutionCalendar, "event_limit", 1)

    def event(obj):
        return CalendarEvent(f"{obj.item.code} · <Test>", "Running", "orange", "NG", "danger")

    monkeypatch.setattr(ExecutionCalendar, "event", staticmethod(event))
    html = (await client.get("/checksheet/execution/calendar")).text
    assert html.count('class="badge bg-orange-lt event"') == 2
    assert html.count('class="text-danger">NG</b>') == 2
    assert html.count("· &lt;Test&gt;") == 4
    assert 'aria-current="date"' in html
    assert 'class="day-events"' in html
    assert 'hx-get=' not in html.split('<div class="month">')[1].split("</main>")[0]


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
