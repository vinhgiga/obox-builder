import obox
import pytest
from checksheet import apps, views
from checksheet.models import Item
from obox.ui import Select

import settings


@pytest.mark.parametrize(
    ("problem", "expected"),
    [
        ("cycle", "a -> b -> a"),
        ("collision", "Route collision"),
        ("unknown", "Unknown field"),
        ("permission", "Invalid permission"),
    ],
)
def test_boot_rejects_bad_definitions(monkeypatch, problem, expected):
    class BadView(obox.View):
        a = Select(keys=["b"])
        b = Select(keys=[a])

    class BadGrid(obox.GridView):
        model = Item

    view = BadView if problem == "cycle" else BadGrid
    view.__module__ = views.__name__
    if problem == "unknown":
        view.fields = ["no_such_column"]
    options = (
        {"path": "/test", "name": "checksheet.bad.view", "perm": ""}
        if problem == "permission"
        else {}
    )
    monkeypatch.setattr(views, "Bad", obox.route(**options)(view), raising=False)
    with pytest.raises(ValueError, match=expected):
        obox.create_app(obox.Settings(SECRET_KEY="test", INSTALLED_APPS=settings.INSTALLED_APPS))


def test_menu_rejects_view_classes(monkeypatch):
    monkeypatch.setattr(
        apps.ChecksheetConfig,
        "menu",
        [obox.Menu("Old format")[views.ExecutionGrid]],
    )
    with pytest.raises(ValueError, match="Invalid tab route"):
        obox.create_app(obox.Settings(SECRET_KEY="test", INSTALLED_APPS=settings.INSTALLED_APPS))
