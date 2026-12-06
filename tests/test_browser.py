import os
from datetime import datetime
from pathlib import Path

import pytest
from obox import Obox
from obox.auth import create_user
from obox.conf import Settings
from obox.db import Base
from obox.migrations import Migrations
from sqlalchemy import insert

from tests.conftest import serve
from tests.fixture_app.models import Article, Author
from tests.test_foundation import PASSWORD

pytestmark = pytest.mark.skipif(not os.getenv("OBOX_BROWSER"), reason="set OBOX_BROWSER=1")


async def test_browser_navigation_and_virtual_rows(tmp_path: Path):
    from playwright.async_api import async_playwright, expect

    app = Obox(
        Settings(
            apps=["tests.fixture_app"],
            database_url=f"sqlite+aiosqlite:///{tmp_path}/browser.sqlite3",
            secure_cookies=False,
            _env_file=None,
        )
    )
    await Migrations(app.registry, app.engine).upgrade("auth", "head")
    async with app.engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with app.sessions.begin() as session:
        await create_user(session, "admin", PASSWORD, superuser=True)
        await session.execute(insert(Author), [{"display_name": "Author"}])
        await session.execute(
            insert(Article),
            [
                {
                    "title": f"Article {index:03}",
                    "score": index,
                    "author_id": 1,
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
        await page.goto(url + "/_obox")
        sentinel = await page.evaluate("window.documentSentinel")
        await page.get_by_role("link", name="Sign in", exact=True).click()
        await page.get_by_label("Username").fill("admin")
        await page.get_by_label("Password").fill(PASSWORD)
        await page.get_by_role("button", name="Sign in", exact=True).click()
        await page.get_by_role("link", name="Article", exact=True).click()
        await expect(page.get_by_role("row")).to_have_count(101)
        await page.locator("#grid-scroll").evaluate(
            "(element) => element.scrollTop = element.scrollHeight"
        )
        await expect(page.get_by_role("row")).to_have_count(151)
        await page.get_by_text("Columns", exact=True).click()
        await page.get_by_role("checkbox", name="Score").uncheck()
        await expect(page.get_by_role("columnheader", name="Score")).to_be_hidden()
        await page.get_by_role("searchbox", name="Search").fill("Article 123")
        await page.get_by_role("button", name="Apply").click()
        await expect(page.get_by_role("row")).to_have_count(2)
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
        await browser.close()
