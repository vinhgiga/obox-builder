"""Enforce the dependency order of the Obox packages."""

import ast
import sys
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path

LAYERS = (
    ("core",),
    ("db", "schema", "widgets"),
    ("query", "resource"),
    ("views",),
    ("__main__", "apps", "auth", "cli", "conf", "migrations"),
    ("web", "testing"),
)
LAYER = {name: level for level, packages in enumerate(LAYERS, 1) for name in packages}
LAYER.update(
    {
        "contrib": 5,
        "contrib.analytics.views": 4,
        "contrib.analytics.web": 6,
        "contrib.auth.models": 2,
        "contrib.auth.web": 6,
        "contrib.comments.models": 2,
        "contrib.comments.schemas": 2,
        "contrib.comments.service": 3,
        "contrib.comments.queries": 3,
        "contrib.comments.web": 6,
        "contrib.comments.inbox": 6,
        "contrib.files.fields": 2,
        "contrib.files.models": 2,
        "contrib.files.service": 3,
        "contrib.files.web": 6,
        "contrib.history.models": 2,
        "contrib.history.service": 3,
        "contrib.history.web": 6,
        "contrib.jobs.models": 2,
    }
)
WEB_ONLY = {"fastapi", "httpx", "jinja2", "starlette", "uvicorn"}


def module_layer(module: str) -> int | None:
    while module:
        if module in LAYER:
            return LAYER[module]
        module = module.rpartition(".")[0]
    return None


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


def violation(module: str, level: int, name: str) -> str:
    if name == "obox":
        return "use a direct module import inside Obox"
    if name.startswith("obox."):
        if module.partition(".")[0] == "apps" and name.split(".")[1] == "contrib":
            return "obox.apps cannot import obox.contrib"
        target = module_layer(name.removeprefix("obox."))
        if target is None:
            return "import target has no assigned layer"
        if target > level:
            return f"layer {level} cannot import layer {target}"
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
        module = ".".join(relative.with_suffix("").parts).removesuffix(".__init__")
        level = module_layer(module)
        if level is None:
            errors.append(f"obox/{relative}: source file has no assigned layer")
            continue
        package = ".".join(("obox", *relative.parts[:-1]))
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for name, lineno in imported_modules(tree, package):
            if message := violation(module, level, name):
                errors.append(f"obox/{relative}:{lineno}: {name}: {message}")
    return errors


if __name__ == "__main__":
    if errors := check_imports(Path(__file__).resolve().parents[1] / "obox"):
        sys.stderr.write("\n".join(errors) + "\n")
        raise SystemExit(1)
