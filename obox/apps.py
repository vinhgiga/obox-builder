"""Application discovery and the config → models → ready lifecycle."""

from __future__ import annotations

import re
from collections.abc import Sequence
from importlib import import_module
from importlib.resources import files
from importlib.util import find_spec
from threading import RLock
from typing import TYPE_CHECKING, Any, ClassVar

from obox.core.exceptions import AppRegistryNotReady, ImproperlyConfigured

if TYPE_CHECKING:
    from fastapi import APIRouter, Request
    from sqlalchemy import Table

    from obox.api import ModelApi
    from obox.components.declarations import Component
    from obox.resources import ModelResource
    from obox.routes import Route
    from obox.runtime.config import RuntimeConfig
    from obox.runtime.context import Context
    from obox.runtime.runtime import _Runtime
    from obox.views.generic import (
        ModelViewSet,
    )


def validate_app_prefix(value: str | None, field: str) -> None:
    if value is not None and (
        not isinstance(value, str) or not re.fullmatch(r"(?:/[a-zA-Z0-9_-]+)+", value)
    ):
        raise ImproperlyConfigured(f"Application {field} must be an absolute URL path.")


class AppConfig:
    migration_tables: ClassVar[Sequence[Table]] = []
    views: ClassVar[Sequence[type[ModelResource[Any]] | type[ModelViewSet[Any]]]] = ()
    apis: ClassVar[Sequence[type[ModelResource[Any]] | type[ModelApi[Any]]]] = ()
    routers: Sequence[APIRouter] = ()
    components: Sequence[type[Component] | Component] = ()
    routes: Sequence[Route] = ()
    tab_bar_color = "#f3f4f6"
    ui_prefix: str | None = None
    api_prefix: str | None = None

    name: str
    path: str

    def __init__(self, app_name: str) -> None:
        self.name = app_name
        if not hasattr(self, "path"):
            locations = list(dict.fromkeys(getattr(import_module(app_name), "__path__", ())))
            if len(locations) != 1:
                raise ImproperlyConfigured(
                    f"Application {app_name!r} needs an AppConfig.path pointing to its directory."
                )
            self.path = locations[0]
        self.label = getattr(self, "label", app_name.rsplit(".", 1)[-1])
        self.verbose_name = getattr(self, "verbose_name", self.label.replace("_", " ").title())
        self.models: dict[str, type[Any]] = {}
        self.apps: Apps
        self._registered_resources: list[dict[str, str]] = []

    @classmethod
    def create(cls, entry: str) -> AppConfig:
        module, _, name = entry.rpartition(".")
        config = getattr(import_module(module), name, None) if module else None
        if not isinstance(config, type) or not issubclass(config, cls):
            raise ImproperlyConfigured(f"{entry!r} must identify an AppConfig class.")
        if not getattr(config, "name", None):
            raise ImproperlyConfigured(f"{entry!r} must define name.")
        return config(config.name)

    def import_models(self) -> None:
        if find_spec(self.name + ".models") is not None:
            import sqlalchemy as sa
            from sqlalchemy.orm import Mapper

            module = import_module(self.name + ".models")
            for model in vars(module).values():
                if not isinstance(model, type) or not model.__module__.startswith(self.name + "."):
                    continue
                if isinstance(sa.inspect(model, raiseerr=False), Mapper):
                    self.models[model.__name__.lower()] = model

    def get_model(self, name: str) -> type[Any]:
        if not self.apps.models_ready:
            raise AppRegistryNotReady("Models aren't loaded yet.")
        return self.models[name.lower()]

    def ready(self) -> None:
        pass

    def ui_path(self) -> str:
        validate_app_prefix(self.ui_prefix, "ui_prefix")
        return self.ui_prefix or f"/{self.label}"

    def api_path(self, settings: RuntimeConfig) -> str:
        return (
            self.api_prefix
            if self.api_prefix is not None
            else f"{settings.api_prefix}/{self.label}"
        )

    def has_directory(self, directory: str) -> bool:
        return files(self.name).joinpath(directory).is_dir()

    async def get_navigation(
        self, obox: _Runtime, request: Request, ctx: Context
    ) -> list[dict[str, Any]]:
        return []


class Apps:
    def __init__(self) -> None:
        self.app_configs: dict[str, AppConfig] = {}
        self.models_ready = self.ready = self.loading = False
        self._lock = RLock()

    def populate(self, installed_apps: Sequence[str | AppConfig]) -> None:
        with self._lock:
            if self.ready:
                return
            if self.loading:
                raise RuntimeError("populate() isn't reentrant")
            self.loading = True
            for entry in installed_apps:
                config = entry if isinstance(entry, AppConfig) else AppConfig.create(entry)
                if config.label in self.app_configs:
                    raise ImproperlyConfigured(f"Application labels aren't unique: {config.label}.")
                if any(item.name == config.name for item in self.app_configs.values()):
                    raise ImproperlyConfigured(f"Application names aren't unique: {config.name}.")
                self.app_configs[config.label] = config
                config.apps = self
            for config in self.app_configs.values():
                config.import_models()
            self.models_ready = True
            for config in self.app_configs.values():
                config.ready()
            self.ready = True

    def get_app_configs(self) -> Sequence[AppConfig]:
        if not self.models_ready:
            raise AppRegistryNotReady("Models aren't loaded yet.")
        return tuple(self.app_configs.values())

    def get_model(self, label: str) -> type[Any]:
        app_label, model_name = label.split(".", 1)
        return self.app_configs[app_label].get_model(model_name)


apps = Apps()
