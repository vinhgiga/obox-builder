from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import hmac
import os
import socket
import sys
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI, Request
from obox.contrib.webhooks import Webhooks
from obox.contrib.webhooks.cli import run
from obox.contrib.webhooks.models import Base as WebhookBase
from obox.contrib.webhooks.models import Delivery, Event, Subscription, now
from obox.contrib.webhooks.transport import destination, resolve
from obox.contrib.webhooks.worker import Worker
from obox.core.exceptions import ImproperlyConfigured, PermissionDenied
from obox.core.principal import Principal, ScopedIdentity
from obox.runtime.config import RuntimeConfig
from obox.runtime.context import Context
from obox.runtime.runtime import _Runtime
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from tests.runtime import build_runtime, runtime_lifespan


class Base(DeclarativeBase):
    pass


class Record(Base):
    __tablename__ = "webhook_records"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(sa.String(40), unique=True)


STAFF = Principal(id=1, is_authenticated=True, is_superuser=True)
OTHER = Principal(id=2, is_authenticated=True, is_superuser=True)


class Policy:
    hide_identity = False

    def scope(self, action: str, ctx: Context) -> Any:
        return Record.name != "hidden" if action == "retrieve" else sa.true()

    async def allow(self, action: str, ctx: Context, *, obj: Any = None) -> bool:
        return (obj is None or obj.name != "denied") and ctx.principal.has_perm("tests.view_record")

    def read_fields(self, ctx: Context, *, obj: Any = None) -> frozenset[str] | None:
        return frozenset({"name"}) if self.hide_identity else None


@asynccontextmanager
async def application(
    path: Path, **options: Any
) -> AsyncIterator[tuple[_Runtime, httpx.AsyncClient, Webhooks, Policy]]:
    engine = create_async_engine(
        os.getenv("OBOX_TEST_DATABASE_URL", f"sqlite+aiosqlite:///{path / 'webhooks.sqlite3'}")
    )
    namespace = "webhooks_" + uuid4().hex if engine.dialect.name == "postgresql" else None
    if namespace:
        async with engine.begin() as conn:
            await conn.execute(sa.schema.CreateSchema(namespace))
        engine = engine.execution_options(schema_translate_map={None: namespace})
    async with engine.begin() as conn:
        for metadata in (Base.metadata, WebhookBase.metadata):
            await conn.run_sync(metadata.create_all)

    def principal(request: Request) -> Any:
        actor = request.headers.get("actor", "1")
        if actor == "anonymous":
            return Principal()
        if actor == "bearer":
            return ScopedIdentity(STAFF, frozenset({"admin.records.retrieve"}))
        return OTHER if actor == "2" else STAFF

    async def current(owner: str, ctx: Context) -> Any:
        return app.app.state.identities.get(owner)

    plugin = Webhooks(
        models=(Record,),
        signing_keys={"primary": b"k" * 32},
        active_key="primary",
        resolve_principal=current,
        allowed_hosts=("receiver.example",),
        **options,
    )
    policy = Policy()
    try:
        app = build_runtime(
            FastAPI(),
            settings=RuntimeConfig(
                session_factory=async_sessionmaker(engine, expire_on_commit=False),
                principal_dependency=principal,
                secret_key="x" * 32,
            ),
            features=[plugin],
        )
        app.app.state.identities = {"1": STAFF, "2": OTHER}

        def queryset(model: Any, ctx: Context) -> Any:
            return sa.select(model).where(policy.scope("retrieve", ctx))

        async def allowed(model: Any, ctx: Context, obj: Any = None) -> bool:
            return not policy.hide_identity and await policy.allow("retrieve", ctx, obj=obj)

        from fastapi import APIRouter, Depends
        from obox.web.routes import ApiRoute

        router = APIRouter(prefix="/api/admin/records", route_class=ApiRoute)
        dependency = Depends(app.context_dependency("api"))

        async def create_record(data: Any, ctx: Context) -> Record:
            if data["name"] == "reject":
                raise PermissionDenied("Rejected by host validation.")
            obj = Record(name=data["name"])
            ctx.session.add(obj)
            await ctx.session.flush()
            await plugin.record("create", obj, ctx)
            return obj

        @router.post("", status_code=201)
        async def create(data: dict[str, Any], ctx: Context = dependency) -> Any:
            obj = await create_record(data, ctx)
            return {"id": str(obj.id), "name": obj.name}

        @router.patch("/{id}")
        async def update(id: int, data: dict[str, Any], ctx: Context = dependency) -> Any:
            obj = await ctx.session.get(Record, id)
            assert obj is not None
            obj.name = data["name"]
            await ctx.session.flush()
            await plugin.record("update", obj, ctx)
            return {"id": str(obj.id), "name": obj.name}

        @router.delete("/{id}", status_code=204, response_model=None)
        async def delete(id: int, ctx: Context = dependency) -> Any:
            from fastapi import Response

            await ctx.session.delete(await ctx.session.get(Record, id))
            return Response(status_code=204)

        @router.post(":batchWrite")
        async def batch(data: dict[str, Any], ctx: Context = dependency) -> Any:
            for operation in data["operations"]:
                await create_record(operation["data"], ctx)
            return {}

        app.app.include_router(router)
        with (
            patch.object(plugin, "get_queryset", queryset),
            patch.object(plugin, "has_permission", allowed),
        ):
            async with (
                runtime_lifespan(app.app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app.app), base_url="http://test"
                ) as client,
            ):
                yield (app, client, plugin, policy)
    finally:
        if namespace:
            async with engine.begin() as conn:
                await conn.execute(sa.schema.DropSchema(namespace, cascade=True))
        await engine.dispose()


async def subscribe(client: httpx.AsyncClient, **kwargs: Any) -> httpx.Response:
    return await client.post(
        "/v0/webhooks",
        json={"resource": "tests.record", "url": "https://receiver.example/events", **kwargs},
    )


def mock_receiver_dns(monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    getaddrinfo = socket.getaddrinfo

    def lookup(host: str, port: int, *args: Any, **kwargs: Any) -> Any:
        if host == "receiver.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]
        return getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", lookup)


@pytest.fixture
def public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_receiver_dns(monkeypatch, "93.184.216.34")


def test_subscription_ownership_secrets_expiry_filters_and_deletion(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with application(tmp_path, max_subscriptions=1) as (app, client, plugin, _):
            result = await subscribe(client, actions=["create"])
            assert result.status_code == 201, result.text
            sub = result.json()
            path = f"/v0/webhooks/{sub['id']}"
            assert sub["secret"].startswith("whsec_")
            assert (await subscribe(client)).status_code == 409
            listed = await client.get("/v0/webhooks")
            assert listed.headers["cache-control"] == "private, no-store"
            assert len(listed.json()["items"]) == 1
            assert set(listed.json()["items"][0]) == {
                "id",
                "resource",
                "url",
                "actions",
                "enabled",
                "createdAt",
                "expiresAt",
            }
            cases: list[tuple[str, str, dict[str, Any]]] = [
                ("DELETE", "", {}),
                ("PATCH", "", {"json": {"enabled": False}}),
                ("POST", ":refresh", {}),
                ("GET", "/deliveries", {}),
            ]
            for method, suffix, kwargs in cases:
                assert (
                    await client.request(method, path + suffix, headers={"actor": "2"}, **kwargs)
                ).status_code == 404
            assert (await client.get("/v0/webhooks", headers={"actor": "2"})).json() == {
                "items": []
            }
            assert (await client.patch(path, json={"enabled": False})).status_code == 200
            await client.post("/api/admin/records", json={"name": "disabled"})
            assert (await client.get(path + "/deliveries")).json()["items"] == []
            assert (await client.patch(path, json={"enabled": True})).status_code == 200
            async with app.uow(principal=STAFF) as ctx:
                await ctx.session.execute(
                    sa.update(Subscription).values(expires_at=now() - timedelta(seconds=1))
                )
            await client.post("/api/admin/records", json={"name": "expired"})
            assert (await client.post(path + ":refresh")).status_code == 200
            created = await client.post("/api/admin/records", json={"name": "visible"})
            await client.patch(
                f"/api/admin/records/{created.json()['id']}", json={"name": "updated"}
            )
            page = (await client.get(path + "/deliveries")).json()
            assert len(page["items"]) == 1
            assert page["items"][0]["event"]["action"] == "create"
            assert (await client.delete(path)).status_code == 204
            assert (await client.get("/v0/webhooks")).json() == {"items": []}
            assert (await subscribe(client)).status_code == 201
            assert plugin.secret(await _subscription(app, sub["id"])) == base64.b64decode(
                sub["secret"][6:]
            )

    asyncio.run(scenario())


async def _subscription(app: _Runtime, id: str) -> Subscription:
    async with app.uow(principal=STAFF) as ctx:
        row = await ctx.session.get(Subscription, UUID(id))
        assert row is not None
        return row


def test_atomic_outbox_polling_and_no_delete_events(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with application(tmp_path) as (app, client, _, _):
            sub = (await subscribe(client)).json()
            url = f"/v0/webhooks/{sub['id']}/deliveries"
            failed = await client.post(
                "/api/admin/records:batchWrite",
                json={
                    "operations": [
                        {"op": "create", "data": {"name": "rolled-back"}},
                        {"op": "create", "data": {"name": "reject"}},
                    ]
                },
            )
            assert failed.status_code == 403
            assert (await client.get(url)).json()["items"] == []
            async with app.uow(principal=STAFF) as ctx:
                assert await ctx.session.scalar(sa.select(sa.func.count()).select_from(Event)) == 0
            created = await client.post("/api/admin/records", json={"name": "one"})
            assert created.status_code == 201, created.text
            path = f"/api/admin/records/{created.json()['id']}"
            assert (await client.patch(path, json={"name": "two"})).status_code == 200
            first = (await client.get(url, params={"limit": 1})).json()
            assert first["hasMore"] is True
            event = first["items"][0]["event"]
            assert set(event) == {
                "id",
                "version",
                "type",
                "resource",
                "action",
                "recordId",
                "occurredAt",
            }
            assert event["type"] == "record.created"
            second = (await client.get(url, params={"cursor": first["nextCursor"]})).json()
            assert second["hasMore"] is False
            assert second["items"][0]["event"]["type"] == "record.updated"
            assert second["nextCursor"] > first["nextCursor"]
            assert (await client.delete(path)).status_code == 204
            assert (await client.get(url)).json()["items"] == []
            async with app.uow(principal=STAFF) as ctx:
                assert await ctx.session.scalar(sa.select(sa.func.count()).select_from(Event)) == 2

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "body",
    [
        {"url": "http://receiver.example/events"},
        {"url": "https://other.example/events"},
        {"url": "https://user:password@receiver.example/events"},
        {"url": "https://receiver.example:8443/events"},
        {"actions": ["delete"]},
        {"actions": ["create", "create"]},
        {"actions": []},
        {"resource": "unknown"},
    ],
)
def test_subscription_input_validation(tmp_path: Path, body: dict[str, Any]) -> None:

    async def scenario() -> None:
        async with application(tmp_path) as (_, client, _, _):
            result = await subscribe(client, **body)
            assert result.status_code == (404 if body.get("resource") == "unknown" else 422), (
                result.text
            )

    asyncio.run(scenario())


def test_subscription_authentication_csrf_and_no_token_delegation(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with application(tmp_path) as (_, client, _, _):
            for actor, status in [("anonymous", 401), ("bearer", 403)]:
                result = await client.post(
                    "/v0/webhooks",
                    headers={"actor": actor},
                    json={"resource": "tests.record", "url": "https://receiver.example/events"},
                )
                assert result.status_code == status, result.text
            client.cookies.set("session", "invalid")
            assert (await subscribe(client)).status_code == 403

    asyncio.run(scenario())


@pytest.mark.usefixtures("public_dns")
def test_delivery_signature_retry_and_pinned_destination(tmp_path: Path) -> None:

    async def scenario() -> None:
        requests: list[httpx.Request] = []
        committed_owners: list[str] = []

        def receive(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(503 if len(requests) == 1 else 204)

        async with application(tmp_path) as (app, client, plugin, _):
            sub = (await subscribe(client)).json()
            await client.post("/api/admin/records", json={"name": "private body"})
            resolve_principal = plugin.resolve_principal

            async def resolve_after_commit(owner: str, ctx: Context) -> Any:
                ctx.on_commit(committed_owners.append, owner)
                return await resolve_principal(owner, ctx)

            plugin.resolve_principal = resolve_after_commit
            worker = Worker(plugin, transport=httpx.MockTransport(receive))
            assert await worker.run_once()
            url = f"/v0/webhooks/{sub['id']}/deliveries"
            pending = (await client.get(url)).json()["items"][0]
            assert pending["status"] == "retry"
            async with app.uow(principal=STAFF) as ctx:
                await ctx.session.execute(
                    sa.update(Delivery).values(due_at=now() - timedelta(seconds=1))
                )
            assert await worker.run_once()
            assert not await worker.run_once()
            done = (await client.get(url)).json()["items"][0]
            assert done["status"] == "delivered"
            assert done["attempts"] == 2
            assert committed_owners == ["1", "1"]
            for request in requests:
                assert request.url.host == "93.184.216.34"
                assert request.headers["host"] == "receiver.example"
                assert request.extensions["sni_hostname"] == "receiver.example"
                assert b"private body" not in request.content
                signed = (
                    f"{request.headers['webhook-id']}.{request.headers['webhook-timestamp']}.".encode()
                    + request.content
                )
                expected = hmac.digest(base64.b64decode(sub["secret"][6:]), signed, hashlib.sha256)
                assert (
                    request.headers["webhook-signature"]
                    == "v1," + base64.b64encode(expected).decode()
                )
            assert requests[0].headers["webhook-id"] == requests[1].headers["webhook-id"]
            assert requests[0].content == requests[1].content

    asyncio.run(scenario())


@pytest.mark.parametrize("revocation", ["identity", "scope", "object", "fields", "disabled"])
@pytest.mark.usefixtures("public_dns")
def test_worker_and_polling_recheck_current_access(tmp_path: Path, revocation: str) -> None:

    async def scenario() -> None:
        sent: list[httpx.Request] = []
        async with application(tmp_path) as (app, client, plugin, policy):
            assert (await subscribe(client)).status_code == 201
            row = await client.post("/api/admin/records", json={"name": "one"})
            async with app.uow(principal=STAFF) as ctx:
                if revocation == "identity":
                    app.app.state.identities.clear()
                elif revocation in {"scope", "object"}:
                    await ctx.session.execute(
                        sa.update(Record).values(
                            name="hidden" if revocation == "scope" else "denied"
                        )
                    )
                elif revocation == "fields":
                    policy.hide_identity = True
                else:
                    await ctx.session.execute(sa.update(Subscription).values(enabled=False))

            def receive(request: httpx.Request) -> httpx.Response:
                sent.append(request)
                return httpx.Response(200)

            assert await Worker(plugin, transport=httpx.MockTransport(receive)).run_once()
            assert sent == []
            async with app.uow(principal=STAFF) as ctx:
                delivery = (await ctx.session.scalars(sa.select(Delivery))).one()
                assert delivery.status == "skipped"
            assert row.status_code == 201

    asyncio.run(scenario())


@pytest.mark.parametrize("code", [301, 400, 408, 429, 500])
@pytest.mark.usefixtures("public_dns")
def test_terminal_delivery_errors_and_attempt_limits(tmp_path: Path, code: int) -> None:

    async def scenario() -> None:
        async with application(tmp_path, max_attempts=1) as (app, client, plugin, _):
            await subscribe(client)
            await client.post("/api/admin/records", json={"name": "one"})
            requests = []

            def receive(request: httpx.Request) -> httpx.Response:
                requests.append(request)
                return httpx.Response(code, headers={"location": "https://127.0.0.1/"})

            worker = Worker(plugin, transport=httpx.MockTransport(receive))
            assert await worker.run_once()
            assert not await worker.run_once()
            assert len(requests) == 1
            async with app.uow(principal=STAFF) as ctx:
                delivery = (await ctx.session.scalars(sa.select(Delivery))).one()
                assert delivery.status == "failed"
                assert delivery.last_status == code

    asyncio.run(scenario())


def test_competing_workers_and_expired_lease_recovery(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with application(tmp_path) as (app, client, plugin, _):
            await subscribe(client)
            await client.post("/api/admin/records", json={"name": "one"})
            worker = Worker(plugin)
            claims = await asyncio.gather(worker.claim(), worker.claim())
            claimed = [claim for claim in claims if claim is not None]
            assert len(claimed) == 1
            old = claimed[0]
            async with app.uow(principal=STAFF) as ctx:
                await ctx.session.execute(
                    sa.update(Delivery).values(locked_until=now() - timedelta(seconds=1))
                )
            replacement = await worker.claim()
            assert replacement is not None
            assert replacement.id == old.id
            assert replacement.lock_token != old.lock_token
            assert replacement.attempts == 2

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "::ffff:127.0.0.1", "224.0.0.1"]
)
def test_ssrf_blocks_private_and_special_addresses(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))],
    )
    with pytest.raises(ValueError, match="public"):
        asyncio.run(resolve("https://receiver.example/events"))


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "https://user@receiver.example/",
        "https://receiver.example/#fragment",
        "https://receiver.example:22/",
        "https://receiver.example\\@127.0.0.1/",
        "https://receiver.example/\nsecret",
    ],
)
def test_destination_validation(url: str) -> None:
    with pytest.raises(ValueError, match="public HTTPS"):
        destination(url)


def test_retention_and_signing_key_configuration(tmp_path: Path) -> None:
    for keys in ({}, {"key": b"short"}):
        with pytest.raises(ImproperlyConfigured):
            Webhooks(signing_keys=keys, active_key="key", resolve_principal=lambda *_: STAFF)

    async def scenario() -> None:
        async with application(tmp_path) as (app, client, plugin, _):
            await subscribe(client)
            await client.post("/api/admin/records", json={"name": "one"})
            async with app.uow(principal=STAFF) as ctx:
                await ctx.session.execute(
                    sa.update(Event).values(occurred_at=now() - timedelta(days=8))
                )
                assert await plugin.prune(ctx) == 1
            async with app.uow(principal=STAFF) as ctx:
                assert (
                    await ctx.session.scalar(sa.select(sa.func.count()).select_from(Delivery)) == 0
                )

    asyncio.run(scenario())


def test_concurrent_subscription_limits_and_fanout_cursors(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with application(tmp_path, max_subscriptions=1) as (_, client, _, _):
            responses = await asyncio.gather(subscribe(client), subscribe(client))
            assert sorted(response.status_code for response in responses) == [201, 409]
            subscription = next(
                response.json() for response in responses if response.status_code == 201
            )
            rows = await asyncio.gather(
                *(client.post("/api/admin/records", json={"name": name}) for name in ("one", "two"))
            )
            assert [row.status_code for row in rows] == [201, 201]
            url = f"/v0/webhooks/{subscription['id']}/deliveries"
            first = (await client.get(url, params={"limit": 1})).json()
            second = (await client.get(url, params={"cursor": first["nextCursor"]})).json()
            assert first["items"][0]["sequence"] == 1
            assert second["items"][0]["sequence"] == 2

    asyncio.run(scenario())


def test_lost_lease_cannot_overwrite_replacement_completion(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with application(tmp_path) as (app, client, plugin, _):
            await subscribe(client)
            await client.post("/api/admin/records", json={"name": "one"})
            started, finish = (asyncio.Event(), asyncio.Event())

            class Delayed(Worker):
                async def deliver(self, delivery: Delivery) -> tuple[str, int | None, str | None]:
                    started.set()
                    await finish.wait()
                    return ("failed", 400, "old_attempt")

            class Replacement(Worker):
                async def deliver(self, delivery: Delivery) -> tuple[str, int | None, str | None]:
                    return ("delivered", 204, None)

            running = asyncio.create_task(Delayed(plugin).run_once())
            await asyncio.wait_for(started.wait(), timeout=5)
            async with app.uow(principal=STAFF) as ctx:
                await ctx.session.execute(
                    sa.update(Delivery).values(locked_until=now() - timedelta(seconds=1))
                )
            assert await Replacement(plugin).run_once()
            finish.set()
            assert await running
            async with app.uow(principal=STAFF) as ctx:
                delivery = (await ctx.session.scalars(sa.select(Delivery))).one()
                assert delivery.status == "delivered"
                assert delivery.last_status == 204
                assert delivery.attempts == 2

    asyncio.run(scenario())


@pytest.mark.usefixtures("public_dns")
@pytest.mark.parametrize("failure", ["network", "blocked", "resolver"])
def test_external_failures_are_bounded_and_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:

    async def scenario() -> None:
        async with application(tmp_path) as (app, client, plugin, _):
            await subscribe(client)
            await client.post("/api/admin/records", json={"name": "one"})
            if failure == "blocked":
                mock_receiver_dns(monkeypatch, "127.0.0.1")
            if failure == "resolver":

                def broken(*args: Any) -> Any:
                    raise RuntimeError("sensitive identity details")

                plugin.resolve_principal = broken

            def receive(request: httpx.Request) -> httpx.Response:
                raise httpx.ConnectError("sensitive network details", request=request)

            assert await Worker(plugin, transport=httpx.MockTransport(receive)).run_once()
            async with app.uow(principal=STAFF) as ctx:
                delivery = (await ctx.session.scalars(sa.select(Delivery))).one()
                assert delivery.status == ("failed" if failure == "blocked" else "retry")
                assert delivery.last_error in {"destination_blocked", "delivery_error"}

    asyncio.run(scenario())


def test_abandoned_final_attempt_is_terminal_and_stop_is_respected(tmp_path: Path) -> None:

    async def scenario() -> None:
        async with application(tmp_path, max_attempts=1) as (app, client, plugin, _):
            await subscribe(client)
            await client.post("/api/admin/records", json={"name": "one"})
            worker = Worker(plugin)
            assert await worker.claim() is not None
            async with app.uow(principal=STAFF) as ctx:
                await ctx.session.execute(
                    sa.update(Delivery).values(locked_until=now() - timedelta(seconds=1))
                )
            assert not await worker.run_once()
            stop = asyncio.Event()
            stop.set()
            await worker.run(stop)
            async with app.uow(principal=STAFF) as ctx:
                delivery = (await ctx.session.scalars(sa.select(Delivery))).one()
                assert delivery.status == "failed"
                assert delivery.last_error == "attempts_exhausted"

    asyncio.run(scenario())


def test_worker_cli_loads_factory_and_prunes_with_host_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    async def scenario() -> None:
        async with application(tmp_path) as (app, client, _, _):
            await subscribe(client)
            await client.post("/api/admin/records", json={"name": "one"})
            async with app.uow(principal=STAFF) as ctx:
                await ctx.session.execute(
                    sa.update(Event).values(occurred_at=now() - timedelta(days=8))
                )
            module = ModuleType("_obox_webhook_cli_test")
            lifespans: list[str] = []

            @asynccontextmanager
            async def lifespan(host: FastAPI) -> AsyncIterator[None]:
                async with AsyncExitStack() as stack:
                    await host.state.obox.startup(stack)
                    lifespans.append("start")
                    yield
                lifespans.append("shutdown")

            def factory() -> Any:
                plugin = Webhooks(
                    signing_keys={"v1": b"k" * 32},
                    active_key="v1",
                    resolve_principal=lambda *_: STAFF,
                )
                obox = build_runtime(
                    FastAPI(lifespan=lifespan),
                    settings=RuntimeConfig(
                        session_factory=app.session_factory,
                        secret_key="x" * 32,
                        principal_dependency=lambda: STAFF,
                    ),
                    features=[plugin],
                )
                return obox.app

            vars(module)["factory"] = factory
            monkeypatch.setitem(sys.modules, module.__name__, module)
            for action in ("prune", "worker"):
                await run(
                    argparse.Namespace(
                        app=module.__name__ + ":factory", factory=True, action=action, once=True
                    )
                )
            assert lifespans == ["start", "shutdown"] * 2
            async with app.uow(principal=STAFF) as ctx:
                assert await ctx.session.scalar(sa.select(sa.func.count()).select_from(Event)) == 0

    asyncio.run(scenario())
