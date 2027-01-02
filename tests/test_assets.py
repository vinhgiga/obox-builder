import os
import re

import httpx
import obox
import pytest
from obox.infra.assets import collectstatic


@pytest.fixture
def logo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "static" / "logo.svg"
    path.parent.mkdir()
    path.write_bytes(b"one")
    return path


def client(root="", **settings):
    app = obox.create_app(obox.Settings(SECRET_KEY="test", **settings))
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, root_path=root),
        base_url="https://test" + root,
    )


async def test_static_deploy(logo):
    async with client(LOGO="/static/logo.svg?theme=dark#mark") as c:
        page = await c.get("/auth/login")
        logo_match = re.search(r"/static/logo\.[a-f0-9]{12}\.svg", page.text)
        assert logo_match is not None
        logo_url = logo_match[0]
        js_match = re.search(r"/static/obox\.[a-f0-9]{12}\.js", page.text)
        assert js_match is not None
        js_url = js_match[0]
        assert f"{logo_url}?theme=dark#mark" in page.text
        for url in [logo_url, js_url]:
            asset = await c.get(url)
            assert asset.status_code == 200
            assert asset.headers["cache-control"] == "public, max-age=31536000, immutable"
            assert "set-cookie" not in asset.headers
            assert "accept-language" not in asset.headers.get("vary", "").lower()
            assert (await c.head(url)).headers["etag"] == asset.headers["etag"]
        old = await c.get("/static/logo.svg")
        assert old.headers["cache-control"] == "no-cache"
        validators = {"If-None-Match": old.headers["etag"]}
        assert (await c.get("/static/logo.svg", headers=validators)).status_code == 304
    async with client() as c:
        assert js_url in (await c.get("/auth/login")).text
    mtime = logo.stat().st_mtime
    logo.write_bytes(b"two")
    os.utime(logo, (mtime, mtime))
    async with client(LOGO="/static/logo.svg") as c:
        assert logo_url not in (await c.get("/auth/login")).text
        stale = await c.get(logo_url, headers=validators)
        assert stale.status_code == 404
        assert stale.headers["cache-control"] == "no-store"
        assert (await c.get("/static/logo.svg", headers=validators)).content == b"two"


async def test_debug_assets(logo):
    async with client(DEBUG=True, STATIC_BASE_URL="https://cdn.test/assets") as c:
        assert "/static/obox.js" in (await c.get("/auth/login")).text
        asset = await c.get("/static/logo.svg")
        assert asset.headers["cache-control"] == "no-store"
        logo.write_bytes(b"two")
        assert (await c.get("/static/logo.svg")).content == b"two"


@pytest.mark.parametrize("cdn", [None, "https://cdn.test/assets/"])
async def test_static_urls(logo, cdn):
    icon = "/static/logo.svg"
    async with client("/app", STATIC_BASE_URL=cdn, FAVICON=icon, LOGO="https://img.test/a") as c:
        page = await c.get("/auth/login")
        error = await c.get("/missing")
        base = (cdn.rstrip("/") if cdn else "/app/static") + "/"
        logo_match = re.search(r"logo\.[a-f0-9]{12}\.svg", page.text)
        css_match = re.search(r"obox\.[a-f0-9]{12}\.css", page.text)
        assert logo_match
        assert css_match
        assert "https://img.test/a" in page.text
        assert 'href="/app/"' in error.text
        for response in [page, error]:
            assert base + logo_match[0] in response.text
            assert base + css_match[0] in response.text
        if not cdn:
            assert (await c.get("https://test" + base + logo_match[0])).content == b"one"


async def test_project_url_for(logo):
    templates = logo.parent.parent / "templates"
    templates.mkdir()
    (templates / "base.html").write_text(
        """{{ url_for('project_static', path='logo.svg', size=32) }}"""
    )
    async with client() as c:
        page = await c.get("/auth/login")
        assert re.fullmatch(r"/static/logo\.[0-9a-f]{12}\.svg\?size=32", page.text.strip())
        assert (await c.get(page.text.strip())).content == b"one"


async def test_framework_only(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    async with client(FAVICON="data:image/svg+xml,icon") as c:
        page = await c.get("/auth/login")
        assert "data:image/svg+xml,icon" in page.text
        assert page.headers["cache-control"] == "no-store"
        stale = await c.get("/static/v/" + "0" * 64 + "/obox/obox.js")
        assert stale.status_code == 404
        assert stale.headers["cache-control"] == "no-store"


async def test_collectstatic_rewrites_css_and_manifest(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    static_dir = tmp_path / "static"
    (static_dir / "img").mkdir(parents=True)
    (static_dir / "img" / "bg.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (static_dir / "app.css").write_text('body { background: url("img/bg.png"); }\n')
    dest = tmp_path / "staticfiles"
    app = obox.create_app(obox.Settings(SECRET_KEY="test", STATIC_ROOT=dest))
    manifest = collectstatic(app.state.registry, dest)
    assert "img/bg.png" in manifest
    assert "app.css" in manifest
    assert (dest / "manifest.json").is_file()
    rewritten_css = (dest / manifest["app.css"]).read_text()
    assert manifest["img/bg.png"] in rewritten_css
