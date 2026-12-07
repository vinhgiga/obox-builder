import keyword
import re
from pathlib import Path

from obox.core.names import snake_case

PROJECT = {
    "main.py": (
        "from fastapi import FastAPI\nfrom obox import IndexView, Obox\n\n"
        "app = FastAPI()\nobox = Obox()\napp.include_router(obox.router)\n"
        'app.add_api_route("/", obox.index_view(IndexView), methods=["GET"], '
        'name="index", include_in_schema=False)\n'
    ),
    "settings.py": (
        "from obox.conf import Settings as OboxSettings\n\n\n"
        "class Settings(OboxSettings):\n"
        '    apps: list[str] = ["obox.contrib.auth"]\n'
        "    secure_cookies: bool = False  # local development\n"
    ),
    "pyproject.toml": (
        '[project]\nname = "{name}"\nversion = "0.1.0"\nrequires-python = ">=3.12"\n'
        'dependencies = ["obox>=0.3,<0.4"]\n\n[dependency-groups]\n'
        'dev = ["pytest", "ruff", "pyright"]\n'
    ),
    "README.md": (
        "# {name}\n\nAdd each installed app to `Settings.apps` in `settings.py`.\n"
        "Use `uv run obox makemigrations --message initial` and `uv run obox migrate` "
        "to prepare the database. Run `just dev` and open `/`.\n\n"
        "Set `admin_enabled = True` to enable role management at `/_obox/admin`. "
        "Run `uv run obox createsuperuser` after migrations. Enable secure cookies in production.\n"
    ),
    "justfile": (
        "dev:\n    uv run uvicorn main:app --reload\n\n"
        "test:\n    uv run pytest\n\n"
        "lint:\n    uv run ruff check .\n\n"
        "typecheck:\n    uv run pyright\n"
    ),
    ".editorconfig": (
        "root = true\n\n[*]\ncharset = utf-8\nend_of_line = lf\ninsert_final_newline = true\n"
    ),
    ".gitignore": ".venv/\n__pycache__/\n.env\n.env.*\n!.env.example\n*.sqlite3\n",
    ".gitattributes": "* text=auto eol=lf\n",
    ".env.example": "OBOX_DATABASE_URL=sqlite+aiosqlite:///obox.sqlite3\n",
    "tests/test_project.py": (
        "def test_project_imports():\n    from main import app\n\n"
        "    assert app.url_path_for('index') == '/'\n"
        "    assert app.url_path_for('obox-home') == '/_obox'\n"
    ),
}


def startproject(path: Path) -> None:
    name = path.resolve().name.replace("_", "-").lower()
    if not re.fullmatch(r"[a-z][a-z0-9-]*", name):
        raise ValueError("Project directory must have a valid Python distribution name")
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise ValueError(f"{path} must be a new or empty directory")
    path.mkdir(parents=True, exist_ok=True)
    for filename, template in PROJECT.items():
        output = path / filename
        output.parent.mkdir(exist_ok=True)
        with output.open("x") as file:
            file.write(template.format(name=name))


def startapp(name: str) -> None:
    if (
        not re.fullmatch(r"[a-z][a-z0-9_]*", name)
        or keyword.iskeyword(name)
        or name in {"obox", "auth", "settings", "main"}
    ):
        raise ValueError("App name must be a non-reserved Python identifier in snake_case")
    path = Path(name)
    path.mkdir()
    cls_name = "".join(part.title() for part in snake_case(name).split("_"))
    (path / "__init__.py").touch()
    (path / "apps.py").write_text(
        "from obox import AppConfig\n\n\n"
        f"class {cls_name}Config(AppConfig):\n    name = {name!r}\n",
    )
    (path / "models.py").write_text('"""SQLAlchemy models and API schemas."""\n')
    (path / "views.py").write_text('"""Explicitly exposed model views."""\n')
    for directory in ("migrations/versions", f"templates/{name}", f"static/{name}"):
        placeholder = path / directory / ".gitkeep"
        placeholder.parent.mkdir(parents=True, exist_ok=True)
        placeholder.touch()
