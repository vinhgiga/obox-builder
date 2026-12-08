import asyncio
import os
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI
from obox import Obox
from obox.conf import Settings
from obox.contrib.auth import create_user
from obox.db import Base
from obox.migrations import Migrations

from tests.test_foundation import PASSWORD


def mount_obox(obox: Obox) -> FastAPI:
    app = FastAPI()
    app.include_router(obox.router)
    return app


@asynccontextmanager
async def serve(app: FastAPI | Obox) -> AsyncIterator[str]:
    if isinstance(app, Obox):
        app = mount_obox(app)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Test server stopped before startup")
                    await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            await task


POSTGRES = os.getenv("OBOX_TEST_DATABASE_URL")


@pytest.fixture
def extra_apps() -> list[str]:
    return []


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgresql",
            marks=pytest.mark.skipif(not POSTGRES, reason="set OBOX_TEST_DATABASE_URL"),
        ),
    ]
)
async def framework(tmp_path: Path, request, extra_apps):
    url = (
        POSTGRES
        if request.param == "postgresql"
        else f"sqlite+aiosqlite:///{tmp_path / 'test.sqlite3'}"
    )
    app = Obox(
        Settings(
            apps=["obox.contrib.auth", "obox.contrib.history", "tests.fixture_app", *extra_apps],
            database_url=url,
            secure_cookies=False,
            admin_enabled=True,
            _env_file=None,
        )
    )
    await Migrations(app.registry, app.engine).upgrade("auth", "head")
    await Migrations(app.registry, app.engine).upgrade("history", "head")
    async with app.engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with app.sessions.begin() as session:
        await create_user(session, "admin", PASSWORD, superuser=True)
        await create_user(session, "reader", PASSWORD)
    try:
        yield app
    finally:
        if request.param == "postgresql":
            async with app.engine.begin() as connection:
                await connection.run_sync(Base.metadata.drop_all)
            await Migrations(app.registry, app.engine).downgrade("history", "base")
            await Migrations(app.registry, app.engine).downgrade("auth", "base")
        await app.engine.dispose()


@pytest.fixture
def framework_app(framework: Obox) -> FastAPI:
    return mount_obox(framework)
