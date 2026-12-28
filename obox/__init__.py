from types import ModuleType

from .auth import LOGIN, AllOf, AnyOf, AuthBackend, PasswordError, PasswordValidator, policy
from .core import Settings, ValidationError, on, url_for
from .views import (
    AppConfig,
    CalendarEvent,
    CalendarView,
    CreateView,
    CrudView,
    DeleteView,
    DetailView,
    GridView,
    Page,
    Tab,
    UpdateView,
    ViewNode,
    route,
)

__all__ = [
    "LOGIN",
    "AllOf",
    "AnyOf",
    "AppConfig",
    "AuthBackend",
    "CalendarEvent",
    "CalendarView",
    "CreateView",
    "CrudView",
    "DeleteView",
    "DetailView",
    "GridView",
    "Page",
    "PasswordError",
    "PasswordValidator",
    "Settings",
    "Tab",
    "UpdateView",
    "ValidationError",
    "ViewNode",
    "create_app",
    "on",
    "policy",
    "route",
    "url_for",
]


def create_app(settings: Settings | ModuleType):
    from .web import create_app

    return create_app(settings)
