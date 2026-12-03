"""Register model routes for the default admin site."""

from __future__ import annotations

from collections.abc import Sequence
from importlib import import_module
from importlib.util import find_spec
from typing import TYPE_CHECKING, Any

from sqlalchemy import inspect
from sqlalchemy.orm import Mapper

from obox.api import ModelApi
from obox.core.exceptions import ImproperlyConfigured
from obox.resources import ModelResource
from obox.views.generic import ModelView

if TYPE_CHECKING:
    from obox.apps import AppConfig


class AdminSite:
    def __init__(self) -> None:
        self._registry: dict[type[Any], None] = {}

    def register(self, target: type[Any]) -> None:
        if not isinstance(target, type) or (
            not issubclass(target, (ModelResource, ModelView, ModelApi))
            and not isinstance(inspect(target, raiseerr=False), Mapper)
        ):
            raise ImproperlyConfigured(
                "Register a mapped SQLAlchemy model, ModelResource, ModelView or ModelApi."
            )
        if target in self._registry:
            raise ImproperlyConfigured(f"{target.__name__} is already registered with admin.site.")
        self._registry[target] = None

    def _discover(self, configs: Sequence[AppConfig]) -> tuple[type[Any], ...]:
        for config in configs:
            module = config._package + ".admin"
            if find_spec(module) is None:
                continue
            registry = self._registry.copy()
            try:
                import_module(module)
            except Exception:
                self._registry = registry
                raise
        return tuple(self._registry)


site = AdminSite()

__all__ = ["site"]
