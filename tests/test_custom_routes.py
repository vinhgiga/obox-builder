import json
from types import SimpleNamespace

import obox
import pytest
from checksheet import apps, views
from checksheet.models import Item
from fastapi import HTTPException
from fastapi.responses import Response
from obox.cli import cli
from obox.core import Registry, ValidationError
from sqlalchemy import select
from test_app import login
from typer.testing import CliRunner

import settings


def _attach(monkeypatch, fn, attr=None):
    fn.__module__ = views.__name__
    monkeypatch.setattr(views, attr or fn.__name__, fn, raising=False)
    return fn


async def test_custom_routes_auth_coercion_and_errors(make_client, monkeypatch):
    @obox.route(path="/checksheet/custom/protected")
    async def protected_json(ctx):
        return {"user": ctx.user.username}

    @obox.route(path="/checksheet/custom/perm", perm="checksheet.report.export")
    async def perm_route(ctx):
        return ["ok"]

    @obox.route(path="/checksheet/custom/empty")
    def sync_empty(ctx):
        return None

    @obox.route(path="/checksheet/custom/html")
    async def raw_html(ctx):
        return "<p>hello</p>"

    @obox.route(path="/checksheet/custom/csv", perm="checksheet.item.read")
    async def export_csv(ctx):
        items = list(await ctx.db.scalars(ctx.q(Item).order_by(Item.code)))
        body = "\n".join(f"{item.code},{item.name}" for item in items)
        return Response(
            body,
            media_type="text/csv",
            headers={
                "Content-Disposition": 'attachment; filename="items.csv"',
                "Cache-Control": "private, max-age=60",
            },
        )

    @obox.route(path="/checksheet/custom/fail")
    async def fail_validation(ctx):
        raise ValidationError("Invalid payload")

    for fn in (protected_json, perm_route, sync_empty, raw_html, export_csv, fail_validation):
        _attach(monkeypatch, fn)

    async with make_client() as c:
        assert "checksheet.report.export" in c.reg.permissions

        # Anonymous browser request redirects to login; JSON request gets 401 JSON
        anon_html = await c.get("/checksheet/custom/protected")
        assert anon_html.status_code == 303
        assert (
            "/auth/login?next=%2Fchecksheet%2Fcustom%2Fprotected" in anon_html.headers["location"]
        )

        anon_json = await c.get(
            "/checksheet/custom/protected", headers={"Accept": "application/json"}
        )
        assert anon_json.status_code == 401
        assert "detail" in anon_json.json()

        # Authenticated user without specific permission gets 403 (HTML & JSON)
        await login(c, "nobody")
        assert (await c.get("/checksheet/custom/protected")).json() == {"user": "nobody"}
        denied_html = await c.get("/checksheet/custom/perm")
        assert denied_html.status_code == 403
        denied_json = await c.get("/checksheet/custom/perm", headers={"Accept": "application/json"})
        assert denied_json.status_code == 403
        assert "detail" in denied_json.json()

        # Superuser accesses RBAC route & return coercions
        await login(c, "admin")
        res_perm = await c.get("/checksheet/custom/perm")
        assert res_perm.status_code == 200
        assert res_perm.json() == ["ok"]
        assert res_perm.headers["cache-control"] == "no-store"

        res_empty = await c.get("/checksheet/custom/empty")
        assert res_empty.status_code == 204

        res_html = await c.get("/checksheet/custom/html")
        assert res_html.status_code == 200
        assert res_html.text == "<p>hello</p>"

        res_csv = await c.get("/checksheet/custom/csv")
        assert res_csv.status_code == 200
        assert res_csv.headers["content-type"].startswith("text/csv")
        assert res_csv.headers["cache-control"] == "private, max-age=60"
        assert "AX,Motor" in res_csv.text

        # ValidationError -> 422 HTML or JSON
        err_html = await c.get("/checksheet/custom/fail")
        assert err_html.status_code == 422
        assert "Invalid payload" in err_html.text

        err_json = await c.get("/checksheet/custom/fail", headers={"Accept": "application/json"})
        assert err_json.status_code == 422
        assert err_json.json() == {"detail": "Invalid payload"}


async def test_custom_routes_csrf_json_webhook_and_transactions(make_client, monkeypatch):
    @obox.route(
        path="/checksheet/custom/items",
        methods=["POST", "PUT", "DELETE"],
        perm="checksheet.item.create",
    )
    async def manage_item(ctx):
        assert ctx.db.info.get("written") is True
        if ctx.request.method == "POST":
            if ctx.request.headers.get("content-type", "").startswith("application/json"):
                payload = await ctx.request.json()
                code = payload["code"]
                fail = payload.get("fail", False)
            else:
                code = ctx.text("code")
                fail = False
            ctx.add(Item(code=code, category="C", name="Created"))
            await ctx.db.flush()
            if fail:
                raise HTTPException(400, "abort")
            ctx.toast("Created item")
            return {"code": code}
        if ctx.request.method == "PUT":
            payload = await ctx.request.json()
            return {"updated": payload["code"]}
        return None

    @obox.route(
        path="/checksheet/custom/webhook",
        methods=["POST"],
        perm=None,
        csrf=False,
    )
    async def webhook(ctx):
        raw = await ctx.request.body()
        data = await ctx.request.json()
        return {"bytes": len(raw), "event": data["event"]}

    _attach(monkeypatch, manage_item)
    _attach(monkeypatch, webhook)

    async with make_client() as c:
        # Public webhook with csrf=False works anonymously without token
        hook = await c.post("/checksheet/custom/webhook", json={"event": "ping"})
        assert hook.status_code == 200
        assert hook.json()["event"] == "ping"
        assert hook.json()["bytes"] > 0

        await login(c, "admin")
        csrf = c.headers["X-CSRF-Token"]

        # Missing CSRF token fails on POST/PUT/DELETE
        c.headers.pop("X-CSRF-Token")
        assert (await c.post("/checksheet/custom/items", json={"code": "NO"})).status_code == 403
        assert (await c.put("/checksheet/custom/items", json={"code": "NO"})).status_code == 403
        assert (await c.delete("/checksheet/custom/items")).status_code == 403

        # Form POST with csrf field populates ctx.form and commits
        form_res = await c.post("/checksheet/custom/items", data={"code": "FM1", "csrf": csrf})
        assert form_res.status_code == 200
        assert form_res.json() == {"code": "FM1"}
        triggers = json.loads(form_res.headers["hx-trigger"])
        assert "obox:toast" in triggers

        # JSON POST/PUT/DELETE with X-CSRF-Token header reads body cleanly
        c.headers["X-CSRF-Token"] = csrf
        json_res = await c.post("/checksheet/custom/items", json={"code": "JS1"})
        assert json_res.status_code == 200
        assert json_res.json() == {"code": "JS1"}

        put_res = await c.put("/checksheet/custom/items", json={"code": "JS1"})
        assert put_res.status_code == 200
        assert put_res.json() == {"updated": "JS1"}

        del_res = await c.delete("/checksheet/custom/items")
        assert del_res.status_code == 204

        # Exception rolls back DB writes
        fail_res = await c.post(
            "/checksheet/custom/items",
            json={"code": "ROLLBACK", "fail": True},
            headers={"Accept": "application/json"},
        )
        assert fail_res.status_code == 400
        assert fail_res.json() == {"detail": "abort"}

        async with c.reg.database.session() as db:
            codes = set(await db.scalars(select(Item.code)))
            assert {"FM1", "JS1"} <= codes
            assert "ROLLBACK" not in codes


async def test_custom_routes_path_params_url_order_tabs_and_render_page(make_client, monkeypatch):
    @obox.route(path="/checksheet/execution/export")
    async def export_static(ctx):
        return {
            "report_url": ctx.url("checksheet.report_by_code", year=2026, code="Q1", fmt="csv"),
        }

    @obox.route(path="/checksheet/reports/{year:int}/{code}", name="checksheet.report_by_code")
    async def report_by_code(ctx):
        return {
            "year": ctx.request.path_params["year"],
            "code": ctx.request.path_params["code"],
            "fmt": ctx.params.get("fmt"),
        }

    @obox.route(
        path="/checksheet/custom-tool",
        name="checksheet.custom_tool",
        label="Công cụ tùy biến",
    )
    async def custom_tool(ctx):
        if ctx.params.get("go"):
            return ctx.redirect(ctx.url("checksheet.item.grid"))
        return ctx.render_page("page.html")

    _attach(monkeypatch, export_static)
    _attach(monkeypatch, report_by_code)
    _attach(monkeypatch, custom_tool)
    monkeypatch.setattr(
        apps.ChecksheetConfig,
        "menu",
        [*apps.ChecksheetConfig.menu, obox.Menu("Công cụ")["checksheet.custom_tool"]],
    )

    async with make_client() as c:
        await login(c, "admin")

        # Static path /checksheet/execution/export matches before /checksheet/execution/{id:int}
        res = await c.get("/checksheet/execution/export")
        assert res.status_code == 200
        assert res.json() == {"report_url": "/checksheet/reports/2026/Q1?fmt=csv"}

        rep = await c.get(res.json()["report_url"])
        assert rep.status_code == 200
        assert rep.json() == {"year": 2026, "code": "Q1", "fmt": "csv"}

        # Custom page renders with layout chrome, tab, and sidebar label
        page = await c.get("/checksheet/custom-tool")
        assert page.status_code == 200
        assert "Công cụ tùy biến" in page.text
        assert 'href="/checksheet/custom-tool"' in page.text

        # ctx.redirect supports both standard 303 and HTMX HX-Redirect
        redir = await c.get("/checksheet/custom-tool?go=1")
        assert redir.status_code == 303
        assert redir.headers["location"] == "/checksheet/item"

        hx_redir = await c.get("/checksheet/custom-tool?go=1", headers={"HX-Request": "true"})
        assert hx_redir.status_code == 200
        assert hx_redir.headers["hx-redirect"] == "/checksheet/item"


def test_custom_route_collisions_and_cli(monkeypatch):
    @obox.route(path="/checksheet/_reserved")
    def reserved_route(ctx):
        return None

    _attach(monkeypatch, reserved_route)
    with pytest.raises(ValueError, match="Route collision"):
        obox.create_app(obox.Settings(SECRET_KEY="test", INSTALLED_APPS=settings.INSTALLED_APPS))

    monkeypatch.delattr(views, "reserved_route")

    @obox.route(path="/checksheet/hook", methods=["POST"], perm=None, csrf=False)
    def hook_route(ctx):
        return None

    _attach(monkeypatch, hook_route)
    cfg = obox.Settings(DEBUG=True, SECRET_KEY="test", INSTALLED_APPS=settings.INSTALLED_APPS)
    monkeypatch.setattr("obox.cli.registry", lambda: Registry(cfg))

    runner = CliRunner()
    routes_out = runner.invoke(cli, ["routes"])
    assert routes_out.exit_code == 0, routes_out.output
    assert "/checksheet/hook" in routes_out.output
    assert "checksheet.hook_route" in routes_out.output
    assert "POST" in routes_out.output
    assert "hook_route" in routes_out.output

    check_out = runner.invoke(cli, ["check"])
    assert check_out.exit_code == 0, check_out.output
    assert "Public route /checksheet/hook" in check_out.output
    assert "CSRF disabled on /checksheet/hook" in check_out.output


def test_custom_route_invalid_return_type(make_client, monkeypatch):
    from obox.web import _coerce_response

    with pytest.raises(TypeError, match="Unsupported route return value"):
        _coerce_response(SimpleNamespace(x=1))
