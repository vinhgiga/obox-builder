import re
from base64 import b64decode

from checksheet.models import Execution, ExecutionItem, Item
from obox import ui
from obox.query import Count, Predicate, Query
from sqlalchemy import select
from test_app import BASE, EDIT, create, form, login


async def test_matrix(client):
    c = client
    await create(c)
    for principal in (None, "nobody", "inspector", "admin"):
        await login(c, principal)
        for s in c.reg.routes.values():
            path = s.path.replace("{id}", "1")
            allowed = (
                s.perm is None
                or principal == "admin"
                or (
                    principal == "inspector"
                    and (
                        s.name
                        in {
                            "checksheet.execution.list",
                            "checksheet.execution.overdue",
                            "checksheet.execution.calendar",
                            "checksheet.execution.update",
                            "checksheet.execution.read",
                            "checksheet.execution.create",
                            "checksheet.item.list",
                        }
                        or (s.action in ("list", "view") and c.reg.nodes[s.view])
                    )
                )
            )
            paths = [path]
            for name, node in c.reg.nodes[s.view].items():
                if isinstance(node, ui.Button) and node.selection and s.action != "list":
                    continue
                paths.append(path + "/_c/" + name)
                if isinstance(node, ui.Autocomplete):
                    paths.append(paths[-1] + "/options")
            for url in paths:
                r = await c.get(url)
                expected = 303 if not principal else 403
                if allowed:
                    expected = 200
                    prefix = s.name.rsplit(".", 1)[0]
                    if "{id}" in s.path and (
                        s.name.split(".")[1] in ["schedule", "survey"] or principal == "inspector"
                    ):
                        expected = 404
                    elif (
                        (url.endswith("/_c/approve") and principal == "admin")
                        or (url.endswith("/_c/add_schedules") and principal == "inspector")
                        or (
                            url.endswith("/_c/save_add")
                            and (s.perm is None or f"{prefix}.create" not in c.reg.routes)
                        )
                        or (
                            url.endswith("/_c/save_edit")
                            and (s.perm is None or f"{prefix}.update" not in c.reg.routes)
                        )
                        or (
                            url.endswith("/_c/delete")
                            and (s.action != "update" or f"{prefix}.delete" not in c.reg.routes)
                        )
                    ):
                        expected = 403
                    elif url.endswith("/_c/results"):
                        expected = 422
                assert r.status_code == expected, (principal, url, r.status_code, r.text[:160])
            if "POST" in s.methods and not allowed:
                assert (await c.post(path, data={"x": 1})).status_code == (
                    303 if not principal else 403
                )


async def test_queries(client):
    c = client
    await create(c)
    grid = await c.get("/checksheet/execution")
    assert "Phê duyệt" not in grid.text
    for _ in range(5):
        await create(c)
    assert (await c.get("/checksheet/execution")).headers["X-Obox-Queries"] == grid.headers[
        "X-Obox-Queries"
    ]
    dashboard = await c.get("/checksheet/dashboard")
    assert dashboard.headers["X-Obox-Queries"] == "2"
    assert "every 300s [!document.hidden]" in dashboard.text
    assert (
        await c.get("/checksheet/execution", params={"where": '{"created_by_id":1}'})
    ).status_code == 422
    assert (await c.get("/checksheet/execution?sort=created_by_id")).status_code == 422
    assert (await c.get("/checksheet/lookup/_c/device/options?q=M")).text.strip() == ""
    async with c.reg.database.session() as db:
        pred = Predicate({"items": {"every": {"status": "OK"}}})
        assert not list(await db.scalars(select(Execution).where(pred.sql(Execution))))
        row = await db.get(Execution, 1)
        await db.execute(ExecutionItem.__table__.delete().where(ExecutionItem.execution_id == 1))
        assert list(await db.scalars(select(Execution).where(pred.sql(Execution)))) == [row]
        stmt = Query(
            Item,
            group_by=["category"],
            aggregates={"n": Count()},
            having={"n": {"gt": 0}},
            order_by=["-n"],
        ).compile()
        assert (await db.execute(stmt)).all() == [("A", 1)]


async def test_files_delete(client):
    c = client
    await create(c)
    assert (
        await c.post(EDIT, data=form(c), files={"items-0-attachments": ("x.png", b"bad")})
    ).status_code == 422
    assert (
        await c.post(EDIT, data=form(c), files={"items-0-attachments": ("x.txt", b"ok")})
    ).status_code == 303
    assert list(c.reg.settings.MEDIA_ROOT.glob("*/*/*"))
    assert (await c.post(BASE + "/1/delete")).status_code == 303
    assert not list(c.reg.settings.MEDIA_ROOT.glob("*/*/*"))


async def test_attachment_edit(client):
    c = client
    await create(c)
    field = "items-0-attachments"
    webp = b64decode(
        "UklGRkAAAABXRUJQVlA4WAoAAAAQAAAAAAAAAAAAQUxQSAIAAAAAAFZQOCAYAAAAMAEAnQEqAQABAAFAJiWkAANwAP79NmgA"
    )
    files = [(field, ("photo.webp", webp)), (field, ("notes.txt", b"ok"))]
    assert (await c.post(EDIT, data=form(c), files=files)).status_code == 303
    html = (await c.get(EDIT)).text
    photo, notes = re.findall(r'href="/_files/(\d+)"[^>]*>[^<]+</a>', html)
    url = f"/_files/{photo}"
    preview = await c.get(url + "?preview")
    assert preview.headers["content-type"] == "image/webp"
    assert preview.headers["content-disposition"].startswith("inline")
    data = {**form(c), field + "-files": [notes, photo], f"{field}-filename-{photo}": "new.webp"}
    assert (await c.post(EDIT, data=data)).status_code == 303
    html = (await c.get(EDIT)).text
    assert html.index("notes.txt") < html.index("new.webp")
    assert 'attachment; filename="new.webp"' in (await c.get(url)).headers["content-disposition"]
    assert (
        await c.post(EDIT, data={**form(c), f"{field}-filename-{photo}": "bad.html"})
    ).status_code == 422
    assert (await c.post(EDIT, data={**form(c), field + "-remove": photo})).status_code == 303
    assert (await c.get(url)).status_code == 404
    assert (await c.get(f"/_files/{notes}")).content == b"ok"


async def test_roles(client):
    c = client
    await login(c, "inspector")
    await create(c)
    assert (await c.post(EDIT, data=form(c))).status_code == 303
    assert "Phê duyệt" not in (await c.get(EDIT)).text
    assert (await c.post(EDIT, data={**form(c), "intent": "approve"})).status_code == 403
    await login(c, "approver")
    assert (await c.get(EDIT)).status_code == 404
    await login(c, None)
    for _ in range(5):
        assert (await c.post("/checksheet/survey/new", data={"feedback": "hi"})).status_code == 200
    assert (await c.post("/checksheet/survey/new", data={"feedback": "hi"})).status_code == 429


async def test_grid_toolbar(client, monkeypatch, tmp_path):
    await create(client)
    url = "/checksheet/execution"
    params = {"f.item.category": "A", "sort": "planned_date", "page": "1"}
    html = (await client.get(url, params=params)).text
    assert html.index("<h2>") < html.index('class="grid-custom"') < html.index('data-menu="fields"')
    assert 'name="sort" value="planned_date"' in html
    assert 'name="page"' not in html
    assert 'href="/checksheet/execution?sort=planned_date"' in html
    assert "1 phiếu" in html
    assert 'id="c-clear--icon"' in html
    assert "grid-custom" not in (await client.get("/checksheet/template")).text

    async def context(ctx, queryset):
        return {"note": ctx.params["note"]}

    toolbar = client.reg.routes["checksheet.execution.list"].view.toolbar
    monkeypatch.setattr(toolbar, "context", context, raising=False)
    monkeypatch.setattr(toolbar, "template_name", "custom.html")
    (tmp_path / "custom.html").write_text("<button>{{ note }}</button>")
    loader = client.reg.env.loader
    monkeypatch.setattr(loader, "searchpath", [str(tmp_path), *loader.searchpath])
    result = await client.get(url, params={"note": "<x>"}, headers={"HX-Request": "true"})
    assert "<button>&lt;x&gt;</button>" in result.text
    assert 'data-menu="sort"' in result.text


async def test_error_page(client):
    missing = await client.get("/missing")
    assert missing.status_code == 404
    assert "Không tìm thấy trang" in missing.text
    assert 'href="/"' in missing.text
    assert "Về trang chủ" in missing.text
    assert "Quay lại" in missing.text

    url = "/checksheet/execution?f.result_status=1"
    page = await client.get(url)
    assert "Lỗi 422" in page.text
    assert "result_status" in page.text
    fragment = await client.get(url, headers={"HX-Request": "true"})
    assert fragment.status_code == 422
    assert "result_status" in fragment.text
    assert "<html" not in fragment.text
    assert "Về trang chủ" not in fragment.text


async def test_invalid_grid_query(client):
    calendar = await client.get("/checksheet/execution/calendar?month=2026-13")
    assert calendar.status_code == 422
    assert "month" in calendar.text
    assert "YYYY-MM" in calendar.text
    for params, details in [
        ({"where": '{"planned_date":null,"result_status":null}'}, ["result_status", "filters"]),
        ({"where": '{"item.code":null}'}, ["item.code", "filters"]),
        ({"where": "{"}, ["JSON", "where"]),
        ({"where": '{"OR":{}}'}, ["OR", "mảng"]),
        ({"where": '{"planned_date":{"bad":1}}'}, ["planned_date", "bad"]),
        ({"where": '{"planned_date":{"in":1}}'}, ["planned_date", "in", "mảng"]),
        ({"f.planned_date": "private-value"}, ["planned_date", "Giá trị"]),
        ({"f.<script>": "1"}, ["&lt;script&gt;", "filters"]),
        ({"page": "abc"}, ["page", "số nguyên"]),
    ]:
        response = await client.get("/checksheet/execution", params=params)
        assert response.status_code == 422
        assert all(detail in response.text for detail in details), response.text
        assert "private-value" not in response.text


async def test_grid_controls(client):
    await create(client)
    url = "/checksheet/execution"
    for params in [
        {"group": "created_by_id"},
        {"sort": "item.code,-item.code"},
        {"group": "item.name,created_by_id"},
        {"sort": "planned_date,created_by_id"},
    ]:
        response = await client.get(url, params=params)
        assert response.status_code == 422
        assert next(iter(params)) in response.text
    params = {
        "sort": "-planned_date,item.code",
        "group": "item.category,-check_date",
        "where": (
            '{"AND":[{"check_date":null},{"OR":[{"item.category":"A"},{"item.category":"B"}]}]}'
        ),
        "q": "Motor",
    }
    result = await client.get(url, params=params)
    assert result.status_code == 200
    assert 'data-total="1"' in result.text
    assert "Nhóm · A (1)" in result.text
    assert "Ngày kiểm tra · (Trống) (1)" in result.text
    assert 'data-total="0"' in (await client.get(url, params={**params, "q": "Pump"})).text
    for test, total in [("empty", 0), ("filled", 1)]:
        response = await client.get(
            url, params={"where": '{"item.category":{"' + test + '":true}}'}
        )
        assert f'data-total="{total}"' in response.text
