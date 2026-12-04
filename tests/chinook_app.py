"""Host configuration for the Chinook acceptance suite."""

from __future__ import annotations

import gzip
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import httpx
import sqlalchemy as sa
from fastapi import FastAPI, Request
from markupsafe import Markup
from obox.api import ModelApi
from obox.apps import AppConfig
from obox.conf import settings
from obox.contrib.analytics import Analytics, Measure, Pivot
from obox.contrib.auth.apps import Auth
from obox.contrib.auth.models import Base as AuthBase
from obox.contrib.idempotency.models import Base as ReceiptBase
from obox.contrib.idempotency.services import Idempotency
from obox.core.exceptions import BuilderValidationError
from obox.core.pagination import Paginator
from obox.core.principal import Identity, Principal
from obox.db.filters import FilterGroup, FilterTerm
from obox.forms import Field, Form
from obox.resources import ModelResource
from obox.runtime.config import RuntimeConfig
from obox.views.generic import (
    CreateView,
    DeleteView,
    DetailView,
    GridView,
    IndexView,
    ModelView,
    UpdateView,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.chinook_models import (
    MODELS,
    Album,
    Artist,
    Base,
    Customer,
    Employee,
    Genre,
    Invoice,
    InvoiceLine,
    MediaType,
    Playlist,
    PlaylistTrack,
    Track,
)
from tests.runtime import CRUD_OPERATIONS, build_runtime, resource_for, runtime_lifespan
from tests.storage import database

FIXTURES = Path(__file__).parent / "fixtures"
API = "/v0/admin"
UI = "/admin"
ACTIONS = ["list", "read", "create", "update", "patch", "delete"]
SUPPORT = "support"
ROLES = {
    "viewer": ["list", "read"],
    "editor": ACTIONS[:-1],
    SUPPORT: ACTIONS[:-1],
}

RELATIONS: dict[type[Any], dict[str, type[Any]]] = {
    Album: {"artist_id": Artist},
    Customer: {"support_rep_id": Employee},
    Employee: {"reports_to": Employee},
    Invoice: {"customer_id": Customer},
    InvoiceLine: {"invoice_id": Invoice, "track_id": Track},
    Track: {"album_id": Album, "genre_id": Genre, "media_type_id": MediaType},
}


def alias(model: type[Any]) -> str:
    return cast(str, model.__tablename__)


def label(obj: Any) -> str:
    if isinstance(obj, Customer | Employee):
        return f"{obj.first_name} {obj.last_name}"
    return str(getattr(obj, "name", None) or getattr(obj, "title", None) or "")


class CustomerResource(ModelResource[Customer]):
    model = Customer
    search_fields = ["first_name", "last_name", "email", "company"]

    def get_queryset(self) -> Any:
        query = super().get_queryset()
        if self.principal.username == SUPPORT:
            return query.where(Customer.support_rep_id == self.principal.id)
        return query

    def get_writable_fields(self, action: Any, obj: Customer | None, actor: Identity) -> list[str]:
        return [
            name
            for name in self.writable
            if not (action == "create" and actor.username == SUPPORT and name == "support_rep_id")
        ]

    def prepare_write(self, values: dict[str, Any], obj: Any, actor: Identity) -> dict[str, Any]:
        if "email" in values:
            values["email"] = checked_email(values["email"])
        if obj is None and actor.username == SUPPORT:
            values["support_rep_id"] = actor.id
        return values


class EmployeeResource(ModelResource[Employee]):
    model = Employee

    def prepare_write(self, values: dict[str, Any], obj: Any, actor: Identity) -> dict[str, Any]:
        if values.get("email") is not None:
            values["email"] = checked_email(values["email"])
        birth = values.get("birth_date", getattr(obj, "birth_date", None))
        hire = values.get("hire_date", getattr(obj, "hire_date", None))
        if birth and hire and birth.date() >= hire.date():
            raise BuilderValidationError({"birth_date": ["Birth date must precede hire date."]})
        return values


class InvoiceResource(ModelResource[Invoice]):
    model = Invoice

    def get_writable_fields(self, action: Any, obj: Invoice | None, actor: Identity) -> list[str]:
        return [name for name in self.writable if actor.username != SUPPORT or name != "total"]


class TrackResource(ModelResource[Track]):
    model = Track

    def prepare_write(self, values: dict[str, Any], obj: Any, actor: Identity) -> dict[str, Any]:
        if "unit_price" in values and values["unit_price"] < 0:
            raise BuilderValidationError({"unit_price": ["Use a nonnegative price."]})
        return values


def checked_email(value: str) -> str:
    email = value.strip()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise BuilderValidationError({"email": ["Enter a valid email address."]})
    return email


RESOURCES = {
    model: resource_for(model, search_fields=["name"] if hasattr(model, "name") else None)
    for model in MODELS
}
RESOURCES.update(
    {
        Customer: CustomerResource,
        Employee: EmployeeResource,
        Invoice: InvoiceResource,
        Track: TrackResource,
    }
)


class EmployeeForm(Form[Any]):
    field_options = {
        name: Field(kind="date", required=False) for name in ("birth_date", "hire_date")
    }

    async def input_data(self, *, partial: bool = False) -> dict[str, Any]:
        data = await super().input_data(partial=partial)
        for name in ("birth_date", "hire_date"):
            if isinstance(data.get(name), str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", data[name]):
                data[name] += "T00:00:00Z"
        return data


class EmployeeCreate(CreateView):
    form_class = EmployeeForm


class EmployeeUpdate(UpdateView):
    form_class = EmployeeForm


class ChinookGrid(GridView):
    async def render(self, request: Request, **context: Any):
        resource = context["resource"]
        self.related: dict[str, dict[Any, Any]] = {}
        for name, model in RELATIONS.get(resource.model, {}).items():
            if self.ctx.principal.has_perm(f"admin.{alias(model)}.list"):
                target = RESOURCES[model]().bind(self.ctx.session, self.ctx.principal)
                records = (await target.list()).items
                self.related[name] = {getattr(obj, target.pk_name): obj for obj in records}
                for field in context["query"]["fields"]:
                    if field["name"] == name:
                        field["foreign_choices"] = [
                            (str(key), label(obj)) for key, obj in self.related[name].items()
                        ]
        for column in context["columns"]:
            if column["name"] == "unit_price":
                column["label"] = "Giá"
        for obj, row in zip(context["object_list"], context["rows"], strict=True):
            row["values"] = [
                self.display_value(obj, field["name"], value)
                for field, value in zip(context["columns"], row["values"], strict=True)
            ]
        return await super().render(request, **context)

    def display_value(self, obj: Any, name: str, value: Any) -> Any:
        target = self.related.get(name, {}).get(value)
        if target is not None:
            model = type(target)
            if self.ctx.principal.has_perm(f"admin.{alias(model)}.read"):
                return Markup('<a href="/admin/{}/{}">{}</a>').format(
                    alias(model), value, label(target)
                )
            return label(target)
        if name == "first_name" and isinstance(obj, Customer):
            return label(obj)
        if name == "milliseconds":
            minutes, seconds = divmod(value // 1000, 60)
            return f"{minutes}:{seconds:02}"
        if name == "bytes" and value is not None:
            return f"{value / 1024:,.1f} KiB"
        if isinstance(raw := getattr(obj, name), datetime):
            value = raw
            return (
                value.replace(tzinfo=value.tzinfo or UTC)
                .astimezone(ZoneInfo(settings.TIME_ZONE))
                .strftime("%Y-%m-%d %H:%M %Z")
            )
        return value


class CustomerGrid(ChinookGrid):
    field = ["first_name", "country", "company", "email", "city", "state"]


class TrackGrid(ChinookGrid):
    field = ["name", "unit_price", "album_id", "genre_id", "composer", "milliseconds", "bytes"]


class AlbumGrid(ChinookGrid):
    field = ["title", "artist_id"]


class RockGrid(TrackGrid):
    page_size = 25
    filter = FilterGroup(
        "and",
        (
            FilterTerm("milliseconds", "gt", 300_000),
            FilterTerm("genre_id", "is", 1),
        ),
    )
    sort = ["-milliseconds"]


class RockTracks(ModelView):
    name = "rock_tracks"
    resource = TrackResource
    views = [RockGrid]


CHILD = {
    Artist: (Album, Album.artist_id),
    Album: (Track, Track.album_id),
    Customer: (Invoice, Invoice.customer_id),
    Invoice: (InvoiceLine, InvoiceLine.invoice_id),
    Playlist: (Track, PlaylistTrack.playlist_id),
}


class RecordDetail(DetailView[Any]):
    template_name = "chinook_detail.html"

    async def render(self, request: Request, **kwargs: Any):
        obj = kwargs["object"]
        model = type(obj)
        key = getattr(obj, kwargs["resource"].pk_name)
        kwargs["title"] = label(obj) or str(key)
        if model is Customer:
            sets = {
                "Danh tính": {"first_name", "last_name"},
                "Địa chỉ": {"address", "city", "state", "country", "postal_code"},
                "Liên hệ": {"company", "email", "phone", "fax"},
            }
            kwargs["groups"] = {
                title: [field for field in kwargs["values"] if field["name"] in names]
                for title, names in sets.items()
            }
        if model in CHILD:
            child, fk = CHILD[model]
            if self.ctx.principal.has_perm(f"admin.{alias(child)}.list"):
                resource = RESOURCES[child]().bind(self.ctx.session, self.ctx.principal)
                stmt = resource.get_queryset().where(fk == key)
                if model is Playlist:
                    stmt = stmt.join(PlaylistTrack, Track.track_id == PlaylistTrack.track_id)
                raw = request.query_params.get("child_page", "1")
                page = max(1, int(raw)) if raw.isascii() and raw.isdigit() and len(raw) <= 8 else 1
                child_page = await Paginator.paginate(
                    self.ctx.session,
                    stmt.order_by(resource.pk),
                    page,
                    key=resource.pk,
                    page_size=10,
                )
                kwargs["children"] = [
                    (getattr(row, resource.pk_name), label(row)) for row in child_page.items
                ]
                kwargs["child_page"] = child_page
        return await super().render(request, **kwargs)


class ChinookConfig(AppConfig):
    name = "admin"
    components = [
        Pivot(
            name="revenue",
            source=Invoice,
            fields=["invoice_id", "billing_country", "billing_city", "total"],
            rows=["billing_country", "billing_city"],
            values=[Measure(), Measure("sum", "total")],
        ),
    ]
    views = [
        RockTracks,
        *[
            type(
                f"{model.__name__}Views",
                (ModelView,),
                {
                    "name": alias(model),
                    "resource": resource,
                    "views": [
                        {Album: AlbumGrid, Customer: CustomerGrid, Track: TrackGrid}.get(
                            model, ChinookGrid
                        ),
                        RecordDetail if model in CHILD else DetailView,
                        *(
                            [EmployeeCreate, EmployeeUpdate]
                            if model is Employee
                            else [CreateView, UpdateView]
                        ),
                        DeleteView,
                    ],
                },
            )
            for model, resource in RESOURCES.items()
        ],
    ]
    apis = [
        type(
            f"{model.__name__}Api",
            (ModelApi,),
            {"name": alias(model), "resource": resource, "operations": CRUD_OPERATIONS},
        )
        for model, resource in RESOURCES.items()
    ]


async def seed(sessions: async_sessionmaker[AsyncSession]) -> None:
    with gzip.open(FIXTURES / "chinook_full.json.gz", "rt", encoding="utf-8") as source:
        fixture = json.load(source)
    engine = sessions.kw["bind"]
    async with sessions.begin() as session:
        for table in Base.metadata.sorted_tables:
            source = fixture[table.name]
            rows = [dict(zip(source["columns"], values, strict=True)) for values in source["rows"]]
            for row in rows:
                for column in table.columns:
                    value = row[column.name]
                    if value is not None and isinstance(column.type, sa.DateTime):
                        row[column.name] = datetime.fromisoformat(value).replace(tzinfo=UTC)
                    elif value is not None and isinstance(column.type, sa.Numeric):
                        row[column.name] = Decimal(str(value))
            # SQLite checks self-references at each INSERT.
            if table.name == "employee":
                pending = {row["employee_id"]: row for row in rows}
                rows = []
                while pending:
                    ready = [row for row in pending.values() if row["reports_to"] not in pending]
                    assert ready
                    rows.extend(ready)
                    for row in ready:
                        del pending[row["employee_id"]]
            await session.execute(table.insert(), rows)
            if engine.dialect.name == "postgresql" and len(table.primary_key.columns) == 1:
                col = next(iter(table.primary_key.columns))
                namespace = engine.get_execution_options()["schema_translate_map"][None]
                await session.execute(
                    sa.text("SELECT setval(pg_get_serial_sequence(:target, :column), :last)"),
                    {
                        "target": f"{namespace}.{table.name}",
                        "column": col.name,
                        "last": max(row[col.name] for row in rows),
                    },
                )


@asynccontextmanager
async def chinook(tmp_path: Path) -> AsyncIterator[tuple[httpx.AsyncClient, Any, Any]]:
    async with database(
        tmp_path / "chinook.sqlite3",
        (Base.metadata, AuthBase.metadata, ReceiptBase.metadata),
    ) as sessions:
        await seed(sessions)
        app = FastAPI(title="Chinook")
        app.include_router(IndexView.as_router("/"))
        auth = Auth(secure=False)

        async def principal(request: Request) -> Identity:
            role = request.headers.get("x-fixture-role")
            if role is None:
                return await auth.principal(request)
            models = [Artist] if role == "limited" else MODELS
            permissions = {
                f"admin.{alias(model)}.{action}"
                for model in models
                for action in ROLES.get(role, ["list", "read"])
            }
            return Principal(
                id=3,
                username=role,
                is_authenticated=True,
                is_superuser=role == "admin",
                permissions=frozenset({"site.view_home", *permissions}),
            )

        @app.get("/existing")
        async def existing() -> dict[str, bool]:
            return {"existing": True}

        config = ChinookConfig("tests")
        build_runtime(
            app,
            RuntimeConfig(
                session_factory=sessions,
                principal_dependency=principal,
                template_dirs=[FIXTURES / "chinook_templates"],
            ),
            app_configs=[config],
            features=[auth, Idempotency(), Analytics()],
        )
        async with (
            runtime_lifespan(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"x-fixture-role": "admin"},
            ) as client,
        ):
            yield client, sessions, app
