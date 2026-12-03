import asyncio
import json
import os
import re
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from obox.cli import main, startapp, startproject
from sqlalchemy.ext.asyncio import create_async_engine

_CLI = (sys.executable, "-u", "-c", "from obox.cli import main; raise SystemExit(main())")


def project_env(project: Path) -> dict[str, str]:
    return {
        **os.environ,
        "OBOX_SETTINGS_MODULE": "main",
        "OBOX_DATABASE_NAME": str(project / "db.sqlite3"),
    }


def project_option(project: Path, declaration: str) -> None:
    module = project / "main.py"
    marker = '\n\nos.environ.setdefault("OBOX_SETTINGS_MODULE", "main")'
    module.write_text(module.read_text().replace(marker, f"\n    {declaration}{marker}", 1))


def install_apps(project: Path, *apps: str) -> None:
    installed = ["obox.contrib.auth.apps.AuthConfig", *apps]
    project_option(project, f"INSTALLED_APPS: list[str] = {installed!r}")


def run_cli(project: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - generated project in an isolated test directory
        [*_CLI, *args],
        cwd=project,
        env=project_env(project),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


@pytest.fixture(params=["sqlite", "postgresql"])
def migration_project(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[Path]:
    if request.param == "sqlite":
        yield startproject("example", tmp_path)
        return
    dsn = os.environ.get("OBOX_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("PostgreSQL migration integration")
    url = sa.make_url(dsn)
    schema = "migration_" + uuid4().hex

    async def manage_schema(*, create: bool) -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as connection:
                operation = (
                    sa.schema.CreateSchema(schema)
                    if create
                    else sa.schema.DropSchema(schema, cascade=True)
                )
                await connection.execute(operation)
        finally:
            await engine.dispose()

    project = startproject("example", tmp_path)
    database = {
        "ENGINE": "obox.db.backends.postgresql",
        "NAME": url.database,
        "USER": url.username,
        "PASSWORD": url.password,
        "HOST": url.host,
        "PORT": url.port,
        "OPTIONS": {"server_settings": {"search_path": schema}},
    }
    project_option(project, f'DATABASES: dict[str, Any] = {{"default": {database!r}}}')
    asyncio.run(manage_schema(create=True))
    try:
        yield project
    finally:
        asyncio.run(manage_schema(create=False))


@pytest.mark.parametrize("name", ["", ".", "..", "../demo", "a\\b"])
def test_startproject_rejects_invalid_names(name: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="valid directory name"):
        startproject(name, tmp_path / "project")
    assert not (tmp_path / "project").exists()


def test_scaffold_embeds_settings_and_keeps_existing_project_files(tmp_path: Path) -> None:
    marker = tmp_path / "pyproject.toml"
    marker.write_text("# user configuration\n")
    project = startproject("example", tmp_path)
    assert marker.read_text() == "# user configuration\n"
    assert not (project / "settings.py").exists()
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
    settings = [(path / "main.py").read_text() for path in (one, two)]
    matches = [re.search(r'"OBOX_SECRET_KEY",\s*"([^"]+)"', value) for value in settings]
    assert all(matches)
    keys = [match[1] for match in matches if match is not None]
    assert keys[0] != keys[1]
    assert "__SECRET_KEY__" not in settings[0]
    assert "__PROJECT_NAME__" not in settings[0]
    assert 'PROJECT_NAME: str = "one"' in settings[0]


def test_commands_write_to_expected_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["startproject", "my-shop"]) == 0
    assert (tmp_path / "my-shop" / "main.py").is_file()
    with pytest.raises(FileExistsError, match="not empty"):
        startproject("my-shop")
    capsys.readouterr()

    assert main(["collectstatic", "assets"]) == 0
    manifest = json.loads(capsys.readouterr().out)
    for namespace, name in (("builder", "tabler.min.css"), ("analytics", "http.js")):
        assert (tmp_path / "assets" / namespace / manifest[namespace] / name).is_file()
    assert main(["collectstatic", "assets"]) == 0
    assert json.loads(capsys.readouterr().out) == manifest


@pytest.mark.parametrize("name", ["my-app", "class", "x.y"])
def test_startapp_rejects_invalid_names(name: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Python identifier"):
        startapp(name, tmp_path / "products")
    assert not (tmp_path / "products").exists()


def test_startapp_rejects_invalid_or_existing_destinations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    (project / "products").mkdir()
    with pytest.raises(FileExistsError, match="already exists"):
        startapp("products")
    for name in (".", "my-apps/products", "class/products"):
        with pytest.raises(ValueError, match="Python identifier"):
            startapp("products", Path(name))
    with pytest.raises(ValueError, match="inside the current directory"):
        startapp("products", tmp_path / "outside")
    assert list(project.iterdir()) == [project / "products"]


def test_startapp_generates_an_importable_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from obox.apps import Apps

    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    assert main(["startapp", "products", "example_apps/products"]) == 0
    destination = tmp_path / "example_apps/products"
    assert {path.name for path in destination.iterdir()} == {"__init__.py", "apps.py", "models.py"}
    entry = "example_apps.products.apps.ProductsConfig"
    assert f'"{entry}"' in capsys.readouterr().out
    registry = Apps()
    registry.populate([entry])
    assert registry.ready
    assert [config.name for config in registry.get_app_configs()] == ["example_apps.products"]


def test_startapp_uses_a_lowercase_label_for_an_uppercase_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from obox.apps import AppConfig

    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    config = AppConfig.create(startapp("StockItems"))
    assert config.name == "StockItems"
    assert config._label == "stockitems"


def test_generated_project_runs_in_an_isolated_process(
    migration_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = migration_project
    inventory = project / "inventory"
    monkeypatch.chdir(project)
    entry = startapp("inventory")
    assert entry == "inventory.apps.InventoryConfig"
    install_apps(project, entry)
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
assert main(["migrate", "--plan"]) == 0
assert main(["migrate"]) == 0
assert main(["makemigrations", "inventory", "--check"]) == 1
assert main(["makemigrations", "inventory", "--dry-run"]) == 0
assert main(["makemigrations", "inventory"]) == 0
assert main(["showmigrations", "inventory"]) == 0
assert main(["migrate", "inventory"]) == 0
assert main(["showmigrations"]) == 0
assert main(["makemigrations", "--check"]) == 0
assert main(["migrate", "auth", "zero", "--plan"]) == 0
assert main(["migrate", "inventory", "zero", "--yes"]) == 0
assert main(["createsuperuser", "--username", "admin", "--noinput"]) == 0
from main import app
async def run():
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            home = await client.get("/")
            assert home.status_code == 303
            assert home.headers["location"].startswith("/auth/login")
            assert (await client.get("/admin/")).status_code == 404
            assert (await client.get("/auth/login", follow_redirects=True)).status_code == 200
            assert (await client.get("/docs")).status_code == 303
            assert (await client.get("/openapi.json")).status_code == 401
asyncio.run(run())
"""
    result = subprocess.run(  # noqa: S603 - generated project in isolated test directory
        [sys.executable, "-c", script],
        cwd=project,
        env={
            **project_env(project),
            "OBOX_SUPERUSER_PASSWORD": "generated-test-account-value",
        },
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    denied = run_cli(project, "migrate", "auth", "zero")
    assert denied.returncode == 1
    assert "Downgrades require confirmation. Run with --yes" in denied.stderr
    reverted = run_cli(project, "migrate", "auth", "zero", "--yes")
    assert reverted.returncode == 0, reverted.stderr
    assert "Revert auth" in reverted.stdout


def empty_revision(project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(project)
    entry = startapp("records")
    install_apps(project, entry)
    created = run_cli(project, "makemigrations", "records", "--empty", "-m", "test revision")
    assert created.returncode == 0, created.stderr
    return next((project / "records/migrations").glob("*.py"))


def test_sqlite_migration_with_foreign_key_violation_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = startproject("example", tmp_path)
    revision = empty_revision(project, monkeypatch)
    revision.write_text(
        revision.read_text().replace(
            "    pass",
            '    op.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")\n'
            '    op.execute("CREATE TABLE child (parent_id INTEGER REFERENCES parent(id))")\n'
            '    op.execute("INSERT INTO child VALUES (1)")',
            1,
        )
    )
    result = run_cli(project, "migrate", "records")
    assert result.returncode == 1
    assert "Migration would violate a foreign key" in result.stderr
    with closing(sqlite3.connect(project / "db.sqlite3")) as connection:
        assert not connection.execute(
            "SELECT name FROM sqlite_schema WHERE name IN ('parent', 'child')"
        ).fetchall()


@pytest.mark.parametrize("migration_project", ["postgresql"], indirect=True)
def test_postgres_rejects_a_second_migration_process(
    migration_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    revision = empty_revision(migration_project, monkeypatch)
    revision.write_text(
        revision.read_text().replace(
            "    pass",
            '    print("First migration reached upgrade", flush=True)\n'
            '    op.execute("SELECT pg_advisory_xact_lock(1631)")',
            1,
        )
    )

    async def scenario() -> None:
        engine = create_async_engine(os.environ["OBOX_TEST_DATABASE_URL"])
        try:
            async with engine.connect() as connection:
                await connection.execute(sa.select(sa.func.pg_advisory_lock(1631)))
                first = await asyncio.create_subprocess_exec(
                    *_CLI,
                    "migrate",
                    "records",
                    cwd=migration_project,
                    env=project_env(migration_project),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    assert first.stdout is not None
                    async with asyncio.timeout(15):
                        async for line in first.stdout:
                            if b"First migration reached upgrade" in line:
                                break
                        else:
                            raise AssertionError("The first migration never reached upgrade.")
                    second = await asyncio.to_thread(
                        run_cli, migration_project, "migrate", "records"
                    )
                    assert second.returncode == 1
                    assert "Another Obox migration process is running" in second.stderr
                finally:
                    await connection.execute(sa.select(sa.func.pg_advisory_unlock(1631)))
                    try:
                        _, error = await asyncio.wait_for(first.communicate(), 15)
                    except TimeoutError:
                        first.kill()
                        await first.wait()
                        raise
                assert first.returncode == 0, error.decode()
        finally:
            await engine.dispose()

    asyncio.run(scenario())


def test_makemigrations_orders_new_cross_app_dependencies(
    migration_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = migration_project
    monkeypatch.chdir(project)
    installed = [startapp("inventory"), startapp("orders")]
    install_apps(project, *installed)
    (project / "inventory/models.py").write_text(
        "from obox.db import Base\n"
        "from sqlalchemy.orm import Mapped, mapped_column\n"
        "class Item(Base):\n"
        '    __tablename__ = "inventory_item"\n'
        "    id: Mapped[int] = mapped_column(primary_key=True)\n"
    )
    (project / "orders/models.py").write_text(
        "from obox.db import Base\n"
        "from sqlalchemy import ForeignKey\n"
        "from sqlalchemy.orm import Mapped, mapped_column\n"
        "class Order(Base):\n"
        '    __tablename__ = "customer_order"\n'
        "    id: Mapped[int] = mapped_column(primary_key=True)\n"
        '    item_id: Mapped[int] = mapped_column(ForeignKey("inventory_item.id"))\n'
    )
    assert run_cli(project, "migrate", "auth").returncode == 0
    invalid = run_cli(project, "makemigrations", "orders", "--dry-run")
    assert invalid.returncode == 1
    assert "Include app 'inventory'" in invalid.stderr
    generated = run_cli(project, "makemigrations", "orders", "inventory")
    assert generated.returncode == 0, generated.stderr
    pending = run_cli(project, "makemigrations", "--check")
    assert pending.returncode == 1
    assert "Database is behind the migration history" in pending.stderr
    history = run_cli(project, "showmigrations", "orders")
    revision = re.search(r"\[ \] ([a-f0-9]+) initial", history.stdout)
    assert revision is not None, history.stdout + history.stderr
    target = revision[1][:8]
    plan = run_cli(project, "migrate", "orders", target, "--plan")
    assert plan.returncode == 0, plan.stderr
    assert plan.stdout.index("Apply inventory") < plan.stdout.index("Apply orders")
    unknown = run_cli(project, "migrate", "orders", "invalid")
    assert unknown.returncode == 1
    assert "must identify one migration" in unknown.stderr
    applied = run_cli(project, "migrate", "orders", target)
    assert applied.returncode == 0, applied.stderr
    status = run_cli(project, "showmigrations", "inventory", "orders")
    assert status.stdout.count("[X]") == 2


def test_createsuperuser_reports_noninteractive_setup_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = startproject("example", tmp_path)
    monkeypatch.delenv("OBOX_SUPERUSER_USERNAME", raising=False)
    monkeypatch.delenv("OBOX_SUPERUSER_PASSWORD", raising=False)
    before = run_cli(project, "createsuperuser", "--noinput", "--username", "admin")
    assert before.returncode == 1
    assert "migrate" in before.stderr
    migrated = run_cli(project, "migrate", "auth")
    assert migrated.returncode == 0, migrated.stderr
    for username, message in (
        ([], "Use --username or OBOX_SUPERUSER_USERNAME"),
        (["--username", " "], "Username must contain between 1 and 150 characters"),
        (["--username", "admin"], "Set OBOX_SUPERUSER_PASSWORD"),
    ):
        result = run_cli(project, "createsuperuser", "--noinput", *username)
        assert result.returncode == 1
        assert message in result.stderr
    monkeypatch.setenv("OBOX_SUPERUSER_PASSWORD", "123")
    weak = run_cli(project, "createsuperuser", "--noinput", "--username", "admin")
    assert weak.returncode == 1
    assert "password is too short" in weak.stderr
    monkeypatch.setenv("OBOX_SUPERUSER_PASSWORD", "unique local test passphrase")
    created = run_cli(project, "createsuperuser", "--noinput", "--username", "admin")
    assert created.returncode == 0, created.stderr
    duplicate = run_cli(project, "createsuperuser", "--noinput", "--username", "admin")
    assert duplicate.returncode == 1
    assert "already exists" in duplicate.stderr


def test_createsuperuser_interactive_uses_default_username_and_retries_passwords(
    tmp_path: Path,
) -> None:
    project = startproject("example", tmp_path)
    assert run_cli(project, "migrate", "auth").returncode == 0
    script = """
from unittest.mock import patch
from obox.cli import main
password = "unique local interactive passphrase"
entries = ["one", "two", " ", " ", "x" * 1025, "x" * 1025, password, password]
with (
    patch("getpass.getuser", return_value="interactive-admin"),
    patch("builtins.input", return_value=" "),
    patch("getpass.getpass", side_effect=entries),
):
    raise SystemExit(main(["createsuperuser"]))
"""
    result = subprocess.run(  # noqa: S603 - generated project in an isolated test directory
        [sys.executable, "-c", script],
        cwd=project,
        env=project_env(project),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for message in (
        "Your passwords didn't match",
        "Blank passwords aren't allowed",
        "Use at most 1024 characters",
        "Superuser 'interactive-admin' created",
    ):
        assert message in result.stdout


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
        env={**os.environ, "OBOX_SETTINGS_MODULE": "main"},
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
    with pytest.raises(FileNotFoundError):
        startproject("project", tmp_path / "new" / "project")
    assert list(tmp_path.iterdir()) == [marker]
