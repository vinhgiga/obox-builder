from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar, cast
from uuid import uuid4

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from obox.apps import AppConfig
from obox.components.declarations import Component
from obox.components.views import ComponentView
from obox.contrib.analytics import Analytics, Bar, Pivot, Sum
from obox.core.exceptions import ImproperlyConfigured
from obox.core.principal import Principal, ScopedIdentity
from obox.db.filters import FilterGroup, FilterTerm
from obox.routes import Route
from obox.runtime.config import RuntimeConfig
from obox.runtime.context import Context
from obox.runtime.runtime import _Runtime
from obox.views.generic import TemplateView
from obox.web.identity import get_principal
from obox.web.schemas import ApiRequest, ApiResponse
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from tests.runtime import build_runtime, runtime_lifespan, sessions_for, track_checkouts


class Base(DeclarativeBase):
    pass


class Record(Base):
    __tablename__ = "component_record"
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int]
    region_name: Mapped[str]
    amount: Mapped[Decimal] = mapped_column(sa.Numeric(20, 2))


FIELDS = ["id", "region_name", "amount"]


class Selection:
    source: type[Any] | None = Record
    fields: Sequence[str] = FIELDS

    def get_queryset(self, ctx: Context) -> Any:
        return sa.select(Record).where(Record.tenant_id == ctx.principal.id)


class Totals(Selection, Bar):
    name = "totals"
    x = "region_name"
    y = Sum("amount")
    drill = True


class Matrix(Selection, Pivot):
    name = "matrix"
    rows = "region_name"
    values = [Sum("amount")]
    drill = True


class ProtectedTotals(Totals):
    name = "protected"
    permission = "metrics.analytics.inspect"


ACTOR = Principal(
    id=1,
    is_authenticated=True,
    permissions=frozenset({"tests.view_record", "metrics.components.access"}),
)
ROOT = "/v0/metrics/components"


class MetricsConfig(AppConfig):
    name = "metrics"


@asynccontextmanager
async def runtime(
    tmp_path: Path,
    *,
    components: Sequence[Any] = (Totals, Matrix),
    routes: Sequence[Route] = (),
    actor: Any = ACTOR,
) -> AsyncIterator[tuple[_Runtime, httpx.AsyncClient]]:

    config = MetricsConfig("obox")
    config.views = routes
    config.components = components
    engine = create_async_engine(os.getenv("OBOX_TEST_DATABASE_URL", "sqlite+aiosqlite://"))
    namespace = "component_" + uuid4().hex if engine.dialect.name == "postgresql" else None
    if namespace:
        async with engine.begin() as conn:
            await conn.execute(sa.schema.CreateSchema(namespace))
        engine = engine.execution_options(schema_translate_map={None: namespace})
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine).begin() as session:
        session.add_all(
            [
                Record(id=1, tenant_id=1, region_name="East", amount=Decimal("10.01")),
                Record(id=2, tenant_id=1, region_name="West", amount=Decimal("20.02")),
                Record(id=3, tenant_id=2, region_name="SECRET", amount=Decimal("999")),
            ]
        )
    obox = build_runtime(
        FastAPI(),
        settings=RuntimeConfig(
            session_factory=async_sessionmaker(engine, expire_on_commit=False),
            principal_dependency=lambda: actor,
            secret_key="a" * 32,
            template_dirs=[tmp_path],
        ),
        app_configs=[config],
        features=[Analytics()],
    )
    try:
        async with (
            runtime_lifespan(obox.app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=obox.app), base_url="http://test"
            ) as client,
        ):
            yield (obox, client)
    finally:
        if namespace:
            async with engine.begin() as conn:
                await conn.execute(sa.schema.DropSchema(namespace, cascade=True))
        await engine.dispose()


def region_filter(region: str) -> dict[str, Any]:
    return FilterGroup(children=(FilterTerm("region_name", "is", region),)).to_dict()


def test_headless_api_and_python_service_with_crud_disabled(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with runtime(tmp_path) as (obox, client):
            assert not obox.routes
            assert not any(
                getattr(route, "name", None) == "obox_analytics_static" for route in obox.app.routes
            )
            assert (await client.get("/v0/metrics/records")).status_code == 404
            response = await client.post(ROOT + "/totals:query", json={})
            assert response.status_code == 200, response.text
            payload = response.json()
            assert "config" not in payload
            assert "SECRET" not in response.text
            assert [point["y"] for point in payload["series"][0]["points"]] == ["10.01", "20.02"]
            selected = await client.post(
                ROOT + "/totals:records",
                json={"selector": payload["series"][0]["points"][0]["selector"]},
            )
            assert selected.status_code == 200, selected.text
            assert selected.json()["records"] == [
                {"id": "1", "regionName": "East", "amount": "10.01"}
            ]
            filtered = await client.post(
                ROOT + "/matrix:query", json={"filter": region_filter("East")}
            )
            assert filtered.json()["total"] == ["10.01"]
            description = await client.get(ROOT + "/totals:describe")
            assert description.json()["capabilities"] == ["query", "records", "view"]
            schema = obox.app.openapi()
            assert schema["paths"][ROOT + "/totals:query"]["post"]["requestBody"]
            assert (await client.head(ROOT + "/totals:describe")).content == b""
            assert (await client.options(ROOT + "/totals:query")).headers[
                "allow"
            ] == "OPTIONS, POST"
            async with obox.uow(principal=ACTOR) as ctx:
                data = await obox.component("matrix", app_label="metrics").query(ctx=ctx)
                assert data.total == ["30.03"]
            with pytest.raises(ImproperlyConfigured, match="active"):
                await obox.component("matrix", app_label="metrics").query(ctx=ctx)
            with pytest.raises(TypeError):
                cast(dict[tuple[str, str], Any], obox.components)["other", "totals"] = (
                    obox.component("totals", app_label="metrics")
                )

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("actor", "status"),
    [
        (Principal(), 401),
        (replace(ACTOR, is_active=False), 401),
        (replace(ACTOR, permissions=frozenset()), 403),
        (ScopedIdentity(ACTOR, frozenset()), 403),
        (ScopedIdentity(ACTOR, frozenset({"tests.view_record"})), 200),
    ],
)
def test_component_permissions_and_token_scopes(tmp_path: Path, actor: Any, status: int) -> None:

    async def scenario() -> None:
        async with runtime(tmp_path, actor=actor) as (_, client):
            response = await client.post(ROOT + "/matrix:query", json={})
            assert response.status_code == status, response.text
            assert response.headers["cache-control"] == "private, no-store"

    asyncio.run(scenario())


def test_component_and_records_permissions_and_field_projection(tmp_path: Path) -> None:

    async def scenario() -> None:
        protected = Totals(
            permission="metrics.analytics.view", records_permission="metrics.analytics.inspect"
        )
        async with runtime(tmp_path, components=[protected]) as (obox, client):
            assert (await client.post(ROOT + "/totals:query", json={})).status_code == 403
            actor = replace(ACTOR, permissions=ACTOR.permissions | {"metrics.analytics.view"})
            obox.app.dependency_overrides[get_principal] = lambda: actor
            obox.app.dependency_overrides[get_principal] = lambda: actor
            description = (await client.get(ROOT + "/totals:describe")).json()
            assert "records" not in description["capabilities"]
            assert description["presentation"]["drill"] is False
            result = await client.post(ROOT + "/totals:query", json={})
            token = result.json()["series"][0]["points"][0]["selector"]
            assert (
                await client.post(ROOT + "/totals:records", json={"selector": token})
            ).status_code == 403
            actor = replace(actor, permissions=actor.permissions | {"metrics.analytics.inspect"})
            assert (
                await client.post(ROOT + "/totals:records", json={"selector": token})
            ).status_code == 200
            assert "metrics.analytics.inspect" in obox.permissions

    asyncio.run(scenario())


def test_template_components_use_explicit_names_and_filters(tmp_path: Path) -> None:
    template_dir = tmp_path / "metrics"
    template_dir.mkdir()
    (template_dir / "report.html").write_text("{{ components.matrix }}{{ components.east }}")

    class Report(ComponentView):
        template_name = "metrics/report.html"
        component_names = ["matrix", "east"]

    route = Route("/report", Report, permission="metrics.pages.report")

    async def scenario() -> None:
        east = Matrix(name="east", filters={"region_name": "East"})
        async with runtime(tmp_path, components=[Matrix, east], routes=[route]) as (obox, client):
            local = "/metrics/_components/"
            assert (await client.get("/metrics/report")).status_code == 403
            actor = replace(ACTOR, permissions=ACTOR.permissions | {"metrics.pages.report"})
            obox.app.dependency_overrides[get_principal] = lambda: actor
            html = await client.get("/vi/metrics/report")
            assert html.status_code == 200, html.text
            assert "/vi" + local + "east/data" in html.text
            assert (await client.get(local + "matrix/data")).json()["total"] == ["30.03"]
            assert (await client.get(local + "east/data")).json()["total"] == ["10.01"]
            narrowed = await client.get(
                local + "east/data", params={"east.filter.region_name": "West"}
            )
            assert narrowed.json()["records"] == 0
            records = await client.get(local + "east/records", params={"row": '"West"'})
            assert "20.02" not in records.text
            assert "SECRET" not in records.text
            assert set(obox.components) == {("metrics", "matrix"), ("metrics", "east")}
            assert Matrix.filters == FilterGroup()

    asyncio.run(scenario())


def test_chart_selections_are_bound_to_identity_filters_and_actor(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with runtime(tmp_path, components=[Totals, Totals(name="other")]) as (obox, client):
            response = await client.post(
                ROOT + "/totals:query", json={"filter": region_filter("East")}
            )
            token = response.json()["series"][0]["points"][0]["selector"]
            for name, predicate in (("other", region_filter("East")), ("totals", None)):
                assert (
                    await client.post(
                        ROOT + f"/{name}:records", json={"selector": token, "filter": predicate}
                    )
                ).status_code == 422
            obox.app.dependency_overrides[get_principal] = lambda: replace(ACTOR, id=2)
            assert (
                await client.post(
                    ROOT + "/totals:records",
                    json={"selector": token, "filter": region_filter("East")},
                )
            ).status_code == 422

    asyncio.run(scenario())


class EchoInput(ApiRequest):
    display_name: str


class EchoOutput(ApiResponse):
    display_name: str
    count: int


class Echo(Component):
    name = "echo"
    query_model = EchoInput
    result_model = EchoOutput
    state: ClassVar[list[str]] = []

    def get_data(self, query: EchoInput, ctx: Context) -> Any:
        self.state.append(query.display_name)
        return EchoOutput(display_name=query.display_name, count=len(self.state))


class AsyncEcho(Echo):
    name = "asyncEcho"

    async def get_data(self, query: EchoInput, ctx: Context) -> Any:
        return super().get_data(query, ctx)


def test_custom_api_schemas_hooks_and_request_isolation(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with runtime(tmp_path, components=[Echo, AsyncEcho]) as (obox, client):
            for name in ("echo", "asyncEcho", "echo"):
                response = await client.post(ROOT + f"/{name}:query", json={"displayName": "hello"})
                assert response.status_code == 200, response.text
                assert response.json() == {"displayName": "hello", "count": 1}
            assert Echo.state == []
            for payload in ({}, {"display_name": "wrong"}, {"displayName": "ok", "other": True}):
                assert (await client.post(ROOT + "/echo:query", json=payload)).status_code == 422
            description = (await client.get(ROOT + "/echo:describe")).json()
            assert "displayName" in description["querySchema"]["properties"]
            assert description["capabilities"] == ["query"]
            paths = obox.app.openapi()["paths"]
            assert ROOT + "/echo:records" not in paths
            assert paths[ROOT + "/echo:query"]["post"]["responses"]["200"]["content"][
                "application/json"
            ]["schema"]["$ref"].endswith("EchoOutput")

    asyncio.run(scenario())


def test_template_components_are_escaped_and_isolated(tmp_path: Path) -> None:
    (tmp_path / "note.html").write_text("{{ value }}:{{ count }}")
    (tmp_path / "notes.html").write_text("{% include 'placement.html' %}{{ components.note }}")
    (tmp_path / "placement.html").write_text("{{ components.note }}")

    class Note(Component):
        name = "note"
        template = "note.html"
        state: ClassVar[list[str]] = []

        async def get_context(self, ctx: Context) -> dict[str, Any]:
            self.state.append("one")
            return {"value": "<img src=x>", "count": len(self.state)}

    class Notes(ComponentView):
        template_name = "notes.html"
        component_names = ["note"]

    class Plain(TemplateView):
        template_name = "plain.html"

    (tmp_path / "plain.html").write_text("{{ components is defined }}")

    async def scenario() -> None:
        routes = [Route("/notes", Notes), Route("/plain", Plain)]
        async with runtime(tmp_path, components=[Note], routes=routes) as (_, client):
            assert (await client.get("/metrics/plain")).text == "False"
            for _ in range(2):
                response = await client.get("/metrics/notes")
                assert response.status_code == 200
                assert response.text == "&lt;img src=x&gt;:1" * 2
            assert Note.state == []

    asyncio.run(scenario())


def test_template_component_data_requires_each_permission_layer(tmp_path: Path) -> None:
    (tmp_path / "report.html").write_text("{{ components.protected }}")

    class Report(ComponentView):
        template_name = "report.html"
        component_names = ["protected"]

    route = Route("/report", Report)
    actors = (
        (Principal(), 401),
        (Principal(is_authenticated=True, permissions=frozenset({"tests.view_record"})), 403),
        (
            Principal(
                id=1,
                is_authenticated=True,
                permissions=frozenset({"tests.view_record", "metrics.components.access"}),
            ),
            403,
        ),
        (
            Principal(
                id=1,
                is_authenticated=True,
                permissions=frozenset(
                    {
                        "tests.view_record",
                        "metrics.components.access",
                        "metrics.analytics.inspect",
                    }
                ),
            ),
            200,
        ),
    )

    async def scenario() -> None:
        for actor, status in actors:
            async with runtime(
                tmp_path, components=[ProtectedTotals], routes=[route], actor=actor
            ) as (
                _,
                client,
            ):
                response = await client.get("/metrics/_components/protected/data")
                assert response.status_code == status, response.text

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("base", "message"),
    [
        (ComponentView, "Unknown component 'missing'"),
        (TemplateView, "must use ComponentView to declare component_names"),
    ],
)
def test_invalid_component_page_fails_before_database_startup(
    base: type[TemplateView], message: str
) -> None:
    config = AppConfig("obox")
    view = type("Missing", (base,), {"template_name": "page.html", "component_names": ["missing"]})
    config.views = [Route("/missing", view)]
    sessions = sessions_for("sqlite+aiosqlite://")
    with (
        track_checkouts(sessions) as checkouts,
        pytest.raises(ImproperlyConfigured, match=message),
    ):
        build_runtime(FastAPI(), RuntimeConfig(session_factory=sessions), app_configs=[config])
    assert not checkouts


@pytest.mark.parametrize(
    "component",
    [
        Bar(source=Record, fields=FIELDS, x="region_name"),
        Bar(name="invalid_name", source=Record, fields=FIELDS, x="region_name"),
        Bar(name="missingSource", x="region_name"),
        Bar(name="missingField", source=Record, fields=FIELDS, x="missing"),
        Component(name="empty"),
        Component(name="missingTemplate", template="missing.html"),
        Component(name="incomplete", query_model=EchoInput),
    ],
)
def test_invalid_components_fail_before_database_startup(
    tmp_path: Path, component: Component
) -> None:

    config = MetricsConfig("obox")
    config.components = [component]

    def build() -> None:
        session_factory = sessions_for("sqlite+aiosqlite://")
        obox = build_runtime(
            FastAPI(),
            settings=RuntimeConfig(
                session_factory=session_factory,
                principal_dependency=lambda: ACTOR,
                secret_key="a" * 32,
            ),
            app_configs=[config],
            features=[Analytics()],
        )
        with track_checkouts(session_factory) as checkouts:
            obox.check()
        assert not checkouts

    with pytest.raises(ImproperlyConfigured):
        build()


def test_constructor_overrides_snapshot_and_narrowing_hooks(tmp_path: Path) -> None:

    class Narrow(Totals):
        def get_statement(self, ctx: Context) -> Any:
            return sa.select(Record).where(Record.region_name.in_(("East", "SECRET")))

    declaration = Narrow(name="narrow", title="Narrow")

    async def scenario() -> None:
        async with runtime(tmp_path, components=[declaration]) as (obox, client):
            declaration.x = "amount"
            declaration.title = "Changed"
            response = await client.post(ROOT + "/narrow:query", json={})
            assert response.json()["categories"] == ["East"]
            description = await client.get(ROOT + "/narrow:describe")
            assert description.json()["title"] == "Narrow"
            binding = obox.component("narrow", app_label="metrics")
            definition = binding.definition
            definition.title = "Changed copy"
            assert binding.definition.title == "Narrow"
            assert (
                await client.post(ROOT + "/narrow:query", json={"filter": region_filter("SECRET")})
            ).json()["records"] == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("control", ["select", "order", "expand", "limit", "offset", "cursor"])
def test_component_queries_cannot_change_server_shape(tmp_path: Path, control: str) -> None:

    async def scenario() -> None:
        async with runtime(tmp_path) as (_, client):
            response = await client.post(ROOT + "/totals:query", json={control: "amount"})
            assert response.status_code == 422, response.text

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "predicate",
    [
        {"conjunction": [], "children": []},
        {"conjunction": "and", "children": [None]},
        {"conjunction": "and", "children": [{"field": "tenant_id", "op": "is", "value": 2}]},
    ],
)
def test_component_rejects_invalid_filter_trees(tmp_path: Path, predicate: dict[str, Any]) -> None:
    async def scenario() -> None:
        async with runtime(tmp_path) as (_, client):
            response = await client.post(ROOT + "/totals:query", json={"filter": predicate})
            assert response.status_code == 422
            assert response.headers["content-type"] == "application/problem+json"

    asyncio.run(scenario())


def test_invalid_custom_output_is_a_server_error(tmp_path: Path) -> None:

    class Invalid(Echo):
        def get_data(self, query: EchoInput, ctx: Context) -> Any:
            return {"displayName": "ok", "count": "invalid"}

    async def scenario() -> None:
        async with runtime(tmp_path, components=[Invalid]) as (_, client):
            response = await client.post(ROOT + "/echo:query", json={"displayName": "hello"})
            assert response.status_code == 500
            assert "count" not in response.json()["detail"]

    asyncio.run(scenario())


def test_filtered_chart_cannot_escape_a_limited_source(tmp_path: Path) -> None:
    class Limited(Matrix):
        def get_queryset(self, ctx: Context) -> Any:
            return super().get_queryset(ctx).order_by(Record.id).limit(1)

    async def scenario() -> None:
        async with runtime(tmp_path, components=[Limited]) as (_, client):
            result = await client.post(
                ROOT + "/matrix:query", json={"filter": region_filter("West")}
            )
            assert result.status_code == 200, result.text
            assert result.json()["records"] == 0

    asyncio.run(scenario())
