import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from obox.cli import main, startproject


@pytest.mark.parametrize("name", ["bad-name", "class", "../demo"])
def test_startproject_rejects_invalid_names(name: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="valid Python identifier"):
        startproject(name, tmp_path / "project")
    assert not (tmp_path / "project").exists()


def test_scaffold_uses_standard_settings_and_keeps_existing_project_files(tmp_path: Path) -> None:
    marker = tmp_path / "pyproject.toml"
    marker.write_text("# user configuration\n")
    project = startproject("example", tmp_path)
    assert marker.read_text() == "# user configuration\n"
    assert (project / "settings.py").is_file()
    assert not (project / "models.py").exists()
    assert not (project / "urls.py").exists()
    assert not (project / "setting.py").exists()
    for path in project.rglob("*.py"):
        compile(path.read_text(), str(path), "exec")
    original = (project / "main.py").read_text()
    with pytest.raises(FileExistsError, match="already exist"):
        startproject("example", tmp_path)
    assert (project / "main.py").read_text() == original


def test_generated_secrets_are_unique_and_template_values_are_replaced(tmp_path: Path) -> None:
    one = startproject("one", tmp_path / "one")
    two = startproject("two", tmp_path / "two")
    settings = [(path / "settings.py").read_text() for path in (one, two)]
    matches = [re.search(r'"OBOX_SECRET_KEY",\s*"([^"]+)"', value) for value in settings]
    assert all(matches)
    keys = [match[1] for match in matches if match is not None]
    assert keys[0] != keys[1]
    assert "__SECRET_KEY__" not in settings[0]
    assert "__PROJECT_NAME__" not in settings[0]
    assert 'PROJECT_NAME = "one"' in settings[0]


def test_commands_write_to_expected_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["startproject", "project"]) == 0
    assert (tmp_path / "project" / "settings.py").is_file()
    capsys.readouterr()

    assert main(["collectstatic", "assets"]) == 0
    manifest = json.loads(capsys.readouterr().out)
    for namespace, name in (("builder", "tabler.min.css"), ("analytics", "http.js")):
        assert (tmp_path / "assets" / namespace / manifest[namespace] / name).is_file()
    assert main(["collectstatic", "assets"]) == 0
    assert json.loads(capsys.readouterr().out) == manifest


def test_generated_project_runs_in_an_isolated_process(tmp_path: Path) -> None:
    project = startproject("example", tmp_path)
    inventory = project / "inventory"
    inventory.mkdir()
    (inventory / "apps.py").write_text(
        "from obox.apps import AppConfig\n"
        "class InventoryConfig(AppConfig):\n"
        '    name = "inventory"\n',
        encoding="utf-8",
    )
    (inventory / "models.py").write_text(
        "from obox.db import Base\n"
        "from sqlalchemy import ForeignKey\n"
        "from sqlalchemy.orm import Mapped, mapped_column\n"
        "class Item(Base):\n"
        '    __tablename__ = "inventory_item"\n'
        "    id: Mapped[int] = mapped_column(primary_key=True)\n"
        '    owner_id: Mapped[int] = mapped_column(ForeignKey("obox_auth_users.id"))\n',
        encoding="utf-8",
    )
    script = """
import asyncio
import httpx
from obox.cli import main
from obox.conf import settings
settings.INSTALLED_APPS.append("inventory.apps.InventoryConfig")
assert main(["migrate", "--plan"]) == 0
assert main(["migrate"]) == 0
assert main(["makemigrations", "inventory", "--check"]) == 1
assert main(["makemigrations", "inventory", "--dry-run"]) == 0
assert main(["makemigrations", "inventory"]) == 0
assert main(["migrate", "inventory"]) == 0
assert main(["showmigrations"]) == 0
assert main(["makemigrations", "--check"]) == 0
assert main(["migrate", "auth", "zero", "--plan"]) == 0
assert main(["migrate", "inventory", "zero", "--yes"]) == 0
assert main(["createsuperuser", "--username", "admin", "--noinput"]) == 0
from main import app
assert settings.DATABASES["default"]["ENGINE"] == "obox.db.backends.sqlite3"
async def run():
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            home = await client.get("/")
            assert home.status_code == 303
            assert home.headers["location"].startswith("/auth/login")
            assert (await client.get("/admin/")).status_code == 404
            assert (await client.get("/auth/login", follow_redirects=True)).status_code == 200
            assert (await client.get("/openapi.json")).status_code == 404
asyncio.run(run())
"""
    subprocess.run(  # noqa: S603 - generated project in isolated test directory
        [sys.executable, "-c", script],
        cwd=project,
        env={
            **os.environ,
            "OBOX_SETTINGS_MODULE": "settings",
            "OBOX_SUPERUSER_PASSWORD": "generated-test-account-value",
        },
        check=True,
        capture_output=True,
        text=True,
    )


def test_generated_project_serves_frontend_when_dist_exists(tmp_path: Path) -> None:
    project = startproject("example", tmp_path)
    frontend = project / "dist"
    frontend.mkdir()
    (frontend / "index.html").write_text("<main>Frontend</main>")
    (frontend / "asset.txt").write_text("asset")
    script = """
import asyncio
import httpx
from main import app
async def run():
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            page = await client.get("/")
            assert page.status_code == 200
            assert "Frontend" in page.text
            asset = await client.get("/asset.txt")
            assert asset.status_code == 200
            assert asset.text == "asset"
asyncio.run(run())
"""
    subprocess.run(  # noqa: S603 - generated project in isolated test directory
        [sys.executable, "-c", script],
        cwd=project,
        env={**os.environ, "OBOX_SETTINGS_MODULE": "settings"},
        check=True,
        capture_output=True,
        text=True,
    )


def test_generation_failure_preserves_unrelated_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from obox import cli

    marker = tmp_path / "existing.txt"
    marker.write_text("keep")
    original = cli._TEMPLATE_FILES.copy()
    monkeypatch.setattr(cli, "_TEMPLATE_FILES", {**original, "bad.txt": "missing-template"})
    with pytest.raises(FileNotFoundError):
        startproject("project", tmp_path)
    assert list(tmp_path.iterdir()) == [marker]
