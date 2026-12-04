"""Build isolated runtime instances for integration tests."""

import json
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from typing import Any

import sqlalchemy as sa
from fastapi import FastAPI
from obox import Obox
from obox.api import ApiOperation, ModelApi, CrudApi
from obox.apps import AppConfig
from obox.resources import ModelResource
from obox.runtime.config import RuntimeConfig
from obox.runtime.runtime import _Runtime
from obox.views.generic import CreateView, DeleteView, DetailView, GridView, ModelView, UpdateView
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

CRUD_OPERATIONS: list[ApiOperation] = ["list", "retrieve", "create", "put", "patch", "delete"]
CRUD_VIEWS = [GridView, DetailView, CreateView, UpdateView, DeleteView]


def configured_obox(app: FastAPI, *configs: AppConfig) -> Obox:
    obox = Obox(app)
    for config in configs:
        obox.add_app(config)
    obox.check()
    return obox


@asynccontextmanager
async def runtime_lifespan(app: FastAPI) -> AsyncIterator[None]:
    async with AsyncExitStack() as stack:
        await app.state.obox.startup(stack)
        await stack.enter_async_context(app.router.lifespan_context(app))
        yield


def crud_api(
    name: str, resource: type[ModelResource[Any]], *, groups: bool = False
) -> type[ModelApi]:
    return type(
        name + "_api",
        (ModelApi,),
        {
            "name": name,
            "resource": resource,
            "operations": [*CRUD_OPERATIONS, "groups"] if groups else CRUD_OPERATIONS,
        },
    )


def model_views(name: str, resource: type[ModelResource[Any]]) -> type[ModelView]:
    return type(
        name + "_views", (ModelView,), {"name": name, "resource": resource, "views": CRUD_VIEWS}
    )


def declarations(*targets: type[CrudApi] | type[ModelView], name: str = "admin") -> AppConfig:
    config = type("Declarations", (AppConfig,), {"name": name})("tests")
    config.views = [target for target in targets if issubclass(target, ModelView)]
    config.apis = [target for target in targets if issubclass(target, CrudApi)]
    return config


def build_runtime(
    app: FastAPI,
    settings: RuntimeConfig,
    *,
    app_configs: Sequence[AppConfig] = (),
    features: Sequence[Any] = (),
    enforce_permissions: bool = False,
    check: bool = True,
) -> _Runtime:
    runtime = _Runtime(
        app,
        settings=settings,
        app_configs=app_configs,
        features=features,
        enforce_permissions=enforce_permissions,
    )
    if check:
        runtime.check()
    return runtime


def resource_for(
    model: type[Any], *, fields: Any = None, **options: Any
) -> type[ModelResource[Any]]:
    if fields is not None and fields != "__all__":
        options["fields"] = tuple(fields)
    return type(model.__name__ + "Resource", (ModelResource,), {"model": model, **options})


def collection_filter(*terms: tuple[str, str, Any]) -> str:
    return json.dumps(
        {
            "conjunction": "and",
            "children": [{"field": field, "op": op, "value": value} for field, op, value in terms],
        }
    )


def sessions_for(url: str) -> async_sessionmaker[Any]:
    return async_sessionmaker(create_async_engine(url), expire_on_commit=False)


@contextmanager
def track_checkouts(session_factory: async_sessionmaker[Any]) -> Iterator[list[None]]:
    engine = session_factory.kw["bind"].sync_engine
    checkouts: list[None] = []

    def record_checkout(*_: Any) -> None:
        checkouts.append(None)

    sa.event.listen(engine, "checkout", record_checkout)
    try:
        yield checkouts
    finally:
        sa.event.remove(engine, "checkout", record_checkout)
