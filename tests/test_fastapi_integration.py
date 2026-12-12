import json
from contextlib import asynccontextmanager
from dataclasses import replace

import httpx
import pytest
from fastapi import Depends, FastAPI, Request
from obox import BaseView, IndexView, Obox, Schema
from obox.apps.registry import Registry, Route
from obox.conf import Settings
from obox.web import application

from tests.conftest import serve
from tests.fixture_app.apps import FixtureConfig
from tests.test_foundation import PASSWORD, login


class HelpView(BaseView):
    name = "help"
    template_name = "fixture_app/help.html"


async def test_template_views_under_root_path(framework, monkeypatch):
    class PublicHelp(HelpView):
        name = "public_help"
        public = True

    monkeypatch.setattr(FixtureConfig, "routes", [HelpView, *FixtureConfig.routes, PublicHelp])
    obox = Obox(framework.config)
    assert "fixture_app.help.view" in obox.registry.permissions
    assert "fixture_app.public_help.view" not in obox.registry.permissions

    app = FastAPI()
    app.include_router(obox.router, prefix="/backoffice")
    base = "/gateway/backoffice"
    home = "/obox/apps/fixture-app"
    public = "/fixture-app/public-help"
    restricted = "/fixture-app/help"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, root_path="/gateway"),
            base_url=f"http://test{base}",
        ) as client,
    ):
        assert (await client.get(restricted)).headers["Location"] == f"{base}/obox/auth/login"
        links = (await client.get(home)).text
        assert f'href="{base}{public}"' in links
        assert f'href="{base}{restricted}"' not in links
        page = await client.get(public)
        assert page.status_code == 200
        assert "<title>Public Help · Obox</title>" in page.text
        assert f'href="{base}{home}">Application home</a>' in page.text

        await login(client, "reader")
        assert (await client.get(restricted)).status_code == 403
        assert f'href="{base}{restricted}"' not in (await client.get(home)).text

        await login(client)
        page = await client.get(restricted)
        assert page.status_code == 200
        assert "<title>Help · Obox</title>" in page.text
        links = (await client.get(home)).text
        assert links.index(f'href="{base}{restricted}"') < links.index(f'href="{base}{public}"')


def test_template_view_startup_validation(monkeypatch):
    class MissingTemplate(BaseView):
        name = "help"

    settings = Settings(apps=["tests.fixture_app"], _env_file=None)
    monkeypatch.setattr(FixtureConfig, "routes", [BaseView])
    with pytest.raises(ValueError, match="requires a valid view name"):
        Registry(settings)
    monkeypatch.setattr(FixtureConfig, "routes", [MissingTemplate])
    with pytest.raises(ValueError, match="requires a template_name"):
        Registry(settings)
    monkeypatch.setattr(FixtureConfig, "routes", [HelpView, HelpView])
    with pytest.raises(ValueError, match="Duplicate route GET /fixture-app/help"):
        Registry(settings)


async def test_shell_reverses_static_route_under_root_path(tmp_path, monkeypatch):
    add_route = Registry.add_route

    def relocate_static(registry: Registry, route: Route) -> None:
        if route.action == "static" and route.app is None:
            route = replace(route, path="/assets/obox/{path:path}")
        add_route(registry, route)

    monkeypatch.setattr(Registry, "add_route", relocate_static)
    monkeypatch.setattr(application, "STATIC", tmp_path)
    (tmp_path / "obox.css").write_text("body {}")
    (tmp_path / "tệp #%.css").write_text("main {}")
    framework = Obox(Settings(apps=[], database_url="sqlite+aiosqlite:///:memory:", _env_file=None))
    app = FastAPI()
    app.include_router(framework.router, prefix="/backoffice")

    @app.get("/asset-links")
    async def asset_links(request: Request):
        return [
            request.url_for("obox:static", path="/tệp #%.css").path,
            request.url_for("obox:static", path="/vendor/a?b.css").path,
        ]

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, root_path="/gateway"), base_url="http://test"
        ) as client,
    ):
        base = "/gateway/backoffice"
        home = await client.get(f"{base}/obox")
        assert home.is_success
        assert f'href="{base}/assets/obox/obox.css"' in home.text
        assert f'href="{base}/assets/obox/vendor/tabler/tabler.min.css"' in home.text
        assert f'href="{base}/obox"' in home.text
        assert (await client.get(f"{base}/assets/obox/obox.css")).text == "body {}"
        links = (await client.get("/gateway/asset-links")).json()
        assert links == [
            f"{base}/assets/obox/t%E1%BB%87p%20%23%25.css",
            f"{base}/assets/obox/vendor/a%3Fb.css",
        ]
        assert (await client.get(links[0])).text == "main {}"


async def test_form_and_grid_urls_under_root_path(framework):
    app = FastAPI()
    app.include_router(framework.router, prefix="/backoffice")
    base = "/gateway/backoffice"
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, root_path="/gateway"), base_url="http://test"
        ) as client,
    ):
        article = f"{base}/fixture-app/article"
        login = (await client.get(article)).headers["Location"]
        assert login == f"{base}/obox/auth/login"
        assert f'action="{login}"' in (await client.get(login)).text
        csrf = (await client.get(f"{base}/v0/auth/csrf")).json()["csrfToken"]
        signed_in = await client.post(
            login,
            headers={"HX-Request": "true"},
            data={"_csrf": csrf, "username": "admin", "password": PASSWORD},
        )
        assert json.loads(signed_in.headers["HX-Location"])["path"] == f"{base}/obox"
        assert f"Path={base}" in signed_in.headers["Set-Cookie"]

        assert f'action="{article}/new"' in (await client.get(f"{article}/new")).text
        query = f"{article}:query"
        grid = await client.get(article)
        assert f'data-path="{query}"' in grid.text
        result = await client.post(query, headers={"HX-Request": "true"}, data={"q": "{}"})
        assert result.is_success
        assert 'id="grid-scroll"' in result.text


async def test_obox_serves_asgi_directly(framework, monkeypatch):
    events: list[str] = []

    async def startup():
        events.append("startup")

    async def shutdown():
        events.append("shutdown")

    config = next(app.config for app in framework.registry.apps if app.name == "fixture_app")
    monkeypatch.setattr(config, "startup", startup)
    monkeypatch.setattr(config, "shutdown", shutdown)

    async with serve(framework) as url, httpx.AsyncClient(base_url=url) as client:
        assert events == ["startup"]
        for path in ("/", "/obox"):
            response = await client.get(path)
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/html")
        assert (await client.get("/docs")).status_code == 200
        paths = (await client.get("/openapi.json")).json()["paths"]
        assert "get" in paths["/v0/fixture-app/notice"]
        assert "/" not in paths
        assert "/obox" not in paths
    assert events == ["startup", "shutdown"]


async def test_include_router_preserves_host_configuration(framework, monkeypatch):
    events: list[str] = []

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        events.append("host startup")
        yield {"host_ready": True}
        events.append("host shutdown")

    async def startup():
        events.append("obox startup")

    async def shutdown():
        events.append("obox shutdown")

    async def dependency():
        events.append("dependency")

    config = next(app.config for app in framework.registry.apps if app.name == "fixture_app")
    monkeypatch.setattr(config, "startup", startup)
    monkeypatch.setattr(config, "shutdown", shutdown)
    app = FastAPI(
        title="Existing service",
        version="2.3",
        openapi_url="/schema.json",
        docs_url="/reference",
        redoc_url="/help",
        lifespan=lifespan,
        redirect_slashes=False,
    )
    app.include_router(framework.router, prefix="/backoffice", dependencies=[Depends(dependency)])

    class HostStatus(Schema):
        ready: bool

    @app.get("/", response_model=HostStatus)
    async def home(request: Request):
        return {"ready": request.state.host_ready}

    async with serve(app) as url, httpx.AsyncClient(base_url=url) as client:
        assert events == ["host startup", "obox startup"]
        root = await client.get("/")
        assert root.json() == {"ready": True}
        assert "X-Request-ID" not in root.headers
        assert events == ["host startup", "obox startup"]
        docs = await client.get("/reference")
        assert docs.status_code == 200
        assert "/schema.json" in docs.text
        assert "Content-Security-Policy" not in docs.headers
        assert (await client.get("/help")).status_code == 200
        assert (await client.get("/docs")).status_code == 404
        assert (await client.get("/backoffice/v0/openapi.json")).status_code == 404

        schema = (await client.get("/schema.json")).json()
        assert schema["info"] == {"title": "Existing service", "version": "2.3"}
        assert "/" in schema["paths"]
        api = "/backoffice/v0/fixture-app"
        assert "get" in schema["paths"][f"{api}/notice"]
        assert schema["paths"][f"{api}/notice/{{item_id}}"]["get"]["parameters"][0]["in"] == "path"
        assert "/backoffice/obox" not in schema["paths"]
        request = schema["paths"][f"{api}/article/preview-sync"]["post"]["requestBody"]
        payload_schema = request["content"]["application/json"]["schema"]
        assert payload_schema["$id"].startswith("https://obox.invalid/schemas/")
        ref = payload_schema["properties"]["options"]["$ref"].rsplit("/", 1)[-1]
        assert "daysBack" in payload_schema["$defs"][ref]["properties"]
        assert events == ["host startup", "obox startup"]

        home_page = await client.get("/backoffice/obox")
        assert home_page.status_code == 200
        assert "/backoffice/static/obox/obox.css" in home_page.text
        assert "X-Request-ID" in home_page.headers
        assert events[-1] == "dependency"
        app_home_path = "/backoffice/obox/apps/fixture-app"
        assert f'href="{app_home_path}"' in home_page.text
        assert 'href="/backoffice/user"' not in home_page.text
        assert 'href="/backoffice/role"' not in home_page.text
        app_home = await client.get(app_home_path)
        assert app_home.status_code == 200
        assert 'href="/backoffice/fixture-app/article"' not in app_home.text
        assert (await client.get("/backoffice/static/obox/obox.css")).status_code == 200
        anon = await client.get("/backoffice/fixture-app/article")
        assert anon.headers["Location"] == "/backoffice/obox/auth/login"

        auth = "/backoffice/v0/auth"
        csrf = (await client.get(f"{auth}/csrf")).json()["csrfToken"]
        signed_in = await client.post(
            f"{auth}/login",
            headers={"X-CSRF-Token": csrf},
            json={"username": "admin", "password": PASSWORD},
        )
        assert signed_in.status_code == 204
        assert "Path=/backoffice" in signed_in.headers["Set-Cookie"]
        index = await client.get("/backoffice/obox")
        assert 'href="/backoffice/user"' in index.text
        assert 'href="/backoffice/role"' in index.text
        app_home = await client.get(app_home_path, headers={"HX-Request": "true"})
        assert 'href="/backoffice/fixture-app/article"' in app_home.text
        assert 'href="/backoffice/v0/fixture-app/author" hx-boost="false"' in app_home.text
        assert "<!doctype html>" not in app_home.text
        csrf = (await client.get(f"{auth}/csrf")).json()["csrfToken"]
        preview = await client.post(
            f"{api}/article/preview-sync",
            headers={"X-CSRF-Token": csrf},
            json={"options": {"daysBack": 2}},
        )
        assert preview.json() == {"daysBack": 2}
        grid = await client.get("/backoffice/fixture-app/article")
        assert grid.status_code == 200
        assert 'data-path="/backoffice/fixture-app/article:query"' in grid.text
        assert "Cache-Control" not in (await client.get("/")).headers
        signed_out = await client.post(f"{auth}/logout", headers={"X-CSRF-Token": csrf})
        assert "Path=/backoffice" in signed_out.headers["Set-Cookie"]
        assert (await client.get(f"{api}/article")).status_code == 401
    assert events[-2:] == ["obox shutdown", "host shutdown"]


async def test_include_router_respects_disabled_host_docs(tmp_path):
    obox = Obox(
        Settings(
            apps=[], database_url=f"sqlite+aiosqlite:///{tmp_path / 'docs.sqlite3'}", _env_file=None
        )
    )
    app = FastAPI(openapi_url=None)
    app.include_router(obox.router)

    class ProjectIndex(IndexView):
        title = "Project"

    app.add_api_route("/", obox.index_view(ProjectIndex), methods=["GET"], include_in_schema=False)
    async with serve(app) as url, httpx.AsyncClient(base_url=url) as client:
        assert (await client.get("/docs")).status_code == 404
        assert (await client.get("/openapi.json")).status_code == 404
        assert (await client.get("/obox")).status_code == 200
        assert (await client.get("/user")).status_code == 404
        assert (await client.get("/role")).status_code == 404
        index = await client.get("/")
        assert index.status_code == 200
        assert "<title>Project · Obox</title>" in index.text
        assert "No applications installed." in index.text
        assert "Sign in" not in index.text
        assert "record-history.js" not in index.text
        assert (await client.get("/obox/auth/login")).status_code == 404
        assert (await client.get("/v0/auth/csrf")).status_code == 404
        assert (await client.get("/obox", headers={"Cookie": "obox_session=stale"})).is_success
        assert "Content-Security-Policy" in index.headers
