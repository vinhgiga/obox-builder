"""The FastAPI adapter; public configuration belongs to conf.settings."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI

from obox.apps import apps
from obox.conf import settings


class Obox:
    def __init__(self, app: FastAPI, *, docs_permission: str = "site.view_api_docs") -> None:
        from obox.contrib import admin
        from obox.db.engine import close_engines
        from obox.runtime.config import RuntimeConfig
        from obox.runtime.runtime import _Runtime

        apps.populate(settings.INSTALLED_APPS)
        configs = apps.get_app_configs()
        self.app = app
        self._runtime = _Runtime(
            app,
            settings=RuntimeConfig.from_settings(),
            app_configs=configs,
            admin_targets=admin.site._discover(configs),
            enforce_permissions=True,
            docs_permission=docs_permission,
        )
        lifespan = app.router.lifespan_context

        @asynccontextmanager
        async def managed(app: FastAPI) -> AsyncIterator[Any]:
            try:
                async with lifespan(app) as state:
                    yield state
            finally:
                await close_engines()

        app.router.lifespan_context = managed
