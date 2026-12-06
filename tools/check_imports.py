"""Enforce the dependency order of the Obox packages."""

import ast
import sys
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path

LAYERS = (
    ("core",),
    ("db", "schema"),
    ("query", "resource"),
    ("views",),
    ("apps", "auth", "cli", "conf", "migrations"),
    ("web", "testing"),
)
LAYER = {name: level for level, packages in enumerate(LAYERS, 1) for name in packages}
WEB_ONLY = {"fastapi", "httpx", "jinja2", "starlette", "uvicorn"}


def imported_modules(tree: ast.AST, package: str) -> Iterator[tuple[str, int]]:
    nodes = list(ast.walk(tree))
    dynamic_calls = {"__import__"}
    importlib_aliases: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "importlib":
                    importlib_aliases.add(alias.asname or alias.name)
                yield alias.name, node.lineno
        elif isinstance(node, ast.ImportFrom):
            name = node.module or ""
            if node.level:
                name = resolve_name("." * node.level + name, package)
            if name == "importlib":
                dynamic_calls.update(
                    alias.asname or alias.name
                    for alias in node.names
                    if alias.name == "import_module"
                )
            yield name, node.lineno

    for node in nodes:
        if not isinstance(node, ast.Call) or not node.args:
            continue
        function, module = node.func, node.args[0]
        if not isinstance(module, ast.Constant) or not isinstance(module.value, str):
            continue
        if (isinstance(function, ast.Name) and function.id in dynamic_calls) or (
            isinstance(function, ast.Attribute)
            and function.attr == "import_module"
            and isinstance(function.value, ast.Name)
            and function.value.id in importlib_aliases
        ):
            yield resolve_name(module.value, package), node.lineno


def violation(level: int, name: str) -> str:
    if name == "obox":
        return "use a direct module import inside Obox"
    if name.startswith("obox."):
        target = name.split(".")[1]
        if target not in LAYER:
            return "import target has no assigned layer"
        if LAYER[target] > level:
            return f"layer {level} cannot import layer {LAYER[target]}"
    else:
        top_level = name.split(".", 1)[0]
        if level == 1 and top_level not in sys.stdlib_module_names:
            return "core can only import the Python standard library and obox.core"
        if level < len(LAYERS) and top_level in WEB_ONLY:
            return "HTTP libraries belong in the FastAPI layer"
    return ""


def check_imports(package_root: Path) -> list[str]:
    errors: list[str] = []
    for path in sorted(package_root.rglob("*.py")):
        relative = path.relative_to(package_root)
        if relative == Path("__init__.py"):
            continue
        level = LAYER.get(relative.parts[0])
        if level is None:
            errors.append(f"obox/{relative}: source file has no assigned layer")
            continue
        package = ".".join(("obox", *relative.parts[:-1]))
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for name, lineno in imported_modules(tree, package):
            if message := violation(level, name):
                errors.append(f"obox/{relative}:{lineno}: {name}: {message}")
    return errors


if __name__ == "__main__":
    if errors := check_imports(Path(__file__).resolve().parents[1] / "obox"):
        sys.stderr.write("\n".join(errors) + "\n")
        raise SystemExit(1)
