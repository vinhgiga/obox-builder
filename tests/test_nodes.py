from checksheet.models import Item
from checksheet.views import ExecutionGrid
from obox import Page, ViewNode
from obox import ui as c
from test_app import login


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
        path = "/app/execution"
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

    async def apply(ctx, values):
        calls.append((ctx.user.username, values.qty))

    class Controls(ViewNode):
        qty = c.NumberInput(required=True)
        submit = c.Button("Apply", keys=[qty], onclick=apply, perm="checksheet.execution.approve")

    monkeypatch.setattr(ExecutionGrid, "toolbar", Controls)
    async with make_client() as client:
        await login(client, "admin")
        url = "/app/execution/_c/submit"
        assert f'hx-post="{url}"' in (await client.get("/app/execution")).text
        assert (await client.get(url)).status_code == 200
        assert (await client.post(url)).status_code == 422
        assert (await client.post(url, headers={"X-CSRF-Token": "wrong"})).status_code == 403
        assert (await client.post("/app/execution/_c/qty")).status_code == 405
        assert calls == []
        assert (await client.post(url, data={"qty": "4"})).status_code == 204
        assert (await client.post(url, data={"qty": "0"})).status_code == 204
        await login(client, "inspector")
        assert (await client.post(url, data={"qty": "1"})).status_code == 403
        assert calls == [("admin", 4.0), ("admin", 0.0)]
