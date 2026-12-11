import keyword
import re
from pathlib import Path

from obox.core.names import snake_case

TEMPLATES = Path(__file__).with_name("templates")


def _write_scaffold(path: Path, kind: str, replacements: dict[str, str]) -> None:
    root = TEMPLATES / kind
    templates = sorted(root.rglob("*-template"))
    if not templates:
        raise FileNotFoundError(f"Scaffold templates are missing from {root}")
    for template in templates:
        filename = template.relative_to(root).as_posix().removesuffix("-template")
        source = template.read_text(encoding="utf-8")
        for placeholder, value in replacements.items():
            filename = filename.replace(placeholder, value)
            source = source.replace(placeholder, value)
        output = path / filename
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as file:
            file.write(source)


def create_project(path: Path) -> None:
    name = path.resolve().name.replace("_", "-").lower()
    if not re.fullmatch(r"[a-z][a-z0-9-]*", name):
        raise ValueError("Project directory must have a valid Python distribution name")
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise ValueError(f"{path} must be a new or empty directory")
    path.mkdir(parents=True, exist_ok=True)
    _write_scaffold(path, "project", {"__project_name__": name})


def create_app(name: str) -> None:
    if (
        not re.fullmatch(r"[a-z][a-z0-9_]*", name)
        or keyword.iskeyword(name)
        or name in {"obox", "auth", "settings", "main"}
    ):
        raise ValueError("App name must be a non-reserved Python identifier in snake_case")
    path = Path(name)
    path.mkdir()
    cls_name = "".join(part.title() for part in snake_case(name).split("_"))
    _write_scaffold(path, "app", {"ScaffoldAppConfig": f"{cls_name}Config", "__app_name__": name})
