from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from obox.apps import AppConfig
    from obox.resource import ModelResource
    from obox.schema import Schema
    from obox.views import (
        FormView,
        GridView,
        HomeView,
        Html,
        IndexView,
        ModelView,
        action,
        computed,
        slot,
    )
    from obox.web.application import Obox
    from obox.web.context import Context
    from obox.widgets import Autocomplete, Select

__all__ = [
    "AppConfig",
    "Autocomplete",
    "Context",
    "FormView",
    "GridView",
    "HomeView",
    "Html",
    "IndexView",
    "ModelResource",
    "ModelView",
    "Obox",
    "Schema",
    "Select",
    "action",
    "computed",
    "slot",
]

_EXPORT_MODULE = {
    "AppConfig": "obox.apps",
    "Context": "obox.web.context",
    "ModelResource": "obox.resource",
    "Obox": "obox.web.application",
    "Schema": "obox.schema",
    "Select": "obox.widgets",
    **dict.fromkeys(
        (
            "FormView",
            "GridView",
            "HomeView",
            "Html",
            "IndexView",
            "ModelView",
            "action",
            "computed",
            "slot",
        ),
        "obox.views",
    ),
    "Autocomplete": "obox.widgets",
}


def __getattr__(name: str) -> object:
    if name not in _EXPORT_MODULE:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(_EXPORT_MODULE[name]), name)
    globals()[name] = value
    return value
