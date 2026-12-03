"""Application discovery and the config → models → ready lifecycle."""

from __future__ import annotations

import re
import unicodedata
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
    from fastapi import APIRouter, Request

    from obox.components.declarations import Component
    from obox.routes import Route
    from obox.runtime.context import Context
    from obox.runtime.runtime import _Runtime


def _app_label(name: str) -> str:
    label = name.rsplit(".", 1)[-1]
    if not re.fullmatch(r"[a-z][a-z0-9_]*", label):
        label = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode().lower()
        label = re.sub(r"[^a-z0-9_]+", "_", label).strip("_") or "app"
    return f"app_{label}" if not label[0].isalpha() or label in {"en", "vi"} else label


class AppConfig:
    name: str
    routes: Sequence[type[Any] | Route | Component | APIRouter] = ()

    def __init__(self, app_name: str | None = None) -> None:
        name = getattr(self, "name", None) or app_name
        if not isinstance(name, str) or not name:
            raise ImproperlyConfigured("AppConfig must define name.")
        self.name = name
        package, _, config_module = type(self).__module__.rpartition(".")
        if config_module == "apps" and package.rsplit(".", 1)[-1] == name:
            self._package = app_name or package
        else:
            self._package = app_name or name
        locations = list(dict.fromkeys(getattr(import_module(self._package), "__path__", ())))
        if len(locations) != 1:
            raise ImproperlyConfigured(
                f"Application {self._package!r} must have one package directory."
            )
        self._directory = Path(locations[0])
        self._label = _app_label(name)
        self._ui_prefix = f"/{self._label}"
        self.models: dict[str, type[Any]] = {}
        self._tables: list[Table] = []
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
        return config()

    def _check_options(self) -> None:
        if any(
            hasattr(self, option)
            for option in (
                "path",
                "register",
                "label",
                "verbose_name",
                "ui_prefix",
                "api_prefix",
                "tab_bar_color",
                "components",
                "routers",
                "migration_tables",
                "views",
                "apis",
            )
        ):
            raise ImproperlyConfigured("Use only AppConfig.name and AppConfig.routes.")

    def import_models(self) -> None:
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
                config._check_options()
                if config._label in self.app_configs:
                    raise ImproperlyConfigured(f"Application names aren't unique: {config.name}.")
                self.app_configs[config._label] = config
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
