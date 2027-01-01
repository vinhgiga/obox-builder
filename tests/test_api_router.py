import asyncio
import json
from pathlib import Path
from typing import Annotated

import obox
import pytest
from checksheet import views
from checksheet.models import Item
from fastapi import Depends, Form, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from obox import APIRouter, ConflictError, CurrentContext, OboxRoute, ValidationError, require
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm.exc import StaleDataError
from starlette.exceptions import HTTPException as RequestError
from test_app import login


class ItemPayload(BaseModel):
    code: str
    name: str
    fail_with: str | None = None


async def test_api_router_auth_csrf_pydantic_transactions_and_files(make_client):
    router = APIRouter(prefix="/api/items", perm="checksheet.item.create")

    @router.get("")
    async def list_items(ctx: CurrentContext, response: Response):
        rows = list(await ctx.db.scalars(ctx.q(Item).order_by(Item.code)))
        response.set_cookie("api_user", str(ctx.user.id), samesite="strict")
        return {"user": ctx.user.username, "codes": [row.code for row in rows]}

    @router.post("")
    async def create_item(ctx: CurrentContext, payload: ItemPayload):
        assert ctx.db.info.get("written") is True
        ctx.add(Item(code=payload.code, category="API", name=payload.name))
        await ctx.db.flush()
        created_file: Path = ctx.settings.MEDIA_ROOT / f"{payload.code}.txt"
        created_file.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(created_file.write_text, "temp")
        ctx.created.append(created_file)
        if payload.fail_with == "409-response":
            return JSONResponse({"error": "conflict response"}, 409)
        if payload.fail_with == "validation":
            raise ValidationError("Bad item", field="code")
        if payload.fail_with == "conflict":
            raise ConflictError("Already locked")
        if payload.fail_with == "stale":
            raise StaleDataError("stale")
        ctx.toast("Saved via API")
        return {"code": payload.code}

    @router.post("/form")
    async def form_upload(ctx: CurrentContext, note: Annotated[str, Form()]):
        return {"note": note, "has_ctx_form": ctx.form.get("note") == note}

    @router.post("/approve", dependencies=[Depends(require("checksheet.execution.approve"))])
    async def approve_item(ctx: CurrentContext):
        return {"approved_by": ctx.user.username}

    async with make_client() as c:
        c.app.include_router(router)

        # Anonymous without Accept header gets 401 JSON (never 303 redirect or 422 schema leak)
        anon_get = await c.get("/api/items")
        assert anon_get.status_code == 401
        assert "detail" in anon_get.json()
        assert anon_get.headers["cache-control"] == "no-store"

        anon_post = await c.post("/api/items", json={})
        assert anon_post.status_code == 401
        assert "detail" in anon_post.json()

        # Authenticated user without permission gets 403 JSON (even with invalid payload)
        await login(c, "nobody")
        denied = await c.post("/api/items", json={})
        assert denied.status_code == 403
        assert "detail" in denied.json()

        # Authenticated user with permission
        await login(c, "admin")
        csrf = c.headers["X-CSRF-Token"]

        listed = await c.get("/api/items")
        assert listed.status_code == 200
        assert listed.json() == {"user": "admin", "codes": ["AX"]}
        assert listed.headers["cache-control"] == "no-store"
        assert c.cookies.get("api_user") == "1"

        # Missing CSRF fails with 403 BEFORE Pydantic validation
        c.headers.pop("X-CSRF-Token")
        bad_csrf = await c.post("/api/items", json={})
        assert bad_csrf.status_code == 403

        # Valid CSRF + invalid Pydantic body -> 422 JSON
        c.headers["X-CSRF-Token"] = csrf
        bad_body = await c.post("/api/items", json={})
        assert bad_body.status_code == 422

        # Valid JSON POST commits, triggers notifications, keeps file
        ok = await c.post("/api/items", json={"code": "API1", "name": "Pump"})
        assert ok.status_code == 200
        assert ok.json() == {"code": "API1"}
        assert ok.headers["cache-control"] == "no-store"
        assert "obox:toast" in json.loads(ok.headers["hx-trigger"])
        assert (c.reg.settings.MEDIA_ROOT / "API1.txt").exists()

        # Multipart/urlencoded Form works alongside Obox CSRF check (cached Request.form)
        form_res = await c.post("/api/items/form", data={"note": "hello"})
        assert form_res.status_code == 200
        assert form_res.json() == {"note": "hello", "has_ctx_form": True}

        # Returning >= 400 Response directly rolls back DB and unlinks ctx.created
        res_409 = await c.post(
            "/api/items",
            json={"code": "RB409", "name": "Nope", "fail_with": "409-response"},
        )
        assert res_409.status_code == 409
        assert res_409.json() == {"error": "conflict response"}
        assert res_409.headers["cache-control"] == "no-store"
        assert not (c.reg.settings.MEDIA_ROOT / "RB409.txt").exists()

        # ValidationError, ConflictError, and StaleDataError roll back, unlink, and return JSON
        res_val = await c.post(
            "/api/items",
            json={"code": "RBVAL", "name": "Nope", "fail_with": "validation"},
        )
        assert res_val.status_code == 422
        assert res_val.json() == {"detail": "Bad item", "field": "code"}
        assert not (c.reg.settings.MEDIA_ROOT / "RBVAL.txt").exists()

        res_conf = await c.post(
            "/api/items",
            json={"code": "RBCONF", "name": "Nope", "fail_with": "conflict"},
        )
        assert res_conf.status_code == 409
        assert res_conf.json() == {"detail": "Already locked"}
        assert not (c.reg.settings.MEDIA_ROOT / "RBCONF.txt").exists()

        res_stale = await c.post(
            "/api/items",
            json={"code": "RBSTALE", "name": "Nope", "fail_with": "stale"},
        )
        assert res_stale.status_code == 409
        assert "detail" in res_stale.json()
        assert not (c.reg.settings.MEDIA_ROOT / "RBSTALE.txt").exists()

        # Per-route require() dependency works on top of router perm
        approved = await c.post("/api/items/approve")
        assert approved.status_code == 200
        assert approved.json() == {"approved_by": "admin"}

        async with c.reg.database.session() as db:
            codes = set(await db.scalars(select(Item.code)))
            assert "API1" in codes
            assert not ({"RB409", "RBVAL", "RBCONF", "RBSTALE"} & codes)


async def test_api_router_webhooks_nested_custom_route_and_plain_fallback(make_client):
    webhooks = APIRouter(prefix="/hooks", perm=None, csrf=False)

    @webhooks.post("/ping")
    async def ping(ctx: CurrentContext):
        return {"ok": True, "anon": ctx.user.id is None}

    class CustomApiRoute(OboxRoute):
        perm = None
        csrf = False

        def get_route_handler(self):
            parent = super().get_route_handler()

            async def handler(request: Request) -> Response:
                try:
                    return await parent(request)
                except RequestError as exc:
                    return JSONResponse({"error": exc.detail}, exc.status_code)
                except StaleDataError:
                    return JSONResponse({"error": "retry"}, 503)

            return handler

    parent = APIRouter(prefix="/v1", perm=obox.LOGIN)
    custom = APIRouter(prefix="/custom", route_class=CustomApiRoute)

    @custom.post("/boom")
    async def boom(ctx: CurrentContext, kind: str = "http"):
        if kind == "stale":
            raise StaleDataError("concurrent")
        raise HTTPException(418, "teapot")

    parent.include_router(custom)

    async with make_client() as c:
        c.app.include_router(webhooks)
        c.app.include_router(parent)

        # Plain FastAPI sub-app fallback using CurrentContext + require() directly (§29)
        from fastapi import FastAPI

        plain_api = FastAPI(openapi_url=None)

        @plain_api.post("/items", dependencies=[Depends(require("checksheet.item.create"))])
        async def plain_create(ctx: CurrentContext):
            ctx.add(Item(code="PLN1", category="P", name="Plain"))
            return {"created": "PLN1"}

        c.app.mount_fastapi("/plain", plain_api)

        # Public webhook works anonymously without CSRF
        hook = await c.post("/hooks/ping")
        assert hook.status_code == 200
        assert hook.json() == {"ok": True, "anon": True}

        # Custom OboxRoute preserves subclass perm=None, csrf=False through nested include_router
        teapot = await c.post("/v1/custom/boom")
        assert teapot.status_code == 418
        assert teapot.json() == {"error": "teapot"}

        stale = await c.post("/v1/custom/boom?kind=stale")
        assert stale.status_code == 503
        assert stale.json() == {"error": "retry"}

        # Plain FastAPI fallback enforces require() and commits DB via get_context
        assert (await c.post("/plain/items")).status_code == 401
        await login(c, "nobody")
        assert (await c.post("/plain/items")).status_code == 403
        await login(c, "admin")
        plain = await c.post("/plain/items")
        assert plain.status_code == 200
        assert plain.json() == {"created": "PLN1"}

        async with c.reg.database.session() as db:
            assert "PLN1" in set(await db.scalars(select(Item.code)))


async def test_route_api_flag_and_stale_html(make_client, monkeypatch):
    @obox.route(path="/checksheet/api/ping", api=True)
    async def api_ping(ctx):
        if ctx.params.get("fail"):
            raise ValidationError("bad")
        return {"user": ctx.user.username}

    @obox.route(path="/checksheet/stale-page", perm=None)
    async def stale_page(ctx):
        raise StaleDataError("stale")

    for fn in (api_ping, stale_page):
        fn.__module__ = views.__name__
        monkeypatch.setattr(views, fn.__name__, fn, raising=False)

    async with make_client() as c:
        # @route(api=True) returns JSON 401 & 422 even without Accept: application/json
        anon = await c.get("/checksheet/api/ping")
        assert anon.status_code == 401
        assert "detail" in anon.json()

        await login(c, "admin")
        ok = await c.get("/checksheet/api/ping")
        assert ok.status_code == 200
        assert ok.json() == {"user": "admin"}

        err = await c.get("/checksheet/api/ping?fail=1")
        assert err.status_code == 422
        assert err.json() == {"detail": "bad"}

        # Global StaleDataError handler renders 409 HTML for browser requests
        html = await c.get("/checksheet/stale-page")
        assert html.status_code == 409
        assert "text/html" in html.headers["content-type"]


def test_api_router_validation_errors():
    with pytest.raises(ValueError, match="Invalid permission"):
        APIRouter(perm="not-a-perm")
    with pytest.raises(TypeError, match="csrf must be a bool"):
        APIRouter(csrf="yes")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="api must be a bool"):
        APIRouter(api="yes")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="OboxRoute subclass"):
        APIRouter(route_class=APIRoute)
    with pytest.raises(TypeError, match="api must be a bool"):

        @obox.route(path="/bad", api="yes")
        def _bad(ctx):
            return None
