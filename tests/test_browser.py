import asyncio
import os
import socket

import pytest
import uvicorn
from checksheet.models import Item
from checksheet.views import ExecutionCalendar, ItemGrid, ItemUpdate
from obox.ui import SegmentedControl
from test_app import PASSWORD, create, login

import settings


@pytest.fixture
async def browser_client(make_client):
    async with make_client(INSTALLED_APPS=[*settings.INSTALLED_APPS, "sample"]) as c:
        await login(c, "admin")
        await c.post("/sample/category/create", data={"name": "Demo"})
        result = await c.post(
            "/sample/entry/create", data={"category_id": "1", "at": "2026-12-25 10:00"}
        )
        assert result.status_code == 303
        yield c


@pytest.mark.skipif(not os.getenv("OBOX_BROWSER"), reason="set OBOX_BROWSER with browser group")
async def test_browser(browser_client, monkeypatch, tmp_path):
    client = browser_client
    from playwright.async_api import async_playwright

    monkeypatch.setattr(ExecutionCalendar, "modal", True)
    await create(client)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    host, port = sock.getsockname()
    ready = asyncio.Event()

    class Server(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets)
            ready.set()

    server = Server(uvicorn.Config(client.app, log_level="warning", lifespan="off", loop="asyncio"))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        await asyncio.wait_for(ready.wait(), 10)
        async with async_playwright() as p:
            browser = await p.chromium.launch(executable_path=os.getenv("OBOX_CHROME"))
            page = await browser.new_page(locale="vi-VN")
            page.set_default_timeout(4500)
            errors = []
            page.on("pageerror", lambda e: errors.append(e.stack))
            url = f"http://{host}:{port}"
            await page.goto(url + "/checksheet/execution/calendar")
            await page.fill("[name=username]", "admin")
            await page.fill("[name=password]", "wrong-password")
            await page.click("button")
            assert (
                await page.locator("form.account-form [role=alert]").inner_text()
                == "Tên người dùng hoặc mật khẩu không đúng"
            )
            assert await page.input_value("[name=username]") == "admin"
            assert await page.input_value("[name=password]") == ""
            await page.fill("[name=password]", PASSWORD)
            await page.click("button")
            await page.wait_for_selector(".month")
            assert not await page.locator(".event-more").count()
            calendar = page.url
            await page.goto(url + "/checksheet/template/1/update")
            await page.fill("[name=items-1-order]", "1")
            await page.click("main button.btn-primary")
            await page.wait_for_selector("main form [role=alert]")
            assert await page.input_value("[name=items-1-order]") == "1"
            await page.fill("[name=items-1-order]", "2")
            await page.click("main button.btn-primary")
            await page.wait_for_url(url + "/checksheet/template")
            await page.goto(calendar)
            await page.click(".event")
            await page.wait_for_selector("dialog[open]")
            picker = page.locator("#modal[open] obox-attachments input[type=file]").first
            await picker.set_input_files([])
            await page.keyboard.press("Escape")
            await page.wait_for_selector("#modal", state="hidden")
            await page.click(".event")
            await picker.set_input_files(
                {"name": "one.txt", "mimeType": "text/plain", "buffer": b"one"}
            )
            await page.click(".record-nav button:last-child")
            await page.click('#discard [value="cancel"]')
            await picker.set_input_files(
                {"name": "two.txt", "mimeType": "text/plain", "buffer": b"two"}
            )
            cards = page.locator(".file-card")
            more = page.locator(".file-more").first
            assert not await more.is_visible()
            await picker.set_input_files(
                {"name": "three.txt", "mimeType": "text/plain", "buffer": b"three"}
            )
            assert await more.inner_text() == "+1 mục khác"
            assert not await cards.last.is_visible()
            await more.click()
            assert await cards.last.is_visible()
            await more.click()
            assert not await cards.last.is_visible()
            await more.click()
            await cards.last.locator("[data-remove]").click()
            assert not await more.is_visible()
            await cards.last.locator("[draggable=true]").drag_to(
                cards.first, target_position={"x": 10, "y": 10}
            )
            names = page.locator(".file-name")
            assert await names.all_text_contents() == ["two.txt", "one.txt"]
            await cards.first.locator("[data-rename]").click()
            await page.fill(".file-bar .form-control", "renamed")
            await page.keyboard.press("Enter")
            approve_btn = page.locator('#modal button[name="intent"][value="approve"]')
            guard_alert = page.locator("#modal [data-guard-alerts]")
            assert await approve_btn.is_visible()
            assert await approve_btn.is_disabled()
            assert await guard_alert.is_visible()
            assert "Cần ngày kiểm tra và trạng thái cho mọi hạng mục" in (
                await guard_alert.inner_text()
            )
            # User selects NG on first item, then clicks smart fill -> preserves NG & fills rest
            await page.locator('#modal label[for="input-items-0-status-2"]').click()
            assert await approve_btn.is_disabled()
            await page.get_by_text("Điền gợi ý").click()
            await page.wait_for_function(
                "() => !document.querySelector('#modal button[value=approve]').disabled"
            )
            assert await page.input_value("[name=check_date]") == str(client.today)
            item0_ng = page.locator('#modal input[name="items-0-status"][value="NG"]')
            item0_ok = page.locator('#modal input[name="items-0-status"][value="OK"]')
            item1_ok = page.locator('#modal input[name="items-1-status"][value="OK"]')
            assert await item0_ng.is_checked()
            assert await item1_ok.is_checked()
            assert not await guard_alert.is_visible()
            # Clearing check_date re-disables approve and shows alert again
            await page.fill("[name=check_date]", "")
            assert await approve_btn.is_disabled()
            assert await guard_alert.is_visible()
            await page.get_by_text("Tất cả OK").click()
            assert await item0_ok.is_checked()
            assert await item1_ok.is_checked()
            assert await approve_btn.is_disabled()
            await page.fill("[name=check_date]", str(client.today))
            assert not await approve_btn.is_disabled()
            assert not await guard_alert.is_visible()
            await page.get_by_text("Lưu", exact=True).click()
            await page.wait_for_selector("dialog[open]", state="hidden")
            await page.wait_for_selector(".event")
            await page.click(".event")
            await page.wait_for_selector(".file-card")
            assert await names.all_text_contents() == ["renamed.txt", "one.txt"]
            await cards.first.locator("[data-remove]").click()
            await page.keyboard.press("Escape")
            await page.click('#discard [value="discard"]')
            await page.wait_for_selector("#modal", state="hidden")
            views = await page.locator("#grid-views a").all_text_contents()
            await page.click('#grid-views a[href="/checksheet/execution"]')
            await page.wait_for_selector(".grid-footer")
            assert await page.locator("#grid-views a").all_text_contents() == views
            assert await page.locator(".app-tabs [aria-current]").inner_text() == "Thực hiện"
            await page.click('nav a[href="/checksheet/dashboard"]')
            await page.wait_for_function(
                "() => document.querySelectorAll('canvas[data-chart]').length === 2"
                " && Object.keys(Chart.instances).length === 2"
            )
            assert await page.evaluate("htmx.version.startsWith('4.')")
            assert await page.evaluate("""async () => {
                await document.fonts.ready
                return document.fonts.check('20px tabler-icons') &&
                    getComputedStyle(document.querySelector('.ti'), '::before').content !== 'none'
            }""")
            assert await page.locator("#c-pending a").inner_text() == "1"
            await page.evaluate("""() => {
                window.firstChart = Chart.getChart(document.querySelector('#c-monthly canvas'))
                obox.refresh('monthly')
            }""")
            await page.wait_for_function("""() => {
                const canvas = document.querySelector('#c-monthly canvas')
                const chart = canvas && Chart.getChart(canvas)
                return chart && chart !== firstChart && !Chart.instances[firstChart.id]
            }""")
            canvas = page.locator("#c-monthly canvas")
            pos = await canvas.evaluate(
                "(c) => Chart.getChart(c).getDatasetMeta(0).data[0].getCenterPoint(true)"
            )
            await canvas.click(position=pos)
            await page.wait_for_url("**/checksheet/execution?where=*")
            assert "Motor" in await page.locator("tbody").inner_text()
            await page.goto(url + "/checksheet/execution/1/update")
            tools_box = await page.locator(".grid-tools").bounding_box()
            body_box = await page.locator(".view-body").bounding_box()
            bottom_box = await page.locator(".view-bottom").bounding_box()
            assert tools_box is not None
            assert body_box is not None
            assert bottom_box is not None
            assert tools_box["y"] < body_box["y"] < bottom_box["y"]
            # Full-page edit: clear check_date -> approve disabled + alert between form & bottom
            full_approve = page.locator('.view-bottom button[name="intent"][value="approve"]')
            full_alert = page.locator(".view-alerts[data-guard-alerts]")
            assert not await full_approve.is_disabled()
            assert not await full_alert.is_visible()
            await page.fill("#record-form [name=check_date]", "")
            assert await full_approve.is_disabled()
            assert await full_alert.is_visible()
            alert_box = await full_alert.bounding_box()
            assert alert_box is not None
            assert body_box["y"] < alert_box["y"] < bottom_box["y"]
            await page.locator('#record-form label[for="input-items-0-status-2"]').click()
            await page.locator(".view-bottom").get_by_text("Điền gợi ý").click()
            await page.wait_for_function(
                "() => !document.querySelector('.view-bottom button[value=approve]').disabled"
            )
            assert await page.locator(
                '#record-form input[name="items-0-status"][value="NG"]'
            ).is_checked()
            assert not await full_alert.is_visible()
            await page.goto(url + "/checksheet/execution?sort=item.code&page=1")
            toolbar = page.locator(".grid-custom")
            search_input = toolbar.locator("input[type=search]")
            await search_input.focus()
            await search_input.fill("B")
            await page.wait_for_url(url + "/checksheet/execution?sort=item.code&f.item.category=B")
            assert await search_input.evaluate("el => el === document.activeElement")
            clear_btn = toolbar.locator("[data-clear]")
            assert await clear_btn.inner_text() == "0 phiếu"
            await clear_btn.click()
            await page.wait_for_url(url + "/checksheet/execution?sort=item.code")
            assert await search_input.input_value() == ""
            assert not await clear_btn.count()
            assert "Motor" in await page.locator("tbody").inner_text()
            await page.goto(url + "/checksheet/execution")
            filters = page.locator("[data-menu=filter]")
            await filters.locator("summary").click()
            await filters.locator(".filter-lookup input").fill("Ngày kế hoạch")
            await filters.locator(".grid-options button:visible").click()
            await filters.locator("[data-editor] > button").last.click()
            await filters.locator(".filter-heading .ti-layout-list").click()
            await filters.locator(".filter-heading .ti-plus").last.click()
            for line in await filters.locator(".filter-line").all():
                await line.locator("select").first.select_option("planned_date")
                await line.locator("input").fill(str(client.today))
                assert await line.evaluate("el => el.offsetHeight") == 28
            await filters.locator("[data-apply]").click()
            await page.wait_for_url("**/checksheet/execution?where=*")
            await filters.locator("summary").click()
            assert await filters.locator(".filter-line").count() == 4
            assert await filters.locator(".grid-rule > select:visible").evaluate_all(
                "els => els.map(el => el.value)"
            ) == ["AND", "OR", "AND"]
            await page.goto(url + "/checksheet/query")
            await page.click("#c-submit button")
            await page.wait_for_selector("#error-category.text-danger")
            await page.select_option("[name=category]", "A")
            await page.click("details:has([name=devices]) summary")
            await page.click("[name=devices][value=AX]")
            await page.keyboard.press("Escape")
            for key in ("start", "end"):
                await page.fill(f"[name=period-{key}]", str(client.today))
            await page.click("#c-submit button")
            await page.wait_for_selector("#c-results td")
            async with client.reg.database.session() as db:
                db.add_all(
                    [Item(category="B", code=f"B{i:03}", name=f"Pump {i}") for i in range(80)]
                )
                await db.commit()
            with monkeypatch.context() as patch:
                loader = client.reg.env.loader
                patch.setattr(loader, "searchpath", [str(tmp_path), *loader.searchpath])
                (tmp_path / "navigation.html").write_text(
                    '{% extends "record.html" %}'
                    "{% block tools %}"
                    "{{ c.next_record }} {{ obj.name }} {{ c.prev_record }} {{ c.close }}"
                    "{% endblock %}"
                )
                patch.setattr(ItemUpdate, "template_name", "navigation.html")
                listing = url + "/checksheet/item?sort=-code&f.category=B"
                await page.goto(listing)
                await page.goto(url + "/checksheet/item/57/update", referer=listing)
                await page.click('[data-step="1"]')
                await page.wait_for_selector("[name=code][value=B054]")
                await page.wait_for_selector('[data-step="-1"]:enabled')
                await page.fill("[name=code]", "changed")
                await page.click('[data-step="-1"]')
                await page.click('#discard [value="cancel"]')
                await page.click("[data-record-close]")
                await page.click('#discard [value="discard"]')
                await page.wait_for_url(listing)
            with monkeypatch.context() as patch:
                for name in ("f.category", "q"):
                    control = SegmentedControl(
                        name=name, emit="obox:filter", options={"": "All", "B": "B"}
                    )
                    patch.setitem(client.reg.nodes[ItemGrid], name, control)
                await page.goto(url + "/checksheet/item?sort=code&page=2")
                await page.evaluate("""() => {
                    window.signals = []
                    document.addEventListener("obox:filter", e => signals.push(e.detail.name))
                    document.querySelectorAll('.segmented-control input[value="B"]').forEach(
                        input => input.click()
                    )
                }""")
                await page.wait_for_url(url + "/checksheet/item?sort=code&f.category=B&q=B")
                assert await page.evaluate("window.signals") == ["f.category", "q"]
                assert await page.locator(".segmented-control :checked").count() == 2
                assert "Motor" not in await page.locator("tbody").inner_text()
                await page.click('.segmented-control label[for="q-1"]')
                await page.wait_for_url(url + "/checksheet/item?sort=code&f.category=B")
            await page.goto(url + "/checksheet/item?group=&sort=")
            for key, field, label in [("group", "category", "Nhóm"), ("sort", "code", "Mã")]:
                menu = page.locator(f"[data-menu={key}]")
                await menu.locator("summary").click()
                await menu.locator("input").fill(label)
                await menu.locator(".grid-options button:visible").click()
                assert await menu.locator(".grid-rule select").first.input_value() == field
                await menu.locator("[data-apply]").click()
                await page.wait_for_url(f"**/*{key}={field}*")
            await page.click(".grid-toggle")
            assert not await page.locator("#grid-views").is_visible()
            await page.click(".grid-toggle")
            assert await page.locator("#grid-views").is_visible()
            name_head = page.locator('th[data-field="name"]')
            cat_head = page.locator('th[data-field="category"]')
            assert await name_head.evaluate("el => el.getBoundingClientRect().width") == 185
            assert await cat_head.evaluate("el => el.getBoundingClientRect().width") == 185
            name_handle = name_head.locator(".grid-resize")
            assert await name_handle.evaluate("el => getComputedStyle(el).cursor") == "col-resize"
            before_url = page.url
            box = await name_handle.bounding_box()
            assert box is not None
            await page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            await page.mouse.down()
            await page.mouse.move(box["x"] + box["width"] / 2 + 100, box["y"] + box["height"] / 2)
            await page.mouse.up()
            assert page.url == before_url
            assert await name_head.evaluate("el => el.getBoundingClientRect().width") == 285
            assert (
                await page.locator('td[data-field="name"]')
                .first.evaluate("el => el.getBoundingClientRect().width")
                == 285
            )
            assert await cat_head.evaluate("el => el.getBoundingClientRect().width") == 185
            cat_box = await cat_head.locator(".grid-resize").bounding_box()
            assert cat_box is not None
            await page.mouse.move(
                cat_box["x"] + cat_box["width"] / 2, cat_box["y"] + cat_box["height"] / 2
            )
            await page.mouse.down()
            await page.mouse.move(
                cat_box["x"] + cat_box["width"] / 2 - 300, cat_box["y"] + cat_box["height"] / 2
            )
            await page.mouse.up()
            assert await cat_head.evaluate("el => el.getBoundingClientRect().width") == 60
            await page.click("[data-menu=fields] summary")
            await page.wait_for_selector("[data-menu=fields] input[type=search]:focus")
            await page.locator("[data-menu=fields] .grid-grip").first.press("ArrowDown")
            assert (
                await page.locator("thead [data-field]").first.get_attribute("data-field") == "code"
            )
            await page.click('[data-menu=fields] input[value="code"]')
            assert not await page.locator('th[data-field="code"]').is_visible()
            await page.click("[data-menu=fields] summary")
            await page.locator(".grid-scroll").evaluate("el => el.scrollTop = el.scrollHeight")
            await page.wait_for_selector('[data-status]:has-text("50 / 81")')
            assert await page.locator("tbody tr").count() < 40
            await page.click("[data-menu=find] summary")
            await page.click("[data-menu=find] [aria-expanded=false]")
            assert await page.locator("[data-menu=find] [name=q]").is_visible()
            await page.click("[data-menu=find] [aria-expanded=true]")
            await page.fill("[data-menu=find] [data-editor] input", "Pump 79")
            assert await page.locator(".grid-current").inner_text() == "Pump 79"
            await page.click("[data-menu=find] summary")
            await page.locator(".grid-current").locator("..").locator(".grid-record-link").click()
            await page.wait_for_selector("dialog[open]")
            previous = page.locator('[data-step="-1"]')
            following = page.locator('[data-step="1"]')
            assert await following.is_disabled()
            await previous.click()
            await page.wait_for_selector("dialog [name=code][value=B078]")
            await following.click()
            await page.wait_for_selector("dialog [name=code][value=B079]")
            await page.click(".record-nav button:last-child")
            await page.locator(".grid-scroll").evaluate("el => el.scrollTop = 0")
            await page.get_by_text("Nhóm · B (80)").click()
            assert await page.locator("tbody tr:not(.grid-space)").count() == 3
            await page.get_by_text("Nhóm · B (80)").click()
            await page.click("[data-menu=filter] summary")
            await page.get_by_text("Thêm điều kiện", exact=True).click()
            await page.fill("[data-menu=filter] .filter-line input", "A")
            await page.click("[data-menu=filter] [data-apply]")
            await page.wait_for_url("**/*where=*")
            assert "Motor" in await page.locator("tbody").inner_text()
            assert "Pump" not in await page.locator("tbody").inner_text()
            await page.click(".grid-record-link")
            await page.wait_for_selector("dialog[open]")
            assert await previous.is_disabled()
            assert await following.is_disabled()
            await page.keyboard.press("Escape")
            assert (
                await page.locator("thead [data-field]").first.get_attribute("data-field") == "code"
            )
            assert not await page.locator('th[data-field="code"]').is_visible()
            assert await name_head.evaluate("el => el.getBoundingClientRect().width") == 285
            assert await cat_head.evaluate("el => el.getBoundingClientRect().width") == 60
            await name_head.locator(".grid-resize").dblclick()
            assert await name_head.evaluate("el => el.getBoundingClientRect().width") == 185
            for _ in range(4):
                await create(client)
            await page.goto(calendar)
            assert await page.locator(".event:visible").count() == 3
            await page.get_by_text("+2 mục khác", exact=True).click()
            extra = page.locator(".day-events:visible .event")
            assert await extra.count() == 2
            await extra.first.click()
            await page.wait_for_selector("#modal[open]")
            assert not await extra.count()
            client.reg.settings.FK_AUTOCOMPLETE_THRESHOLD = 0
            await page.goto(url + "/sample/entry/1/update")
            lookup = page.locator("obox-lookup input[type=search]")
            assert await lookup.input_value() == "Demo"
            await lookup.fill("De")
            await page.wait_for_selector("obox-lookup option", state="attached")
            await lookup.fill("Demo (#1)")
            assert await page.input_value("[name=category_id]") == "1"
            assert await page.input_value("[name=at]") == "2026-12-25 10:00"
            await page.click("main button.btn-primary")
            await page.wait_for_url("**/sample/entry")
            assert not errors
            await browser.close()
    finally:
        server.should_exit = True
        await task
