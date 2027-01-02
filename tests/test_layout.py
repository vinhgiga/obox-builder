import json

import pytest
from checksheet.models import Item
from checksheet.views import Dashboard, ExecutionGrid, QueryView
from obox import ViewNode
from obox import ui as c
from obox.ui import theme
from obox.views import uses_layout
from test_app import login


def test_theme_helpers():
    assert "btn-primary" in theme.button_classes()
    assert "btn-outline-danger" in theme.button_classes(color="danger", variant="outline")
    assert "btn-ghost-secondary" in theme.button_classes(color="secondary", variant="subtle")
    assert "bg-blue-lt" in theme.button_classes(color="blue", variant="light")
    assert "bg-green text-white" in theme.badge_classes(color="green", variant="filled")
    assert "border-red text-red" in theme.badge_classes(color="red", variant="outline")
    assert theme.input_classes(size="sm", radius="md") == "form-control-sm radius-md"
    assert theme.gap_class("md") == "gap-3"
    assert theme.grid_gap_class("lg") == "g-4"
    assert theme.icon_class("ti-plus") == "icon ti ti-plus"
    assert theme.icon_class("plus") == "icon ti ti-plus"


def test_uses_layout_and_conflict():
    class OnlyLayout(ViewNode):
        def layout(self, ctx):
            return c.Stack()

    class OverrideTemplate(OnlyLayout):
        template_name = "page.html"

    class OverrideLayout(OverrideTemplate):
        def layout(self, ctx):
            return c.Group()

    class Conflict(ViewNode):
        template_name = "page.html"

        def layout(self, ctx):
            return c.Stack()

    assert uses_layout(OnlyLayout) is True
    assert uses_layout(OverrideTemplate) is False
    assert uses_layout(OverrideLayout) is True
    with pytest.raises(ValueError, match="either layout\\(\\) or template_name"):
        uses_layout(Conflict)


async def test_page_layout_primitives_and_pull_on_render(client, monkeypatch, tmp_path):
    rendered = []

    def make_renderer(name):
        def render(ctx, qs):
            rendered.append(name)
            return f"rendered-{name}"

        return render

    monkeypatch.setattr(
        Dashboard, "used_box", c.Component(render=make_renderer("used")), raising=False
    )
    Dashboard.used_box.name = "used_box"
    monkeypatch.setattr(
        Dashboard, "unused_box", c.Component(render=make_renderer("unused")), raising=False
    )
    Dashboard.unused_box.name = "unused_box"
    monkeypatch.setitem(client.reg.nodes[Dashboard], "used_box", Dashboard.used_box)
    monkeypatch.setitem(client.reg.nodes[Dashboard], "unused_box", Dashboard.unused_box)

    loader = client.reg.env.loader
    monkeypatch.setattr(loader, "searchpath", [str(tmp_path), *loader.searchpath])
    (tmp_path / "snippet.html").write_text("<p class='custom-snippet'>{{ note }}</p>")

    def custom_layout(self, ctx):
        v = self
        return c.Stack(gap="lg")[
            c.Card(
                title="Summary",
                subtitle="Sub",
                footer="Footer text",
                size="sm",
            )[
                c.Group(gap="sm", justify="between")[v.used_box, None, False],
            ],
            c.Tabs(default="charts", variant="pills")[
                c.TabPanel("Overview", icon="home", value="overview")[v.overdue],
                c.TabPanel("Charts", value="charts")[v.monthly],
            ],
        ]

    monkeypatch.setattr(Dashboard, "layout", custom_layout)
    html = (await client.get("/checksheet/dashboard")).text
    assert "obox-stack" in html
    assert "gap-4" in html
    assert "card-sm" in html
    assert "card-title" in html
    assert "Summary" in html
    assert "card-subtitle" in html
    assert "Sub" in html
    assert "card-footer" in html
    assert "Footer text" in html
    assert "nav-pills" in html
    assert "ti-home" in html
    assert 'aria-selected="true">Charts<' in html
    assert rendered == ["used"]

    # Partial escape hatch inside layout()
    def with_partial(self, ctx):
        return c.Stack[self.used_box, c.Partial("snippet.html", note="hello")]

    rendered.clear()
    monkeypatch.setattr(Dashboard, "layout", with_partial)
    html = (await client.get("/checksheet/dashboard")).text
    assert "custom-snippet" in html
    assert "hello" in html
    assert "rendered-used" in html


async def test_inline_leaf_in_layout_rejected(client, monkeypatch):
    def bad_layout(self, ctx):
        return c.Stack[c.Button("Inline")]

    monkeypatch.setattr(Dashboard, "layout", bad_layout)
    with pytest.raises(ValueError, match="declared as class attributes"):
        await client.get("/checksheet/dashboard")


async def test_toolbar_layout_and_debounce_and_toast(make_client, monkeypatch):
    async def notify_action(ctx, queryset):
        ctx.toast("Updated!", color="success")

    class Toolbar(ViewNode):
        q = c.TextInput("Filter", icon="search", placeholder="Type...", debounce=250)
        go = c.Button("Notify", icon="bell", variant="subtle", onclick=notify_action)

        def layout(self, ctx):
            return c.Group(gap="xs")[self.q, self.go]

    monkeypatch.setattr(ExecutionGrid, "toolbar", Toolbar)
    async with make_client() as client:
        await login(client, "admin")
        html = (await client.get("/checksheet/execution")).text
        assert "obox-group" in html
        assert 'data-debounce="250"' in html
        assert "ti-search" in html
        assert "btn-ghost-primary" in html
        assert "ti-bell" in html
        response = await client.post("/checksheet/execution/_c/go")
        assert response.status_code == 204
        trigger = json.loads(response.headers["HX-Trigger"])
        assert trigger["obox:toast"] == {"message": "Updated!", "color": "success"}


async def test_table_sortable(make_client, monkeypatch):
    monkeypatch.setattr(
        QueryView,
        "items_table",
        c.Table(data=Item, fields=["code", "name"], sortable=["code", "name"]),
        raising=False,
    )
    QueryView.items_table.name = "items_table"
    async with make_client() as client:
        await login(client, "admin")
        async with client.reg.database.session() as db:
            db.add(Item(code="AA", name="Alpha", category="A"))
            await db.commit()
        asc = (await client.get("/checksheet/query/_c/items_table?items_table_sort=code")).text
        assert asc.index("Alpha") < asc.index("Motor")
        assert "items_table_sort=-code" in asc
        desc = (await client.get("/checksheet/query/_c/items_table?items_table_sort=-code")).text
        assert desc.index("Motor") < desc.index("Alpha")
        bad = await client.get("/checksheet/query/_c/items_table?items_table_sort=invalid")
        assert bad.status_code == 400


async def test_bulk_modal_with_layout_and_validation(client, monkeypatch):
    from checksheet.views import ScheduleForm

    def modal_layout(self, ctx):
        return c.Stack(gap="sm")[
            self.items,
            c.Grid(cols=2, gap="sm")[self.template_id, self.interval_pattern],
        ]

    monkeypatch.setattr(ScheduleForm, "layout", modal_layout)
    url = "/checksheet/item/_a/add_schedules"
    preview = await client.post(url, data={"_ids": "[1]"})
    assert preview.status_code == 200
    assert "obox-grid" in preview.text
    assert "row-cols-md-2" in preview.text
    assert 'name="items"' in preview.text
    assert 'name="template_id"' in preview.text
    assert "<textarea" in preview.text
    assert 'maxlength="512"' in preview.text

    # Over maxlength rejected
    too_long = await client.post(
        url,
        data={"_apply": "1", "items": [1], "template_id": 1, "interval_pattern": "x" * 600},
    )
    assert too_long.status_code == 422


def test_layout_syntax_and_validation():
    a = c.Component()
    b = c.Component()

    # Subscript syntax on instances and classes, flattening iterables and skipping None/False
    row = c.Grid(gap="md")
    first = row[a, [b, None, False]]
    second = row[(x for x in (b,))]
    assert first.children == (a, b)
    assert second.children == (b,)
    assert row.children == ()
    assert c.Stack[a, b].children == (a, b)
    assert c.Card[a].children == (a,)
    assert c.Tabs[c.TabPanel("One")[a], None, False].panels[0].children == (a,)

    # Old positional children API is removed
    with pytest.raises(TypeError):
        c.Stack(a)  # type: ignore[misc]
    with pytest.raises(TypeError):
        c.Group(a)  # type: ignore[misc]
    with pytest.raises(TypeError):
        c.Grid(a)  # type: ignore[misc]
    with pytest.raises(TypeError):
        c.Card(a)  # type: ignore[misc]
    with pytest.raises(TypeError):
        c.Tabs(c.TabPanel("One"))  # type: ignore[misc]
    with pytest.raises(TypeError):
        c.TabPanel("One", a)  # type: ignore[misc]

    # Validation errors
    with pytest.raises(TypeError, match="already has children"):
        _ = c.Stack[a][b]
    with pytest.raises(TypeError, match="TabPanel"):
        _ = c.Tabs[a]
    with pytest.raises(TypeError, match="Partial"):
        _ = c.Partial("snippet.html")[a]
    with pytest.raises(TypeError, match="Invalid layout child"):
        _ = c.Stack[123]  # type: ignore[index]
    with pytest.raises(ValueError, match="at least 1"):
        c.Grid(cols=0)


async def test_grid_auto_columns(client):
    html = (await client.get("/checksheet/dashboard")).text
    assert "obox-grid" in html
    assert "row-cols-md-" not in html
    assert 'class="col-md"' in html
