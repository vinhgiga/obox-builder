from checksheet.models import Execution, Item
from checksheet.views import Dashboard, ExecutionCalendar, ExecutionGrid, ExecutionUpdate
from obox import Page, ViewNode
from obox import ui as c
from test_app import EDIT, create, login


def test_reusable_slots():
    search = c.Icon("search")

    class Controls(ViewNode):
        first = c.Button("One", icon=search)
        second = c.Button("Two", icon=search)

    assert issubclass(Page, ViewNode)
    nodes = c.graph(Controls)
    assert nodes["first--icon"].name == "first--icon"
    assert nodes["second--icon"].name == "second--icon"
    assert not hasattr(search, "name")


async def test_toolbar_slots(make_client, monkeypatch, tmp_path):
    class Controls(ViewNode):
        template_name = "controls.html"
        term = c.TextInput("Term")
        run = c.Button(
            "Run",
            icon=c.Icon("search"),
            variant="outline",
            right_section=c.Badge(data=Item, radius="xl", size="md", variant="light"),
            perm="checksheet.execution.approve",
        )
        status = c.Component(template_name="status.html", marker=c.Icon("check"), keys=[term])

    monkeypatch.setattr(ExecutionGrid, "toolbar", Controls)
    monkeypatch.chdir(tmp_path)
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "controls.html").write_text("{{ c.term }}{{ c.run }}{{ c.status }}")
    (templates / "status.html").write_text("{{ slots.marker }}<b>{{ values.term }}</b>")
    async with make_client() as client:
        await login(client, "admin")
        path = "/checksheet/execution"
        html = (await client.get(path)).text
        assert "btn-outline-primary" in html
        assert 'id="c-run--icon"' in html
        assert html.count('id="c-run--right_section"') == 1
        assert "radius-xl bg-primary-lt" in html
        assert ">1 </span>" in html
        assert 'hx-include="#c-term"' in html
        partial = await client.get(path + "/_c/status", params={"term": "<x>"})
        assert "ti-check" in partial.text
        assert "<b>&lt;x&gt;</b>" in partial.text
        assert "grid-table" not in partial.text
        await login(client, "inspector")
        assert 'id="c-run"' not in (await client.get(path)).text
        assert (await client.get(path + "/_c/run--right_section")).status_code == 403


async def test_button_handler(make_client, monkeypatch):
    calls = []

    async def apply(ctx, queryset):
        calls.append((ctx.user.username, ctx.values.qty))

    class Controls(ViewNode):
        qty = c.NumberInput(required=True)
        submit = c.Button("Apply", keys=[qty], onclick=apply, perm="checksheet.execution.approve")

    monkeypatch.setattr(ExecutionGrid, "toolbar", Controls)
    async with make_client() as client:
        await login(client, "admin")
        url = "/checksheet/execution/_c/submit"
        assert f'hx-post="{url}"' in (await client.get("/checksheet/execution")).text
        assert (await client.get(url)).status_code == 200
        assert (await client.post(url)).status_code == 422
        assert (await client.post(url, headers={"X-CSRF-Token": "wrong"})).status_code == 403
        assert (await client.post("/checksheet/execution/_c/qty")).status_code == 405
        assert calls == []
        assert (await client.post(url, data={"qty": "4"})).status_code == 204
        assert (await client.post(url, data={"qty": "0"})).status_code == 204
        await login(client, "inspector")
        assert (await client.post(url, data={"qty": "1"})).status_code == 403
        assert calls == [("admin", 4.0), ("admin", 0.0)]


async def test_shared_queryset(make_client, monkeypatch):
    calls = []

    async def inspect_rows(ctx, queryset):
        assert queryset is ctx.queryset
        calls.append([row.id for row in await ctx.db.scalars(queryset)])

    def restrict(self, ctx, queryset):
        return queryset.where(Execution.id == 1)

    for view in (ExecutionGrid, ExecutionCalendar, ExecutionUpdate, Dashboard):
        monkeypatch.setattr(
            view,
            "inspect_rows",
            c.Button("Inspect", name="inspect_rows", onclick=inspect_rows),
            raising=False,
        )
    monkeypatch.setattr(
        Dashboard, "get_queryset", lambda self, ctx, qs: ctx.q(Execution), raising=False
    )
    monkeypatch.setattr(ExecutionUpdate, "get_queryset", restrict, raising=False)
    monkeypatch.setattr(ExecutionGrid, "page_size", 1, raising=False)
    async with make_client() as client:
        await login(client, "admin")
        await create(client)
        await create(client)
        for path, query, ids in [
            ("/checksheet/dashboard", "", [1, 2]),
            ("/checksheet/execution", "?f.item.category=A", [1, 2]),
            ("/checksheet/execution", "?f.item.category=B", []),
            ("/checksheet/execution/calendar", "?month=2000-01", []),
            (EDIT, "", [1]),
        ]:
            response = await client.post(path + "/_c/inspect_rows" + query)
            assert response.status_code == 204
            assert calls.pop() == ids
        assert (await client.get("/checksheet/execution/2/edit")).status_code == 404
        assert (
            await client.post("/checksheet/execution/2/edit/_c/inspect_rows")
        ).status_code == 404
        assert (await client.post(EDIT + "/_c/all_ok")).status_code == 405
        assert not calls


async def test_labeled_controls(make_client, monkeypatch):
    class Controls(ViewNode):
        term = c.TextInput("Search", show_label=True, description="By code")
        scope = c.RadioGroup("Scope", options={"a": "All", "b": "Some"}, default="b")
        device = c.RadioGroup("Device", data=Item, text="name")

    monkeypatch.setattr(ExecutionGrid, "toolbar", Controls)
    async with make_client() as client:
        await login(client, "admin")
        path = "/checksheet/execution/_c/"
        html = (await client.get(path + "term")).text
        assert 'for="input-term"' in html
        assert "By code" in html
        html = (await client.get(path + "scope")).text
        assert 'value="b" checked' in " ".join(html.split())
        html = (await client.get(path + "scope?scope=a")).text
        assert 'value="a" checked' in " ".join(html.split())
        html = (await client.get(path + "device")).text
        assert "Device" in html
        assert "Motor" in html


async def test_segmented_control(make_client, monkeypatch):
    class Controls(ViewNode):
        category = c.SegmentedControl(
            "Category",
            field_name="f.item.category",
            emit="obox:filter",
            options={"": "All", "A": "Pump", "B": "Other"},
        )

    monkeypatch.setattr(ExecutionGrid, "toolbar", Controls)
    async with make_client() as client:
        await login(client, "admin")
        await create(client)
        path = "/checksheet/execution"
        page = await client.get(path)
        assert 'data-emit="obox:filter"' in page.text
        assert 'value="" checked' in page.text
        page = await client.get(path, params={"f.item.category": "B"})
        assert 'value="B" checked' in page.text
        assert "Motor" not in page.text
        part = await client.get(path + "/_c/category", params={"f.item.category": "A"})
        assert 'value="A" checked' in part.text
        assert 'name="f.item.category"' in part.text
        assert "Pump" in part.text


async def test_select_label_decoupled_from_text(make_client, monkeypatch):
    import pytest

    for cls in (c.Select, c.MultiSelect, c.TreeSelect, c.Autocomplete, c.RadioGroup):
        with pytest.raises(TypeError, match="use 'text'"):
            cls("UI Label", data=Item, option_label="name")

    class Controls(ViewNode):
        by_id = c.Select("UI Label", data=Item, show_label=True)
        by_cat = c.Select("Category Label", data=Item, value="category", show_label=True)
        multi = c.MultiSelect("Thiết bị", data=Item, value="code", text="name")
        tree = c.TreeSelect("Tree Label", data=Item, group_by="category")
        radio = c.RadioGroup("Radio Label", data=Item)
        auto = c.Autocomplete("Auto Label", data=Item)

    monkeypatch.setattr(ExecutionGrid, "toolbar", Controls)
    async with make_client() as client:
        await login(client, "admin")
        path = "/checksheet/execution/_c/"

        # value="id", no text -> uses str(Item) and renders UI label
        html_id = (await client.get(path + "by_id")).text
        assert "UI Label" in html_id
        assert "Motor" in html_id

        # value="category", no text -> renders UI label and distinct category values
        html_cat = (await client.get(path + "by_cat")).text
        assert "Category Label" in html_cat
        assert '<option value="A">A</option>' in html_cat

        # MultiSelect uses label for UI and text for option display
        html_multi = (await client.get(path + "multi")).text
        assert "Thiết bị" in html_multi
        assert "Motor" in html_multi
        assert 'value="AX"' in html_multi

        # TreeSelect & RadioGroup default to str(Item) when value="id" and text is omitted
        html_tree = (await client.get(path + "tree")).text
        assert "Tree Label" in html_tree
        assert "Motor" in html_tree

        html_radio = (await client.get(path + "radio")).text
        assert "Radio Label" in html_radio
        assert "Motor" in html_radio

        # Autocomplete with value="id" and no text searches default cols and returns str(Item)
        html_auto = (await client.get(path + "auto/options?q=Mo")).text
        assert "Motor" in html_auto


async def test_smart_fill_uses_form_draft_and_approve_guard(client):
    import json

    await create(client)
    html = (await client.get(EDIT)).text
    assert 'name="intent" value="approve" form="record-form" disabled' in html
    assert "Cần ngày kiểm tra và trạng thái cho mọi hạng mục" in html
    assert html.index('class="view-body"') < html.index('class="view-alerts"')
    assert html.index('class="view-alerts"') < html.index('class="view-bottom"')
    assert 'data-fill=\'{"items.*.status": "OK"}\'' in html

    # smart_fill preserves unsaved draft inputs and fills empty ones
    res = await client.post(
        EDIT + "/_c/smart_fill",
        data={
            "check_date": "2026-12-30",
            "items-0-id": "1",
            "items-0-status": "NG",
            "items-1-id": "2",
        },
    )
    assert res.status_code == 200
    patch = json.loads(res.headers["HX-Trigger"])["obox:patch"]
    assert patch == {
        "check_date": "2026-12-30",
        "items-0-status": "NG",
        "items-1-status": "OK",
    }


async def test_filter_and_fill_startup_validation(make_client, monkeypatch):
    import pytest

    class BadFilterToolbar(ViewNode):
        bad = c.TextInput("Bad", filter="unknown_field")

    monkeypatch.setattr(ExecutionGrid, "toolbar", BadFilterToolbar)
    with pytest.raises(ValueError, match="not in filters"):
        async with make_client():
            pass

    monkeypatch.undo()

    class BadFillToolbar(ViewNode):
        bad = c.Button("Bad", fill={"missing_rel.*.status": "OK"})

    monkeypatch.setattr(ExecutionUpdate, "bottom_toolbar", BadFillToolbar)
    with pytest.raises(ValueError, match="unknown inline relation"):
        async with make_client():
            pass
