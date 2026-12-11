import os
import shutil
from pathlib import Path
from subprocess import run
from sys import executable

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/polls_project/polls"


def cli(directory: Path, *args: str, expected: int = 0, as_module: bool = False) -> str:
    console_script = Path(executable).parent / "obox"
    entrypoint = [executable, "-m", "obox"] if as_module else [str(console_script)]
    result = run(  # noqa: S603
        [*entrypoint, *args], cwd=directory, capture_output=True, text=True, check=False, timeout=30
    )
    assert result.returncode == expected, result.stdout + result.stderr
    return result.stdout + result.stderr


def test_scaffold_copy_and_migrations(tmp_path: Path):
    root = tmp_path / "Demo_Project"
    cli(tmp_path, "--settings", "missing_settings", "createproject", root.name)
    assert "Add 'notes' to Settings.apps." in cli(root, "createapp", "notes")
    assert 'name = "demo-project"' in (root / "pyproject.toml").read_text()
    assert (root / ".env.example").is_file()
    assert '["obox.contrib.auth"]' in (root / "settings.py").read_text()
    app_config = (root / "notes/apps.py").read_text()
    assert 'class NotesConfig(AppConfig):\n    name = "notes"' in app_config
    assert (root / "notes/migrations/versions/.gitkeep").is_file()
    assert (root / "notes/templates/notes/.gitkeep").is_file()
    assert (root / "notes/static/notes/.gitkeep").is_file()
    shutil.copytree(EXAMPLE, root / "polls", ignore=shutil.ignore_patterns("__pycache__"))
    (root / "settings.py").write_text(
        "from obox.conf import Settings as BaseSettings\n"
        "class Settings(BaseSettings):\n"
        '    apps: list[str] = ["obox.contrib.auth", "obox.contrib.history", '
        '"notes", "polls"]\n'
        "    admin_enabled: bool = True\n"
        f"    database_url: str = {('sqlite+aiosqlite:///' + str(root / 'cli.sqlite3'))!r}\n"
    )
    (root / "notes/apps.py").write_text(
        "from obox import AppConfig\n"
        "class NotesConfig(AppConfig):\n"
        '    name = "notes"\n'
        '    depends_on = ["polls"]\n'
    )
    (root / "notes/models.py").write_text(
        "from obox.db import Base, fk\n"
        "from polls.models import Question\n"
        "from sqlalchemy.orm import Mapped\n"
        "class Note(Base):\n"
        "    question_id: Mapped[int] = fk(Question)\n"
    )
    assert "Generating" in cli(root, "makemigrations", "notes", "-m", "initial")
    assert "CREATE TABLE polls_question" in cli(root, "migrate", "--sql")
    assert "CREATE TABLE notes_note" in cli(root, "migrate", "--sql")
    assert "obox_history" not in cli(root, "migrate", "auth", "--sql")
    assert "CREATE TABLE IF NOT EXISTS obox_history" in cli(root, "migrate", "history", "--sql")
    cli(root, "migrate")
    assert "Obox checks passed" in cli(root, "check")
    assert "pending: none" in cli(root, "showmigrations", "polls")
    assert "dependent app" in cli(root, "downgrade", "polls", "base", expected=1)
    assert cli(root, "routes") == (ROOT / "tests/exposed_routes.txt").read_text()
    with (root / "notes/models.py").open("a") as model:
        model.write("    text: Mapped[str]\n")
    assert "upgrade operations" in cli(root, "check", expected=1)
    cli(root, "downgrade", "notes", "base")
    cli(root, "downgrade", "polls", "base")


def test_createproject_here(tmp_path: Path):
    root = tmp_path / "demo"
    root.mkdir()
    cli(root, "createproject", ".", as_module=True)
    assert (root / "main.py").is_file()
    assert not (root / ".venv").exists()
    assert "must be a new or empty directory" in cli(root, "createproject", ".", expected=1)
    for name in ("startproject", "startapp"):
        assert f"No such command '{name}'" in cli(root, name, expected=2)


def test_dev_reports_import_failure(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OBOX_SETTINGS_MODULE", "original")
    (tmp_path / "broken.py").write_text(
        "import os\n"
        'assert os.environ["OBOX_SETTINGS_MODULE"] == "alternate"\n'
        'raise ImportError("broken ASGI app")\n'
    )
    output = cli(
        tmp_path, "--settings", "alternate", "dev", "--entrypoint", "broken:app", expected=1
    )
    assert "ImportError: broken ASGI app" in output


def test_polls_reference_size():
    source = (EXAMPLE / name for name in ("apps.py", "models.py", "views.py"))
    lines = [
        line
        for path in source
        for line in path.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert len(lines) <= 40


def test_settings_switch(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("OBOX_SETTINGS_MODULE", raising=False)
    assert os.getenv("OBOX_SETTINGS_MODULE") is None
    (tmp_path / "alternate.py").write_text(
        "from obox.conf import Settings\n",
    )
    assert "public" in cli(tmp_path, "--settings", "alternate", "routes")
