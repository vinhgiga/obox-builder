import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from obox.cli import main, startapp, startproject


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


@pytest.mark.parametrize(
    "name", ["bad-name", "class", "app.class", "1app", "../demo", "app..x", ".x", ""]
)
def test_startapp_rejects_invalid_names(name: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="valid Python identifier"):
        startapp(name, tmp_path / "target")
    assert not (tmp_path / "target").exists()


def test_startapp_creates_expected_files(tmp_path: Path) -> None:
    app = startapp("app.products", tmp_path / "products")
    assert {path.name for path in app.iterdir()} == {"__init__.py", "apps.py", "models.py"}
    for path in app.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        compile(source, str(path), "exec")
        assert "__APP_" not in source
    assert 'name = "app.products"' in (app / "apps.py").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("name", "config_name"),
    [
        ("products", "ProductsConfig"),
        ("order_items", "OrderItemsConfig"),
        ("app.products", "ProductsConfig"),
    ],
)
def test_startapp_config_class_name(name: str, config_name: str, tmp_path: Path) -> None:
    app = startapp(name, tmp_path / "app")
    assert f"class {config_name}(AppConfig):" in (app / "apps.py").read_text(encoding="utf-8")


def test_startapp_dotted_name_makes_namespace_parents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    app = startapp("app.products")
    assert not (tmp_path / "app" / "__init__.py").exists()
    assert (app / "__init__.py").is_file()


def test_startapp_preserves_existing_directory_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    existing = tmp_path / "products"
    existing.mkdir()
    marker = existing / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    with pytest.raises(FileExistsError, match="not empty"):
        startapp("products")
    assert marker.read_text(encoding="utf-8") == "keep"

    app = startapp("products", existing)
    assert marker.read_text(encoding="utf-8") == "keep"
    assert (app / "apps.py").is_file()


def test_startapp_refuses_existing_template_files_without_overwriting(tmp_path: Path) -> None:
    app = tmp_path / "app"
    app.mkdir()
    apps_file = app / "apps.py"
    apps_file.write_text("keep", encoding="utf-8")
    with pytest.raises(FileExistsError, match="Scaffold files already exist"):
        startapp("products", app)
    assert apps_file.read_text(encoding="utf-8") == "keep"
    assert not (app / "models.py").exists()


def test_startapp_rejects_existing_module_names(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="existing Python module"):
        startapp("json", tmp_path / "json")
    assert not (tmp_path / "json").exists()

    (tmp_path / "settings.py").write_text("# project settings\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"settings\.py"):
        startapp("settings", tmp_path / "settings_app")
    assert not (tmp_path / "settings_app").exists()


def test_startapp_rolls_back_new_directories_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from obox import cli

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        cli,
        "_APP_TEMPLATE_FILES",
        {"__init__.py": "__init__.py.tmpl", "apps.py": "missing-template.tmpl"},
    )
    with pytest.raises(FileNotFoundError):
        startapp("app.products")
    assert not (tmp_path / "app").exists()


def test_startapp_command_dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["startapp", "app.products"]) == 0
    output = capsys.readouterr().out
    assert "Created app 'app.products'" in output
    assert "app.products.apps.ProductsConfig" in output
    assert (tmp_path / "app" / "products" / "apps.py").is_file()
    assert not (tmp_path / "settings.py").exists()
    assert not (tmp_path / "main.py").exists()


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


def test_generated_app_runs_migrations_in_an_isolated_process(tmp_path: Path) -> None:
    project = startproject("example", tmp_path / "example")
    app = startapp("app.products", project / "app" / "products")
    (app / "models.py").write_text(
        "from obox.db import Base\n"
        "from sqlalchemy import String\n"
        "from sqlalchemy.orm import Mapped, mapped_column\n\n"
        "class Product(Base):\n"
        '    __tablename__ = "products_product"\n'
        "    id: Mapped[int] = mapped_column(primary_key=True)\n"
        "    name: Mapped[str] = mapped_column(String(100), unique=True)\n",
        encoding="utf-8",
    )
    settings = project / "settings.py"
    settings.write_text(
        settings.read_text(encoding="utf-8")
        + '\nINSTALLED_APPS.append("app.products.apps.ProductsConfig")\n',
        encoding="utf-8",
    )
    main_file = project / "main.py"
    main_file.write_text(
        main_file.read_text(encoding="utf-8")
        + "\nfrom app.products.models import Product\n"
        + "obox.register(Product)\n",
        encoding="utf-8",
    )
    script = """
from obox.cli import main
assert main(["migrate"]) == 0
assert main(["makemigrations", "products", "-m", "initial"]) == 0
assert main(["migrate"]) == 0
from main import app
from app.products.models import Product
from obox.apps import apps
assert app.title == "example"
assert apps.get_model("products.product") is Product
"""
    subprocess.run(  # noqa: S603 - generated project in isolated test directory
        [sys.executable, "-c", script],
        cwd=project,
        env={**os.environ, "OBOX_SETTINGS_MODULE": "settings"},
        check=True,
        capture_output=True,
        text=True,
    )
    assert list((app / "migrations").glob("*.py"))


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
