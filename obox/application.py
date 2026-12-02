"""The FastAPI adapter; public configuration belongs to conf.settings."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, TypeVar, Unpack

from fastapi import FastAPI

from obox.apps import apps
from obox.conf import settings

if TYPE_CHECKING:
    from obox.apps import _ResourceOptions
    from obox.resources import ModelResource

T = TypeVar("T")


class Obox:
    def __init__(self, app: FastAPI, *, docs_permission: str = "site.view_api_docs") -> None:
        from obox.db.engine import close_engines
        from obox.runtime.config import RuntimeConfig
        from obox.runtime.runtime import _Runtime

        apps.populate(settings.INSTALLED_APPS)
        self.app = app
        self._runtime = _Runtime(
            app,
            settings=RuntimeConfig.from_settings(),
            app_configs=apps.get_app_configs(),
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

    def register(
        self, target: type[T] | type[ModelResource[T]], **options: Unpack[_ResourceOptions[T]]
    ) -> None:
        from obox.runtime.registration import mount_resource

        mount_resource(self._runtime, target, **options)
