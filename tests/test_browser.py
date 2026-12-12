import os
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from obox import GridView, Obox
from obox.conf import Settings
from obox.contrib.auth import create_user
from obox.db import Base
from obox.migrations import Migrations
from sqlalchemy import insert

from tests.conftest import serve
from tests.fixture_app.models import Article, Author
from tests.fixture_app.views import ArticleView
from tests.test_foundation import PASSWORD

pytestmark = pytest.mark.skipif(not os.getenv("OBOX_BROWSER"), reason="set OBOX_BROWSER=1")


async def test_browser_navigation_and_virtual_rows(tmp_path: Path):
    from playwright.async_api import async_playwright, expect

    class RecentArticles(GridView):
        name = "recent_articles"
        fields = ["title"]
        pin_left = ["title"]
        where = {"score": {"gte": 100}}

    with patch.object(ArticleView, "views", [*ArticleView.views, RecentArticles]):
        app = Obox(
            Settings(
                apps=["obox.contrib.auth", "obox.contrib.history", "tests.fixture_app"],
                database_url=f"sqlite+aiosqlite:///{tmp_path}/browser.sqlite3",
                secure_cookies=False,
                supported_locales=["vi"],
                _env_file=None,
            )
        )
    await Migrations(app.registry, app.engine).upgrade("auth", "head")
    await Migrations(app.registry, app.engine).upgrade("history", "head")
    async with app.engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with app.sessions.begin() as session:
        await create_user(session, "admin", PASSWORD, superuser=True)
        await session.execute(
            insert(Author), [{"display_name": "Author"}, {"display_name": "Other"}]
        )
        await session.execute(
            insert(Article),
            [
                {
                    "title": "Article 003 · Vie\u0323\u0302tTel / VIỆT"
                    if index == 3
                    else f"Article {index:03}",
                    "score": index,
                    "author_id": 2 if index == 149 else 1,
                    "created_at": datetime.fromisoformat("2026-01-01"),
                }
                for index in range(150)
            ],
        )
    async with serve(app) as url, async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel=os.getenv("OBOX_CHROMIUM_CHANNEL"))
        page = await browser.new_page()
        page.set_default_timeout(6000)
        await page.add_init_script("window.documentSentinel = crypto.randomUUID();")
        await page.goto(url + "/obox")
        sentinel = await page.evaluate("window.documentSentinel")
        await page.get_by_role("link", name="Sign in", exact=True).click()
        await page.get_by_label("Username").fill("admin")
        await page.get_by_label("Password").fill(PASSWORD)
        await page.get_by_role("button", name="Sign in", exact=True).click()
        await (
            page.get_by_role("navigation", name="Applications")
            .get_by_role("link", name="Fixture App")
            .click()
        )
        await page.get_by_role("link", name="Article", exact=True).click()
        await expect(page.get_by_role("row")).to_have_count(101)
        tabs = page.get_by_role("navigation", name="Resources")
        views = page.get_by_role("navigation", name="Views")
        footer = page.get_by_role("group", name="Grid summary")
        record_count = footer.locator("[data-record-count]")
        first_field = page.locator(".grid-head [data-column]").first
        row_numbers = page.get_by_role("rowheader")
        await expect(page.locator(".app-name")).to_have_text("Fixture App")
        account = page.locator(".app-account summary")
        await expect(account).to_contain_text("admin")
        sign_out = page.get_by_role("button", name="Sign out")
        await account.locator(".app-avatar").click()
        await expect(sign_out).to_be_visible()
        await page.get_by_role("heading", name="Grid view").click()
        await expect(sign_out).to_be_hidden()
        await account.click()
        await expect(sign_out).to_be_visible()
        await sign_out.press("Escape")
        await expect(sign_out).to_be_hidden()
        await expect(account).to_be_focused()
        await expect(tabs.get_by_role("link")).to_have_text(["Article", "Notice", "Kit"])
        await page.get_by_role("searchbox", name="Find a view").fill("recent")
        await expect(views.get_by_role("link", name="Grid view")).to_be_hidden()
        await views.get_by_role("link", name="Recent Articles").click()
        await expect(page).to_have_url(url + "/fixture-app/article/grid/recent-articles")
        await expect(page.get_by_role("heading", name="Recent Articles")).to_be_visible()
        await expect(first_field).to_have_css("position", "sticky")
        await expect(tabs.get_by_role("link", name="Article")).to_have_attribute(
            "aria-current", "page"
        )
        await expect(record_count).to_have_text("50 records")
        await page.locator('summary[aria-label="Filter"]').click()
        await page.get_by_role("button", name="Remove condition", exact=True).click()
        await expect(record_count).to_have_text("150 records")
        await page.get_by_role("heading", name="Recent Articles").click()
        toggle = page.get_by_role("button", name="Toggle views")
        await toggle.click()
        await expect(views).to_be_hidden()
        await tabs.get_by_role("link", name="Article").click()
        await expect(page.get_by_role("heading", name="Grid view")).to_be_visible()
        await expect(toggle).to_have_attribute("aria-expanded", "false")
        await toggle.click()
        await expect(views).to_be_visible()
        await expect(record_count).to_have_text("150 records")
        await expect(footer.locator('[data-column="score"]')).to_have_text("Sum 11,175")
        await expect(row_numbers.first).to_have_text("1")
        await expect(row_numbers.last).to_have_text("100")
        await expect(page.locator('[data-grid-row] [data-column="score"]').first).to_have_css(
            "text-align", "end"
        )
        await expect(footer).to_be_in_viewport()
        find = page.locator('summary[aria-label="Search"]')
        search = page.get_by_role("searchbox", name="Find in grid")
        find_count = page.locator("[data-find-count]")
        active_match = page.locator(".grid-find-current")
        ranges = '[...CSS.highlights.get("obox-grid-find-text")]'

        await find.click()
        await expect(search).to_be_focused()
        await search.fill("article 002")
        await expect(find_count).to_have_text("1/1")
        await expect(active_match).to_have_text("Article 002")
        await expect(active_match.locator("..").get_by_role("rowheader")).to_have_text("148")
        await expect(page.get_by_role("row")).to_have_count(51)
        await search.fill("việt")
        await expect(active_match).to_contain_text("Article 003")
        await expect(find_count).to_have_text("1/1")
        assert await page.evaluate(f'{ranges}.map(range => range.toString().normalize("NFC"))') == [
            "Việt",
            "VIỆT",
        ]
        await search.press("Escape")
        await expect(active_match).to_have_count(0)
        assert await page.evaluate(f"{ranges}.length") == 0
        await page.get_by_role("button", name="Previous records").click()
        await expect(page.get_by_role("row")).to_have_count(101)
        await page.locator("#grid-scroll").evaluate(
            "(element) => element.scrollTop = element.scrollHeight"
        )
        await expect(page.get_by_role("row")).to_have_count(151)
        await expect(row_numbers.last).to_have_text("150")
        await page.get_by_role("cell", name="Article 149", exact=True).evaluate(
            """cell => {
                const span = document.createElement("span");
                span.textContent = "ticle";
                cell.replaceChildren("Ar", span, " 149");
            }"""
        )
        await find.click()
        await search.fill("ticle 14")
        await expect(find_count).to_have_text("1/10")
        await expect(page.locator(".grid-find-hit")).to_have_count(10)
        assert await page.evaluate(f"{ranges}.map(range => range.toString())") == ["ticle 14"] * 10
        assert await page.evaluate(
            f"{ranges}.some(range => range.startContainer !== range.endContainer)"
        )
        await page.get_by_role("button", name="Next match").click()
        await expect(find_count).to_have_text("2/10")
        await expect(active_match).to_have_text("Article 148")
        await page.get_by_role("button", name="Previous match").click()
        await expect(active_match).to_have_text("Article 149")
        await search.press("Shift+Enter")
        await expect(find_count).to_have_text("10/10")
        await expect(active_match).to_have_text("Article 140")
        await expect(page.get_by_role("row")).to_have_count(151)
        await page.get_by_role("button", name="Close find bar").click()

        await page.get_by_text("Hide fields", exact=True).click()
        field_search = page.get_by_role("searchbox", name="Find a field")
        await expect(field_search).to_be_focused()
        await field_search.fill("sco")
        await expect(page.get_by_role("checkbox", name="Title")).to_be_hidden()
        await page.get_by_role("checkbox", name="Score").uncheck()
        await expect(page.get_by_role("columnheader", name="Score")).to_be_hidden()
        await expect(footer.locator('[data-column="score"]')).to_be_hidden()
        await field_search.clear()
        await page.get_by_role("button", name="Show all", exact=True).click()
        await page.get_by_role("button", name="Reorder Score").drag_to(
            page.locator(".grid-field").filter(has_text="Title"), target_position={"x": 20, "y": 3}
        )
        await expect(first_field).to_have_text("Score")
        await expect(footer.locator("[data-column]").first).to_have_text("Sum 11,175")
        score_pin = page.get_by_role("button", name="Pin Score to the left")
        date_pin = page.get_by_role("button", name="Pin Created At to the left")
        await date_pin.click()
        await expect(first_field).to_have_text("Created At")
        await score_pin.click()
        await expect(score_pin).to_have_attribute("aria-pressed", "true")
        await expect(first_field).to_have_text("Score")
        assert await page.locator("#grid-scroll").evaluate(
            """grid => {
                const x = (selector) => grid.querySelector(selector).getBoundingClientRect().x;
                const header = '.grid-head [data-column="score"]';
                const scoreBefore = x(header);
                const title = '.grid-head [data-column="title"]';
                const titleBefore = x(title);
                grid.scrollLeft = 35;
                return x(title) < titleBefore && x(header) === scoreBefore &&
                    x('.grid-footer [data-column="score"]') === scoreBefore &&
                    x('[data-grid-row] [data-column="score"]') === scoreBefore;
            }"""
        )
        date_header = page.get_by_role("columnheader", name="Created At")
        original_offset = await date_header.evaluate("cell => getComputedStyle(cell).left")
        await page.get_by_role("checkbox", name="Score").uncheck()
        assert await date_header.evaluate("cell => getComputedStyle(cell).left") != original_offset
        await expect(score_pin).to_have_attribute("aria-pressed", "true")
        await page.get_by_role("checkbox", name="Score").check()
        await expect(date_header).to_have_css("left", original_offset)
        await date_pin.press("Space")
        await expect(date_pin).to_have_attribute("aria-pressed", "false")
        await expect(date_header).to_have_css("position", "static")
        await page.locator("#grid-scroll").evaluate("(grid) => grid.scrollLeft = 0")
        await field_search.press("Escape")

        await page.locator('summary[aria-label="Filter"]').click()
        root = page.locator("[data-filter-group]").first
        await root.get_by_role("button", name="Add condition", exact=True).first.click()
        await expect(root.get_by_label("Filter field").first).to_have_value("score")
        await root.get_by_label("Filter field").first.select_option(label="Created At")
        await expect(root.get_by_label("Operator").first.locator("option:checked")).to_have_text(
            "Is on"
        )
        date_value = root.get_by_role("textbox", name="Value", exact=True)
        await date_value.fill("2025-02-01T00:00")
        await expect(page.get_by_text("No matching records.")).to_be_visible()
        calendar_button = root.get_by_role("button", name="Open calendar for Value")
        filter_panel = page.locator("[data-menu=filter] .grid-panel")
        scroll_geometry = (
            "panel => [panel.scrollLeft, panel.scrollTop, panel.scrollWidth, panel.scrollHeight]"
        )
        original_scroll = await filter_panel.evaluate(scroll_geometry)
        await calendar_button.click()
        calendar = page.locator("[data-vc-input]:not([data-vc-calendar-hidden])")
        await expect(calendar).to_be_visible()
        assert await filter_panel.evaluate(scroll_geometry) == original_scroll
        await calendar.locator('[data-vc="year"]').click()
        await calendar.locator('[data-vc-years-year="2026"]').click()
        await calendar.locator('[data-vc="month"]').click()
        await calendar.locator('[data-vc-months-month="0"]').click()
        day = calendar.locator('[data-vc-date="2026-01-01"] button')
        await day.click()
        await expect(date_value).to_have_value("2026-01-01T00:00")
        await expect(record_count).to_have_text("150 records")
        await expect(calendar).to_be_hidden()
        assert await filter_panel.evaluate(scroll_geometry) == original_scroll
        await calendar_button.click()
        await day.press("Escape")
        await expect(calendar_button).to_be_focused()
        await expect(calendar).to_be_hidden()
        await root.get_by_label("Filter field").first.select_option(label="Score")
        await expect(calendar_button).to_be_hidden()
        await root.get_by_label("Operator").first.select_option("gte")
        await root.get_by_role("spinbutton", name="Value").first.fill("120")

        await root.get_by_role("button", name="Add condition group", exact=True).first.click()
        nested = page.locator(".grid-filter-group")
        await nested.get_by_label("Match this group").select_option("OR")
        await nested.get_by_label("Filter field").first.select_option(label="Score")
        await nested.get_by_label("Operator").first.select_option("lt")
        await nested.get_by_role("spinbutton", name="Value").first.fill("122")
        await nested.get_by_role("button", name="Add condition", exact=True).click()
        await nested.get_by_label("Filter field").nth(1).select_option(label="Score")
        await nested.get_by_role("spinbutton", name="Value").nth(1).fill("123")
        await expect(nested.locator("[data-filter-join]").last).to_have_text("or")
        await expect(page.get_by_role("row")).to_have_count(4)
        await expect(first_field).to_have_css("position", "sticky")
        join = page.get_by_role("combobox", name="Join conditions")
        await join.select_option("OR")
        await expect(page.get_by_role("row")).to_have_count(101)
        await join.select_option("AND")
        await expect(page.get_by_role("row")).to_have_count(4)
        await root.get_by_role("button", name="Reorder condition", exact=True).first.press(
            "ArrowDown"
        )
        await expect(root.locator(":scope > [data-conditions] > :first-child")).to_have_attribute(
            "data-condition-group", ""
        )
        await expect(join).to_have_value("AND")

        await page.get_by_text("Sort", exact=True).click()
        await page.get_by_role("button", name="Add sort field").click()
        await expect(page.get_by_label("Sort field", exact=True)).to_have_count(0)
        await page.get_by_role("button", name="Id", exact=True).click()
        await page.get_by_label("Sort direction").first.select_option("desc")
        await page.get_by_role("button", name="Add sort field").click()
        await page.get_by_role("button", name="Score", exact=True).click()
        await expect(page.get_by_role("row").nth(1)).to_contain_text("Article 123")
        await (
            page.get_by_role("button", name="Reorder sort")
            .nth(1)
            .drag_to(
                page.locator("[data-order-rules=sort] [data-order-rule]").first,
                target_position={"x": 30, "y": 3},
            )
        )
        await expect(page.get_by_role("row").nth(1)).to_contain_text("Article 120")

        group_menu = page.locator("[data-menu=group]")
        await group_menu.locator("summary").click()
        await page.get_by_role("button", name="Add group field").click()
        await expect(page.get_by_label("Group field", exact=True)).to_have_count(0)
        await page.get_by_role("searchbox", name="Find a group field").fill("author")
        await page.get_by_role("button", name="Author · Display Name", exact=True).click()
        await page.get_by_role("button", name="Add subgroup").click()
        await expect(page.get_by_role("button", name="Author · Display Name")).to_be_hidden()
        await page.get_by_role("button", name="Score", exact=True).click()
        await expect(group_menu.locator("[data-menu-label]")).to_have_text("Grouped by 2 fields")
        await (
            page.get_by_role("button", name="Reorder group")
            .nth(1)
            .drag_to(
                page.locator("[data-order-rules=group] [data-order-rule]").first,
                target_position={"x": 30, "y": 3},
            )
        )
        await expect(page.locator(".data-grid > .grid-group").first).to_contain_text("Score")
        await expect(page.locator(".data-grid > .grid-group")).to_have_count(3)
        await page.get_by_role("button", name="Expand all").click()
        await expect(page.get_by_role("row")).to_have_count(4)
        await expect(row_numbers).to_have_text(["1", "2", "3"])
        await expect(record_count).to_have_text("3 records")
        await expect(footer.locator('[data-column="score"]')).to_have_text("Sum 364")
        await page.get_by_role("button", name="Collapse all").click()
        await expect(page.get_by_role("row")).to_have_count(1)

        await find.click()
        await search.fill("Article 123")
        await expect(find_count).to_have_text("1/1")
        await expect(active_match).to_have_text("Article 123")
        await expect(page.locator(".data-grid > .grid-group")).to_have_count(3)
        await expect(page.get_by_role("row")).to_have_count(2)
        await expect(first_field).to_have_text("Score")
        await expect(row_numbers).to_have_text(["3"])
        await search.press("Escape")
        await page.get_by_role("link", name="View", exact=True).click()
        await expect(page.get_by_role("definition").filter(has_text="Article 123")).to_be_visible()
        await page.get_by_role("link", name="Edit", exact=True).click()
        await page.get_by_label("Title").fill("Changed title")
        await page.get_by_role("button", name="Save", exact=True).click()
        await expect(
            page.get_by_role("definition").filter(has_text="Changed title")
        ).to_be_visible()
        await page.go_back()
        await expect(page.get_by_role("button", name="Save", exact=True)).to_be_visible()
        assert await page.evaluate("window.documentSentinel") == sentinel
        await page.goto(f"{url}/fixture-app/article")
        await expect(first_field).to_have_text("Score")
        await expect(first_field).to_have_css("position", "sticky")

        vi = await browser.new_page(locale="vi", storage_state=await page.context.storage_state())
        await vi.goto(f"{url}/fixture-app/article")
        await expect(vi.locator("html")).to_have_attribute("lang", "vi")
        await expect(vi.get_by_role("link", name="Bản ghi mới")).to_be_visible()
        await expect(vi.locator('[data-column="score"].grid-metric')).to_have_text("Tổng 11.175")
        await vi.locator("[data-menu=fields] summary").click()
        await expect(vi.get_by_role("button", name="Ghim Score sang trái")).to_be_visible()
        await vi.locator("[data-menu=group] summary").click()
        await vi.get_by_role("button", name="Thêm trường phân nhóm").click()
        await vi.get_by_role("button", name="Score", exact=True).click()
        await expect(vi.locator("[data-menu=group] [data-menu-label]")).to_have_text(
            "Đã nhóm theo 1 trường"
        )
        await expect(vi.locator("[data-menu=group] option[value=asc]")).to_have_text("Thấp → cao")
        await browser.close()
