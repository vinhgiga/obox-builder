import sys
from pathlib import Path
from subprocess import run

import pytest
from tools.check_imports import check_imports


@pytest.mark.parametrize(
    ("module", "statement", "error"),
    [
        ("core/example.py", "import sqlalchemy", "core can only import"),
        ("core/example.py", "from obox.db import Base", "layer 1 cannot import layer 2"),
        (
            "db/example.py",
            "from obox.resource import ModelResource",
            "layer 2 cannot import layer 3",
        ),
        ("resource/example.py", "from ..views import ModelView", "layer 3 cannot import layer 4"),
        (
            "views/example.py",
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n    from obox.apps import AppConfig",
            "layer 4 cannot import layer 5",
        ),
        ("apps/example.py", "from ..web import context", "layer 5 cannot import layer 6"),
        ("apps/example.py", "from fastapi import Request", "HTTP libraries belong"),
        ("apps/example.py", "from obox import Obox", "use a direct module import"),
        (
            "apps/example.py",
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n    from obox.contrib.analytics.views import Dashboard",
            "obox.apps cannot import obox.contrib",
        ),
        (
            "apps/example.py",
            "from importlib import import_module\nimport_module('obox.contrib.auth.apps')",
            "obox.apps cannot import obox.contrib",
        ),
        (
            "query/example.py",
            "from importlib import import_module as load\nload('obox.apps.registry')",
            "layer 3 cannot import layer 5",
        ),
        ("core/example.py", "__import__('pydantic')", "core can only import"),
        ("views/example.py", "from obox.resource import ModelResource", ""),
        ("core/example.py", "import asyncio\nfrom .names import snake_case", ""),
    ],
)
def test_import_lint(tmp_path: Path, module: str, statement: str, error: str) -> None:
    path = tmp_path / module
    path.parent.mkdir()
    path.write_text(statement, encoding="utf-8")
    errors = check_imports(tmp_path)
    if error:
        assert len(errors) == 1
        assert error in errors[0]
    else:
        assert not errors


def test_core_imports_in_isolation() -> None:
    script = """
import sys

before = set(sys.modules)
import obox.core.principal

imports = set(sys.modules) - before
unexpected = {
    name for name in imports
    if name.partition(".")[0] not in sys.stdlib_module_names
    and name != "obox"
    and not (name == "obox.core" or name.startswith("obox.core."))
}
assert not unexpected, unexpected

from obox import AppConfig, ModelResource, ModelView

web = {"fastapi", "starlette", "jinja2", "obox.web"}
assert web.isdisjoint(sys.modules), web.intersection(sys.modules)
"""
    result = run(  # noqa: S603
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_contrib_routes_import_without_registry() -> None:
    script = """
import sys

from obox.contrib.analytics.apps import AnalyticsConfig
from obox.contrib.analytics.registry import dashboard_routes
from obox.contrib.auth.apps import AuthConfig
from obox.contrib.comments.apps import CommentsConfig
from obox.contrib.files.apps import FilesConfig

assert "obox.apps.registry" not in sys.modules
"""
    result = run(  # noqa: S603
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_registry_loads_without_contrib() -> None:
    script = """
import sys

from obox.apps.registry import Registry
from obox.conf import Settings

Registry(Settings(apps=[], _env_file=None))
unexpected = {name for name in sys.modules if name.split('.')[:2] == ['obox', 'contrib']}
assert not unexpected, unexpected
"""
    result = run(  # noqa: S603
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
