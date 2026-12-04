"""Application discovery and the config → models → ready lifecycle."""

from __future__ import annotations

import re
from collections.abc import Sequence
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Any

from sqlalchemy import Table, inspect
from sqlalchemy.orm import Mapper

from obox.core.exceptions import AppRegistryNotReady, ImproperlyConfigured

if TYPE_CHECKING:
    from fastapi import Request

    from obox.api import CrudApi
    from obox.components.declarations import Component
    from obox.routes import Route
    from obox.runtime.context import Context
    from obox.runtime.runtime import _Runtime
    from obox.views.generic.model import ModelView


class AppConfig:
    name: str
    views: Sequence[type[ModelView] | Route] = []
    apis: Sequence[type[CrudApi]] = []
    components: Sequence[type[Component] | Component] = []

    def __init__(self, app_name: str | None = None) -> None:
        name = getattr(self, "name", None) or (app_name or "").rsplit(".", 1)[-1]
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", name):
            raise ImproperlyConfigured("AppConfig.name must be a lowercase identifier.")
        self._package = app_name or type(self).__module__.rpartition(".")[0] or name
        locations = list(dict.fromkeys(getattr(import_module(self._package), "__path__", ())))
        if len(locations) != 1:
            raise ImproperlyConfigured(
                f"Application {self._package!r} must have one package directory."
            )
        self._directory = Path(locations[0])
        self.name = name
        self._ui_prefix = f"/{name}"
        self.models: dict[str, type[Any]] = {}
        self._tables: list[Table] = []
        self.apps: Apps

    @classmethod
    def create(cls, entry: str) -> AppConfig:
        module, _, name = entry.rpartition(".")
        config = getattr(import_module(module), name, None) if module else None
        if not isinstance(config, type) or not issubclass(config, cls):
            raise ImproperlyConfigured(f"{entry!r} must identify an AppConfig class.")
        return config()

    def import_models(self) -> None:
        self.models.clear()
        self._tables.clear()
        if find_spec(self._package + ".models") is not None:
            module = import_module(self._package + ".models")
            for model in vars(module).values():
                if isinstance(model, Table):
                    self._tables.append(model)
                if (
                    isinstance(model, type)
                    and self._owns_model(model)
                    and isinstance(inspect(model, raiseerr=False), Mapper)
                ):
                    self.models[model.__name__.lower()] = model

    def _owns_model(self, model: type[Any]) -> bool:
        return model.__module__ == self._package or model.__module__.startswith(self._package + ".")

    def get_model(self, name: str) -> type[Any]:
        if not self.apps.models_ready:
            raise AppRegistryNotReady("Models aren't loaded yet.")
        return self.models[name.lower()]

    def ready(self) -> None:
        pass

    def check(self) -> None:
        pass

    async def startup(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass

    async def get_navigation(
        self, obox: _Runtime, request: Request, ctx: Context
    ) -> list[dict[str, Any]]:
        return []


class Apps:
    def __init__(self) -> None:
        self.app_configs: dict[str, AppConfig] = {}
        self.models_ready = self.ready = self.loading = False
        self._lock = RLock()

    def populate(
        self, installed_apps: Sequence[str | AppConfig], *, added: Sequence[AppConfig] = ()
    ) -> None:
        with self._lock:
            if self.ready and not added:
                return
            if self.loading:
                raise RuntimeError("populate() isn't reentrant")
            self.loading = True
            previous = self.app_configs.copy()
            try:
                entries = added if self.ready else [*installed_apps, *added]
                for entry in entries:
                    config = entry if isinstance(entry, AppConfig) else AppConfig.create(entry)
                    if config.name in self.app_configs:
                        raise ImproperlyConfigured(f"App names must be unique: {config.name}.")
                    self.app_configs[config.name] = config
                    config.apps = self
                new = [config for name, config in self.app_configs.items() if name not in previous]
                for config in new:
                    config.import_models()
                self.models_ready = True
                for config in new:
                    config.ready()
                self.ready = True
            except BaseException:
                self.app_configs = previous
                self.models_ready = self.ready
                raise
            finally:
                self.loading = False

    def get_app_configs(self) -> Sequence[AppConfig]:
        if not self.models_ready:
            raise AppRegistryNotReady("Models aren't loaded yet.")
        return tuple(self.app_configs.values())

    def get_model(self, label: str) -> type[Any]:
        app_label, model_name = label.split(".", 1)
        return self.app_configs[app_label].get_model(model_name)


apps = Apps()
