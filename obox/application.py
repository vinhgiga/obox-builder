"""Explicit FastAPI integration and lifecycle."""

from contextlib import AsyncExitStack
from typing import TYPE_CHECKING

from fastapi import FastAPI

from obox.apps import AppConfig, apps
from obox.conf import settings
from obox.core.exceptions import ImproperlyConfigured
from obox.db.engine import close_engines

if TYPE_CHECKING:
    from obox.runtime.runtime import _Runtime


class Obox:
    """Register Obox after host routes, and call startup and shutdown from the host lifespan."""

    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self._pending: list[AppConfig] = []
        self._runtime: _Runtime
        self._stack: AsyncExitStack | None = None

    def add_app(self, config: AppConfig) -> None:
        if hasattr(self, "_runtime"):
            raise ImproperlyConfigured("Add applications before discovery.")
        self._pending.append(config)

    def discover(self) -> None:
        from obox.runtime.runtime import _Runtime

        if not hasattr(self, "_runtime"):
            apps.populate(settings.INSTALLED_APPS, added=self._pending)
            self._pending.clear()
            self._runtime = _Runtime(self.app, app_configs=apps.get_app_configs())

    def check(self) -> None:
        self.discover()
        self._runtime.check()

    async def startup(self) -> None:
        if self._stack is not None:
            raise RuntimeError("Obox is already running.")
        async with AsyncExitStack() as stack:
            stack.push_async_callback(close_engines)
            self.discover()
            await self._runtime.startup(stack)
            self._stack = stack.pop_all()

    async def shutdown(self) -> None:
        if (stack := self._stack) is not None:
            self._stack = None
            await stack.aclose()
