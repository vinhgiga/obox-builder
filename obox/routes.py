"""Immutable declarations for HTML routes backed by class-based views."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from obox.core.exceptions import ImproperlyConfigured
from obox.core.principal import valid_permission

if TYPE_CHECKING:
    from obox.views.generic import TemplateView


@dataclass(frozen=True)
class Route:
    path: str
    view: type[TemplateView]
    permission: str | None = None
    menu: bool = True

    def __post_init__(self) -> None:
        if (
            not isinstance(self.path, str)
            or not self.path.startswith("/")
            or self.path.endswith("/")
            or any(char in self.path for char in "{}?#\\")
            or any(part in {"", ".", ".."} for part in self.path[1:].split("/"))
        ):
            raise ImproperlyConfigured("Route paths must be static absolute URL paths.")
        if self.permission is not None and (
            not isinstance(self.permission, str) or not valid_permission(self.permission)
        ):
            raise ImproperlyConfigured("Route permissions require a qualified permission name.")
        from obox.views.generic import TemplateView

        if not isinstance(self.view, type) or not issubclass(self.view, TemplateView):
            raise ImproperlyConfigured("Route views must inherit TemplateView.")

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1].replace("-", "_")

    def route_name(self, app_label: str) -> str:
        return f"obox_route_{app_label}.{self.name}"
