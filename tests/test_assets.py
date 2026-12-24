import os
import re

import httpx
import obox
import pytest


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
        prefix = re.search(r"/static/v/[a-f0-9]{64}/", page.text)[0]
        assert f"{prefix}logo.svg?theme=dark#mark" in page.text
        assert f"{prefix}obox/obox.js" in page.text
        for path in [
            "logo.svg",
            "obox/obox.js",
            "obox/vendor/tabler-icons/fonts/tabler-icons.woff2",
        ]:
            asset = await c.get(prefix + path)
            assert asset.status_code == 200
            assert asset.headers["cache-control"] == "public, max-age=31536000, immutable"
            assert "set-cookie" not in asset.headers
            assert "accept-language" not in asset.headers.get("vary", "").lower()
            assert (await c.head(prefix + path)).headers["etag"] == asset.headers["etag"]
        old = await c.get("/static/logo.svg")
        assert old.headers["cache-control"] == "no-cache"
        validators = {"If-None-Match": old.headers["etag"]}
        assert (await c.get("/static/logo.svg", headers=validators)).status_code == 304
    async with client() as c:
        assert prefix in (await c.get("/auth/login")).text
    mtime = logo.stat().st_mtime
    logo.write_bytes(b"two")
    os.utime(logo, (mtime, mtime))
    async with client() as c:
        assert prefix not in (await c.get("/auth/login")).text
        stale = await c.get(prefix + "logo.svg", headers=validators)
        assert stale.status_code == 404
        assert stale.headers["cache-control"] == "no-store"
        assert (await c.get("/static/logo.svg", headers=validators)).content == b"two"


async def test_debug_assets(logo):
    async with client(DEBUG=True, STATIC_BASE_URL="https://cdn.test/assets") as c:
        assert "/static/obox/obox.js" in (await c.get("/auth/login")).text
        asset = await c.get("/static/logo.svg")
        assert asset.headers["cache-control"] == "no-store"
        logo.write_bytes(b"two")
        assert (await c.get("/static/logo.svg")).content == b"two"


@pytest.mark.parametrize("cdn", [None, "https://cdn.test/assets/"])
async def test_static_urls(logo, cdn):
    icon = "/static/v/" + "0" * 64 + "/logo.svg"
    async with client("/app", STATIC_BASE_URL=cdn, FAVICON=icon, LOGO="https://img.test/a") as c:
        page = await c.get("/auth/login")
        error = await c.get("/missing")
        base = cdn or "/app/static/"
        prefix = base + re.search(r"v/[a-f0-9]{64}/", page.text)[0]
        assert "https://img.test/a" in page.text
        assert 'href="/app/"' in error.text
        for response in [page, error]:
            assert prefix + "logo.svg" in response.text
            assert prefix + "obox/obox.css" in response.text
        if not cdn:
            assert (await c.get("https://test" + prefix + "logo.svg")).content == b"one"


async def test_project_url_for(logo):
    templates = logo.parent.parent / "templates"
    templates.mkdir()
    (templates / "base.html").write_text(
        """{{ url_for('project_static', path='logo.svg', size=32) }}"""
    )
    async with client() as c:
        page = await c.get("/auth/login")
        assert re.fullmatch(r"/static/v/[0-9a-f]{64}/logo\.svg\?size=32", page.text.strip())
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
