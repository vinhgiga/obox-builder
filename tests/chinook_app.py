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
from fastapi import APIRouter, Depends, FastAPI, Request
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
from obox.forms import ChoiceField, Field, Form
from obox.resources import ModelResource
from obox.runtime.config import RuntimeConfig
from obox.views import HomeView
from obox.views.generic import (
    CreateView,
    DetailView,
    GridView,
    ModelView,
    UpdateView,
    ViewConfig,
)
from obox.views.generic._model import Column
from obox.web.dependencies import permission_required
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
from tests.runtime import build_runtime, resource_for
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


async def add_choices(view: Any, form: Form[Any]) -> None:
    resource = view.bound_resource()
    for name, model in RELATIONS.get(resource.model, {}).items():
        if name not in form.fields or form.fields[name].disabled:
            continue
        spec = resource.specs[name]
        field = form.fields[name]
        referenced = RESOURCES[model]().bind(view.session, view.principal)
        choices = (
            [
                (getattr(obj, referenced.pk_name), label(obj))
                for obj in (await referenced.list()).items
            ]
            if view.principal.has_perm(f"admin.{alias(model)}.list")
            else []
        )
        if spec.column.nullable:
            choices.insert(0, ("", "—"))
        form.fields[name] = ChoiceField(choices=choices, label=field.label, required=field.required)
        value = form[name].value()
        if (
            form.is_bound
            and value not in (None, "")
            and str(value) not in {str(key) for key, _ in choices}
        ):
            form.add_error(name, "Choose an available record.")


class Create(CreateView[Any]):
    async def get_form(self) -> Form[Any]:
        form = await super().get_form()
        await add_choices(self, form)
        return form


class Update(UpdateView[Any]):
    async def get_form(self) -> Form[Any]:
        form = await super().get_form()
        await add_choices(self, form)
        return form


class ArtistCreate(Create):
    idempotent = True


class CustomerCreate(Create):
    prefill_fields = ["country", "support_rep_id"]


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


class EmployeeCreate(Create):
    form_class = EmployeeForm


class EmployeeUpdate(Update):
    form_class = EmployeeForm


class ChinookGrid(GridView[Any]):
    async def get_columns(self, resource: ModelResource[Any]) -> dict[str, Column]:
        fields = await super().get_columns(resource)
        if "unit_price" in fields:
            fields["unit_price"]["label"] = "Giá"
        self.related: dict[str, dict[Any, Any]] = {}
        for name, model in RELATIONS.get(resource.model, {}).items():
            if name in fields:
                target = RESOURCES[model]().bind(self.session, self.principal)
                if self.principal.has_perm(f"admin.{alias(model)}.list"):
                    records = (await target.list()).items
                    self.related[name] = {getattr(obj, target.pk_name): obj for obj in records}
                    fields[name]["foreign_choices"] = [
                        (str(key), label(obj)) for key, obj in self.related[name].items()
                    ]
        return fields

    def display_value(self, obj: Any, name: str) -> Any:
        value = super().display_value(obj, name)
        target = self.related.get(name, {}).get(value)
        if target is not None:
            model = type(target)
            if self.principal.has_perm(f"admin.{alias(model)}.read"):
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
        if isinstance(value, datetime):
            return (
                value.replace(tzinfo=value.tzinfo or UTC)
                .astimezone(ZoneInfo(settings.TIME_ZONE))
                .strftime("%Y-%m-%d %H:%M %Z")
            )
        return value


class CustomerGrid(ChinookGrid):
    fields = ["first_name", "country", "company", "email", "city", "state"]
    export_csv = True


class TrackGrid(ChinookGrid):
    fields = ["name", "unit_price", "album_id", "genre_id", "composer", "milliseconds", "bytes"]


class AlbumGrid(ChinookGrid):
    fields = ["title", "artist_id"]


class RockGrid(TrackGrid):
    page_size = 25
    view = ViewConfig(
        filter=FilterGroup(
            "and",
            (
                FilterTerm("milliseconds", "gt", 300_000),
                FilterTerm("genre_id", "is", 1),
            ),
        ),
        sort=["-milliseconds"],
    )


class AlbumGallery(AlbumGrid):
    layout = "gallery"
    page_size = 100

    async def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        counts = await self.session.execute(
            sa.select(Track.album_id, sa.func.count())
            .where(Track.album_id.in_([obj.album_id for obj in self.object_list]))
            .group_by(Track.album_id)
        )
        totals = dict(counts.tuples().all())
        kwargs["columns"].append({"primary": False})
        for row in kwargs["rows"]:
            row["values"].append(f"{totals.get(row['pk'], 0)} tracks")
        return cast(dict[str, Any], super().get_context_data(**kwargs))


class PlaylistList(ChinookGrid):
    fields = ["name"]
    layout = "list"

    async def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        counts = await self.session.execute(
            sa.select(PlaylistTrack.playlist_id, sa.func.count())
            .where(PlaylistTrack.playlist_id.in_([obj.playlist_id for obj in self.object_list]))
            .group_by(PlaylistTrack.playlist_id)
        )
        totals = dict(counts.tuples().all())
        kwargs["columns"].append({"primary": False})
        for row in kwargs["rows"]:
            row["values"].append(f"{totals.get(row['pk'], 0)} tracks")
        return cast(dict[str, Any], super().get_context_data(**kwargs))


CHILD = {
    Artist: (Album, Album.artist_id),
    Album: (Track, Track.album_id),
    Customer: (Invoice, Invoice.customer_id),
    Invoice: (InvoiceLine, InvoiceLine.invoice_id),
    Playlist: (Track, PlaylistTrack.playlist_id),
}


class RecordDetail(DetailView[Any]):
    template_name = "chinook_detail.html"

    async def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        obj = self.object
        model = type(obj)
        key = getattr(obj, self.bound_resource().pk_name)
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
            if self.principal.has_perm(f"admin.{alias(child)}.list"):
                resource = RESOURCES[child]().bind(self.session, self.principal)
                stmt = resource.get_queryset().where(fk == key)
                if model is Playlist:
                    stmt = stmt.join(PlaylistTrack, Track.track_id == PlaylistTrack.track_id)
                raw = self.request.query_params.get("child_page", "1")
                page = max(1, int(raw)) if raw.isascii() and raw.isdigit() and len(raw) <= 8 else 1
                child_page = await Paginator.paginate(
                    self.session,
                    stmt.order_by(resource.pk),
                    page,
                    key=resource.pk,
                    page_size=10,
                )
                kwargs["children"] = [
                    (getattr(row, resource.pk_name), label(row)) for row in child_page.items
                ]
                kwargs["child_page"] = child_page
        return cast(dict[str, Any], super().get_context_data(**kwargs))


class ChinookConfig(AppConfig):
    name = "admin"
    routes = [
        Pivot(
            name="revenue",
            source=Invoice,
            fields=["invoice_id", "billing_country", "billing_city", "total"],
            rows=["billing_country", "billing_city"],
            values=[Measure(), Measure("sum", "total")],
        ),
        *[
            type(
                f"{model.__name__}Views",
                (ModelView,),
                {
                    "name": alias(model),
                    "views": [
                        {Album: AlbumGrid, Customer: CustomerGrid, Track: TrackGrid}.get(
                            model, ChinookGrid
                        ),
                        *([RecordDetail] if model in CHILD else []),
                        {
                            Artist: ArtistCreate,
                            Customer: CustomerCreate,
                            Employee: EmployeeCreate,
                        }.get(model, Create),
                        EmployeeUpdate if model is Employee else Update,
                        resource.as_view(),
                    ],
                },
            )
            for model, resource in RESOURCES.items()
        ],
        *[
            type(
                f"{model.__name__}Api",
                (ModelApi,),
                {"name": alias(model), "apis": [resource.as_api()]},
            )
            for model, resource in RESOURCES.items()
        ],
    ]


class ChinookHome(HomeView):
    template_name = "obox/index.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        kwargs["applications"] = self.request.state.obox_catalog["apps"]
        return cast(dict[str, Any], super().get_context_data(**kwargs))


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
        app.add_api_route("/", ChinookHome.as_view(), methods=["GET"], include_in_schema=False)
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
        runtime = build_runtime(
            app,
            RuntimeConfig(
                session_factory=sessions,
                principal_dependency=principal,
                template_dirs=[FIXTURES / "chinook_templates"],
            ),
            app_configs=[config],
            features=[auth, Idempotency(), Analytics()],
        )
        router = APIRouter(include_in_schema=False)
        for path, model, view in [
            ("/gallery", Album, AlbumGallery),
            ("/playlist-list", Playlist, PlaylistList),
            ("/rock-tracks", Track, RockGrid),
        ]:
            model_path = f"{UI}/{alias(model)}"
            detail = f"obox:views:{model_path}:detail"
            view.as_route(
                router,
                UI + path,
                name=f"chinook:{view.__name__}",
                initkwargs={
                    "resource": RESOURCES[model],
                    "route_names": {
                        "detail": detail,
                        "read_detail": detail,
                    },
                    "permission_prefix": f"admin.{alias(model)}",
                },
                dependencies=[
                    Depends(permission_required(f"admin.{alias(model)}.list", html=True))
                ],
            )
        runtime.include_router(router, ui=True)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"x-fixture-role": "admin"},
            ) as client,
        ):
            yield client, sessions, app
