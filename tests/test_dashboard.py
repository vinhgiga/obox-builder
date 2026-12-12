import asyncio
import json
import os
import re
from contextlib import contextmanager
from datetime import date, datetime
from html import unescape
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from jinja2 import TemplateNotFound
from obox.apps.registry import Registry
from obox.conf import Settings
from obox.contrib.analytics import Dashboard, Number, Sum
from obox.contrib.analytics import web as dashboard
from obox.contrib.analytics.registry import DashboardPage
from obox.contrib.auth.models import Role, role_permissions, user_roles
from obox.core.errors import RequestError
from obox.web.render import Renderer
from sqlalchemy import event, insert

from tests.conftest import serve
from tests.dashboard_app.apps import DashboardConfig
from tests.dashboard_app.models import Order, ReturnRequest
from tests.dashboard_app.views import OrderView
from tests.test_foundation import PASSWORD, login

PAGE = "/dashboard-app/revenue"
PANEL = f"{PAGE}/panel"
VIEW = "dashboard_app.revenue.view"
ORDERS = "dashboard_app.order.list"
RETURNS = "dashboard_app.return_request.list"


@pytest.fixture
def extra_apps() -> list[str]:
    return ["obox.contrib.analytics", "tests.dashboard_app"]


@pytest.fixture
async def sales(framework):
    async with framework.sessions.begin() as session:
        await session.execute(
            insert(Order),
            [
                {
                    "reference": ref,
                    "distributor": dist,
                    "sales_region": region,
                    "revenue": amount,
                    "paid": paid,
                    "visible": visible,
                }
                for ref, dist, region, amount, paid, visible in [
                    ("North order", "A", "North", 10, True, True),
                    ("South order", "A", "South", 20, True, True),
                    ("Second north order", "B", "North", 5, True, True),
                    ("Unknown region order", "B", None, 0, True, True),
                    ("Pending order", "A", "North", 100, False, True),
                    ("Restricted order", "A", "North", 1000, True, False),
                ]
            ],
        )
        await session.execute(
            insert(ReturnRequest),
            [
                {"reference": ref, "reason": reason, "archived": archived}
                for ref, reason, archived in [
                    ("Broken product", "Damage", False),
                    ("Wrong product", "Other", False),
                    ("Archived product", "Damage", True),
                ]
            ],
        )
        session.add(role := Role(name="Dashboard reviewer"))
        await session.flush()
        await session.execute(insert(user_roles).values(user_id=2, role_id=role.id))
        await session.execute(
            insert(role_permissions),
            [{"role_id": role.id, "permission": permission} for permission in (VIEW, ORDERS)],
        )
    return role.id


def mark(fragment: str, index: str) -> str:
    match = re.search(rf'href="([^"]+)"[^>]*data-mark="{index}"', fragment)
    assert match is not None
    return unescape(match[1])


@contextmanager
def event_scope(framework, listener):
    engine = framework.engine.sync_engine
    event.listen(engine, "before_cursor_execute", listener)
    try:
        yield
    finally:
        event.remove(engine, "before_cursor_execute", listener)


async def test_dashboard_sources_and_drill(framework, framework_app, sales):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=framework_app), base_url="http://test"
    ) as client:
        assert (await client.get(PAGE)).status_code == 303
        await login(client, "reader")
        assert "Revenue overview" in (await client.get("/obox/apps/dashboard-app")).text
        sql: list[str] = []

        def record(_conn, _cursor, statement, _params, _context, _many):
            sql.append(statement)

        with event_scope(framework, record):
            shell = await client.get(PAGE, headers={"HX-Request": "true"})
            assert shell.status_code == 200
            assert shell.text.count('data-dashboard-panel="') == 6
            assert f'hx-get="{PANEL}/by-distributor"' in shell.text
            assert "<!doctype html>" not in shell.text
            assert not any(
                "dashboard_app_order" in stmt or "dashboard_app_return_request" in stmt
                for stmt in sql
            )
            revenue = await client.get(f"{PANEL}/revenue")
            assert "$35.00" in revenue.text
            assert sum("dashboard_app_order" in stmt for stmt in sql) == 1
        stack = await client.get(f"{PANEL}/by-distributor")
        drill = mark(stack.text, "0-0")
        assert drill.startswith("/dashboard-app/order?")
        where = parse_qs(urlsplit(drill).query)["where"][0]
        assert json.loads(where) == {
            "AND": [{"paid": {"equals": True}}, {"distributor": "A", "salesRegion": "North"}]
        }
        records = await client.get(drill)
        assert records.status_code == 200
        assert "North order" in records.text
        assert "South order" not in records.text
        assert "Pending order" not in records.text
        assert "Restricted order" not in records.text
        assert "Second north order" not in records.text
        post = await client.post(
            "/dashboard-app/order:query",
            params={"where": where},
            json={
                "search": {"query": "South", "fields": ["reference"]},
                "orderBy": [{"id": "asc"}],
            },
        )
        assert post.status_code == 200
        assert "South order" not in post.text
        pivot = await client.get(f"{PANEL}/pivot")
        assert re.search(r"<tfoot>.*?>15<.*?>20<.*?>0<.*?>35<", pivot.text, re.S)
        assert "Unknown region order" in (await client.get(mark(pivot.text, "1-2"))).text
        assert 'dashboard-number">2<' in (await client.get(f"{PANEL}/returns")).text
        donut = await client.get(f"{PANEL}/return-reasons")
        assert "data-dashboard-chart=" in donut.text
        assert "data-mark=" not in donut.text
        assert (
            await client.get(
                "/dashboard-app/return-request", params={"where": '{"reason":"Damage"}'}
            )
        ).status_code == 403

        async with framework.sessions.begin() as session:
            await session.execute(
                insert(role_permissions).values(role_id=sales, permission=RETURNS)
            )
        donut = await client.get(f"{PANEL}/return-reasons")
        returned = await client.get(mark(donut.text, "0-0"))
        assert returned.status_code == 200
        assert "Broken product" in returned.text
        assert "Wrong product" not in returned.text
        assert "Archived product" not in returned.text


@pytest.fixture
def broken_panel(monkeypatch):
    load = dashboard.panel_rows

    async def fail(slot, *args):
        if getattr(slot.panel, "x", "") == "sales_region":
            raise RequestError(504, "DASHBOARD_TIMEOUT", "Timed out")
        return await load(slot, *args)

    monkeypatch.setattr(dashboard, "panel_rows", fail)


async def test_rolling_months_fill_gaps_and_apply_scope(framework, framework_app, monkeypatch):
    class January(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 20, tzinfo=tz)

    monkeypatch.setattr(dashboard, "datetime", January)
    async with framework.sessions.begin() as session:
        await session.execute(
            insert(Order),
            [
                {
                    "reference": str(i),
                    "distributor": "A",
                    "revenue": 1,
                    "scheduled_on": day,
                    "paid": paid,
                    "visible": visible,
                }
                for i, (day, paid, visible) in enumerate(
                    [
                        (date(2025, 10, 31), True, True),
                        (date(2025, 11, 1), True, True),
                        (date(2025, 12, 1), False, True),
                        (date(2025, 12, 1), True, False),
                        (date(2026, 1, 31), True, True),
                        (date(2026, 2, 1), True, True),
                    ]
                )
            ],
        )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=framework_app), base_url="http://test"
    ) as client:
        await login(client)
        response = await client.get("/dashboard-app/monthly/panel/orders")
        assert response.status_code == 200
        match = re.search(r"data-dashboard-chart='([^']+)'", response.text)
        assert match is not None
        chart = json.loads(unescape(match[1]))
        assert chart["labels"] == ["11/2025", "12/2025", "01/2026"]
        assert chart["datasets"][0]["data"] == [1, 0, 1]
        assert "data-mark=" not in response.text


async def test_panel_error(framework_app, sales, broken_panel):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=framework_app), base_url="http://test"
    ) as client:
        await login(client, "reader")
        response = await client.get(f"{PANEL}/by-region")
        assert response.status_code == 504
        assert response.headers["X-Obox-Panel-Error"] == "1"
        assert response.headers["X-Request-ID"] in response.text
        assert "Try again" in response.text
        assert (await client.get(f"{PANEL}/revenue")).status_code == 200
        assert (await client.get(f"{PANEL}/missing")).status_code == 404


def test_dashboard_startup_validation(framework, monkeypatch):
    class InvalidDashboard(Dashboard):
        source = OrderView
        layout = ["invalid"]
        invalid = Number(Sum("paid"))

    monkeypatch.setattr(DashboardConfig, "routes", [OrderView, InvalidDashboard])
    with pytest.raises(ValueError, match=r"paid.*not a supported group field"):
        Registry(framework.config)


def test_analytics_is_opt_in(monkeypatch):
    settings = Settings(apps=["obox.contrib.auth"], supported_locales=["vi"], _env_file=None)
    registry = Registry(settings)
    renderer = Renderer(registry)
    assert not any(isinstance(route.target, DashboardPage) for route in registry.routes)
    with pytest.raises(TemplateNotFound):
        renderer.environment.get_template("obox/assets/analytics.html")
    assert renderer.localization.select("vi").gettext("Try again") == "Try again"

    analytics = Registry(
        settings.model_copy(update={"apps": [*settings.apps, "obox.contrib.analytics"]})
    )
    renderer = Renderer(analytics)
    assert renderer.localization.select("vi").gettext("Try again") == "Thử lại"

    monkeypatch.setattr(DashboardConfig, "depends_on", [])
    settings.apps.append("tests.dashboard_app")
    with pytest.raises(ValueError, match=r"routes requires analytics"):
        Registry(settings)


@pytest.mark.skipif(not os.getenv("OBOX_BROWSER"), reason="set OBOX_BROWSER=1")
async def test_browser_dashboard(framework, sales):
    from playwright.async_api import async_playwright, expect

    async with serve(framework) as url, async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel=os.getenv("OBOX_CHROMIUM_CHANNEL"))
        page = await browser.new_page()
        await page.goto(url + "/obox/auth/login")
        await page.get_by_label("Username").fill("admin")
        await page.get_by_label("Password").fill(PASSWORD)
        await page.get_by_role("button", name="Sign in", exact=True).click()
        await expect(page.get_by_role("heading", name="Obox")).to_be_visible()

        slow = asyncio.Event()
        release = asyncio.Event()
        loading_script = asyncio.Event()
        release_script = asyncio.Event()
        started: list[str] = []
        running = 0
        peak = 0

        async def handle(route):
            nonlocal running, peak
            name = route.request.url.rsplit("/", 1)[-1]
            started.append(name)
            running += 1
            peak = max(peak, running)
            try:
                if name == "revenue" and not slow.is_set():
                    slow.set()
                    await release.wait()
                if name == "by-region" and started.count(name) == 1:
                    await route.fulfill(status=503, body="Temporary error")
                else:
                    await route.fulfill(response=await route.fetch())
            finally:
                running -= 1

        async def handle_script(route):
            loading_script.set()
            await release_script.wait()
            await route.continue_()

        await page.route(f"**{PANEL}/*", handle)
        await page.route("**/static/analytics/dashboard.js", handle_script)
        await page.goto(url + PAGE, wait_until="domcontentloaded")
        try:
            await asyncio.wait_for(loading_script.wait(), timeout=5)
            await expect(page.get_by_role("heading", name="Revenue overview")).to_be_visible()
            assert not started
        finally:
            release_script.set()
        try:
            await asyncio.wait_for(slow.wait(), timeout=5)
            await expect(page.get_by_role("heading", name="Revenue overview")).to_be_visible()
            await expect(
                page.locator('[data-dashboard-panel="revenue"] [aria-busy=true]')
            ).to_be_visible()
            donut = page.locator('[data-dashboard-panel="return_reasons"] canvas')
            await expect(donut).to_be_visible()
            assert await donut.evaluate("c => Chart.getChart(c).options.animation.duration") == 300
            await page.get_by_role("button", name="Try again").click()
            await expect(page.locator('[data-dashboard-panel="by_region"] canvas')).to_be_visible()
            assert started.count("by-region") == 2
            assert started.count("by-distributor") == 1
        finally:
            release.set()
        await expect(page.locator(".dashboard-number").first).to_have_text("$35.00")
        await expect(page.locator('[data-dashboard-panel="pivot"] tfoot')).to_be_visible()
        returns = page.locator('[data-dashboard-panel="returns"] .dashboard-number')
        await expect(returns).to_have_text("2")
        assert peak <= 4

        await page.emulate_media(reduced_motion="reduce")
        await page.reload(wait_until="domcontentloaded")
        await expect(donut).to_be_visible()
        assert await donut.evaluate("c => Chart.getChart(c).options.animation") is False
        point = await donut.evaluate(
            "c => Chart.getChart(c).getDatasetMeta(0).data[0].getCenterPoint()"
        )
        await donut.click(position=point)
        await expect(page.get_by_text("Broken product", exact=True)).to_be_visible()
        await expect(page.get_by_text("Wrong product", exact=True)).to_have_count(0)
        await expect(page.get_by_role("dialog")).to_be_visible()
        await page.keyboard.press("Escape")
        await expect(page.get_by_role("dialog")).to_have_count(0)
        pivot = page.locator('[data-dashboard-panel="pivot"]')
        await expect(pivot.locator("tfoot")).to_be_visible()
        await page.set_viewport_size({"width": 360, "height": 800})
        assert (
            await page.locator(".dashboard-row").first.evaluate(
                "row => getComputedStyle(row).gridTemplateColumns.split(' ').length"
            )
            == 1
        )
        assert (
            await pivot.locator(".dashboard-table").evaluate(
                "table => getComputedStyle(table).overflowX"
            )
            == "auto"
        )
        await pivot.locator('[data-mark="1-2"]').focus()
        await page.keyboard.press("Enter")
        await expect(page.get_by_text("Unknown region order", exact=True)).to_be_visible()
        await page.go_back()
        stacked = page.locator('[data-dashboard-panel="by_distributor"] canvas')
        await expect(stacked).to_be_visible()
        point = await stacked.evaluate(
            "c => Chart.getChart(c).getDatasetMeta(1).data[0].getCenterPoint()"
        )
        await stacked.click(position=point)
        await expect(page.get_by_text("South order", exact=True)).to_be_visible()
        await expect(page.get_by_text("North order", exact=True)).to_be_visible()
        await page.keyboard.press("Escape")
        table = page.locator('[data-dashboard-panel="by_distributor"] details')
        await table.locator("summary").click()
        await table.locator('[data-mark="0-1"]').click()
        await expect(page.get_by_text("South order", exact=True)).to_be_visible()
        await expect(page.get_by_text("North order", exact=True)).to_have_count(0)
        await page.goto(url + "/obox/apps/dashboard-app")
        await page.get_by_role("link", name="Revenue overview").click()
        await expect(stacked).to_be_visible()
        await browser.close()
