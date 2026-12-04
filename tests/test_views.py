import asyncio
import re
import threading
from typing import Any, ClassVar, cast

import httpx
import pytest
import sqlalchemy as sa
from fastapi import Depends, FastAPI, Request, UploadFile
from fastapi.responses import HTMLResponse
from obox import forms, login_required, permission_required
from obox.core.principal import Principal
from obox.runtime.runtime import _Runtime
from obox.views import HomeView
from obox.views.generic import (
    CreateView,
    DeleteView,
    DetailView,
    FormView,
    GridView,
    IndexView,
    ModelView,
    TemplateView,
    UpdateView,
)
from pydantic import BaseModel, Field, field_validator

from tests.runtime import configured_obox, declarations, resource_for, runtime_lifespan
from tests.test_forms_integration import Item, ItemForm, configured
from tests.test_registered_views import Actors


def test_home_view_is_distinct_from_index_view() -> None:
    async def scenario() -> None:
        async with configured():
            app = FastAPI(openapi_url=None)
            app.add_middleware(
                Actors,
                actor=Principal(id=1, is_authenticated=True, is_active=True),
            )
            app.include_router(
                HomeView.as_router(
                    "/",
                    dependencies=[Depends(login_required(html=True))],
                )
            )
            app.include_router(
                IndexView.as_router(
                    "/index",
                    dependencies=[Depends(login_required(html=True))],
                )
            )
            configured_obox(app)
            async with (
                runtime_lifespan(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):
                response = await client.get("/")
                assert response.status_code == 200
                assert "<title>Home" in response.text
                assert "Welcome to your workspace." in response.text

                index = await client.get("/index")
                assert index.status_code == 200
                assert "<title>Applications" in index.text
                assert "No applications available." in index.text

    asyncio.run(scenario())


def test_typed_form_view_renders_errors_and_reads_validated_attributes() -> None:
    class ContactInput(BaseModel):
        name: str
        rate: int = Field(ge=1, le=5)
        document: UploadFile | None = None

        @field_validator("name")
        @classmethod
        def uppercase(cls, value: str) -> str:
            return value.upper()

    class Contact(forms.Form[ContactInput]):
        schema = ContactInput
        field_options: ClassVar[dict[str, forms.Field]] = {
            "document": forms.FileField(required=False, max_size=10)
        }

    class ContactView(FormView):
        form_class = Contact
        template_name = "obox/generic/form.html"

        async def submit(self, request: Request, form: forms.Form) -> HTMLResponse:
            contact = cast(Contact, form)
            assert contact.cleaned_data is not None
            result = f"{contact.cleaned_data.name}:{contact.cleaned_data.rate}"
            if upload := contact.cleaned_data.document:
                result += f":{(await upload.read()).decode()}"
            return HTMLResponse(result)

    async def scenario() -> None:
        async with configured():
            app = FastAPI(openapi_url=None)
            app.add_middleware(
                Actors, actor=Principal(id=1, is_authenticated=True, is_superuser=True)
            )
            configured_obox(app)
            guard = [Depends(permission_required("tests.use_views", html=True))]
            app.include_router(ContactView.as_router("/contact/", dependencies=guard))
            async with (
                runtime_lifespan(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):
                page = await client.get("/contact/")
                assert page.status_code == 200
                assert 'enctype="multipart/form-data"' in page.text
                token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.text)
                assert token is not None
                invalid = await client.post(
                    "/contact/",
                    data={"csrfmiddlewaretoken": token[1], "name": "<script>", "rate": "9"},
                )
                assert invalid.status_code == 422
                assert "&lt;script&gt;" in invalid.text
                assert "less than or equal to 5" in invalid.text
                valid = await client.post(
                    "/contact/",
                    data={"csrfmiddlewaretoken": token[1], "name": "Alice", "rate": "4"},
                    files={"document": ("rates.txt", b"example", "text/plain")},
                )
                assert valid.status_code == 200
                assert valid.text == "ALICE:4:example"
                non_form = await client.post(
                    "/contact/",
                    json={"name": "Alice"},
                    headers={"X-CSRFToken": token[1], "X-Obox-Request": "true"},
                )
                assert non_form.status_code == 422
                assert non_form.json()["errors"][0]["detail"] == "Use form data."

    asyncio.run(scenario())


def test_generic_views_create_update_delete_and_queryset_contract() -> None:
    class Create(CreateView):
        form_class = ItemForm

    class Update(UpdateView):
        form_class = ItemForm

    class List(GridView):
        field = ["name"]

    class Items(ModelView):
        name = "items"
        resource = resource_for(Item)
        views = [List, Create, Update, DetailView, DeleteView]

    async def scenario() -> None:
        async with configured():
            app = FastAPI(openapi_url=None)
            app.add_middleware(
                Actors, actor=Principal(id=1, is_authenticated=True, is_superuser=True)
            )
            configured_obox(app, declarations(Items))
            async with (
                runtime_lifespan(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client,
            ):
                page = await client.get("/admin/items/new")
                assert page.status_code == 200
                token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.text)
                assert token is not None
                denied = await client.post("/admin/items/new", data={"name": "a", "price": "1"})
                assert denied.status_code == 403
                invalid = await client.post(
                    "/admin/items/new", data={"csrfmiddlewaretoken": token[1]}
                )
                assert invalid.status_code == 422
                assert "Field required" in invalid.text
                created = await client.post(
                    "/admin/items/new",
                    data={"csrfmiddlewaretoken": token[1], "name": "Alpha", "price": "1"},
                )
                assert created.status_code == 303
                assert created.headers["location"] == "/admin/items"
                listing = await client.get("/admin/items")
                assert listing.status_code == 200
                updated = await client.post(
                    "/admin/items/1/edit",
                    data={"csrfmiddlewaretoken": token[1], "name": "Beta", "price": "2"},
                )
                assert updated.status_code == 303
                assert updated.headers["location"] == "/admin/items"
                assert (await client.get("/admin/items/999")).status_code == 404
                confirm = await client.get("/admin/items/1/delete")
                assert confirm.status_code == 200
                assert "delete <strong>beta</strong>" in confirm.text
                assert (await client.post("/admin/items/1/delete")).status_code == 403
                non_form = await client.post(
                    "/admin/items/1/delete",
                    json={},
                    headers={"X-CSRFToken": token[1], "X-Obox-Request": "true"},
                )
                assert non_form.status_code == 422
                assert non_form.json()["errors"][0]["detail"] == "Use form data."
                unsupported = await client.put(
                    "/admin/items/1/delete", headers={"X-CSRFToken": token[1]}
                )
                assert unsupported.status_code == 405
                assert "PUT" not in unsupported.headers["allow"]
                deleted = await client.post(
                    "/admin/items/1/delete", data={"csrfmiddlewaretoken": token[1]}
                )
                assert deleted.status_code == 303
                assert deleted.headers["location"] == "/admin/items"
                assert (await client.get("/admin/items/1/delete")).status_code == 404
                assert (await client.get("/admin/items")).status_code == 200

    asyncio.run(scenario())


def test_as_router_uses_new_instances_and_preserves_path_parameters() -> None:
    class Counter(TemplateView):
        template_name = "obox/home.html"
        count = 0

        async def get(self, request: Request) -> HTMLResponse:
            self.count += 1
            return HTMLResponse(f"{self.count}:{request.path_params['pk']}")

    async def scenario() -> None:
        async with configured():
            app = FastAPI(openapi_url=None)
            _Runtime(app, enforce_permissions=False)
            app.include_router(Counter.as_router("/{pk:int}/", name="count"), prefix="/nested")
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                assert (await client.get("/nested/2/")).text == "1:2"
                assert (await client.get("/nested/3/")).text == "1:3"
                assert (await client.options("/nested/2/")).status_code == 204
                assert (await client.get("/nested/not-int/")).status_code == 404

    asyncio.run(scenario())


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_native_route_names_and_csrf_origin_checks(scheme: str) -> None:
    from obox.conf import settings

    class Echo(TemplateView):
        template_name = "obox/home.html"

        async def get(self, request: Request) -> HTMLResponse:
            from obox.middleware.csrf import get_token

            get_token(request)
            return HTMLResponse(str(request.path_params))

        post = get

    async def scenario() -> None:
        async with configured():
            settings.CSRF_TRUSTED_ORIGINS = ["https://trusted.test"]
            app = FastAPI(openapi_url=None)
            _Runtime(app, enforce_permissions=False)
            app.include_router(Echo.as_router("/{key}/", name="test:echo"), prefix="/group")
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=f"{scheme}://test"
            ) as client:
                response = await client.get("/group/good-slug/")
                assert "good-slug" in response.text
                assert str(app.url_path_for("test:echo", key="a")) == "/group/a/"
                token = client.cookies["csrftoken"]
                assert (
                    await client.post(
                        "/group/a/", headers={"X-CSRFToken": token, "Origin": "http://hostile"}
                    )
                ).status_code == 403
                assert (
                    await client.post(
                        "/group/a/", headers={"X-CSRFToken": token, "Origin": f"{scheme}://test"}
                    )
                ).status_code == 200
                if scheme == "https":
                    headers = {"X-CSRFToken": token}
                    for referer, status in (
                        ("", 403),
                        ("https://[invalid", 403),
                        ("http://test/group/a/", 403),
                        ("https://test/group/a/", 200),
                        ("https://trusted.test/form", 200),
                    ):
                        result = await client.post(
                            "/group/a/", headers={**headers, "Referer": referer}
                        )
                        assert result.status_code == status

    asyncio.run(scenario())


def test_jinja_autoescaping_and_standalone_template_view(tmp_path: Any) -> None:
    from obox.conf import settings
    from obox.views.generic import TemplateView

    (tmp_path / "hello.html").write_text("{{ value }}:{{ marker }}")

    async def scenario() -> None:
        async with configured():
            settings.TEMPLATE_DIRS = [tmp_path]
            app = FastAPI(openapi_url=None)
            _Runtime(app, enforce_permissions=False)

            class Hello(TemplateView):
                template_name = "hello.html"

                async def get(self, request: Request) -> HTMLResponse:
                    return cast(
                        HTMLResponse, await self.render(request, value="<ok>", marker="yes")
                    )

            app.include_router(Hello.as_router("/"))
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                assert (await client.get("/")).text == "&lt;ok&gt;:yes"

    asyncio.run(scenario())


def test_template_loading_and_rendering_run_off_event_loop(tmp_path: Any) -> None:
    from obox.conf import settings
    from obox.views.generic import TemplateView

    (tmp_path / "thread.html").write_text("{{ thread_id() }}")

    async def scenario() -> None:
        async with configured():
            settings.TEMPLATE_DIRS = [tmp_path]
            app = FastAPI(openapi_url=None)
            _Runtime(app, enforce_permissions=False)

            class Thread(TemplateView):
                template_name = "thread.html"

                async def get(self, request: Request) -> HTMLResponse:
                    return cast(
                        HTMLResponse, await self.render(request, thread_id=threading.get_ident)
                    )

            app.include_router(Thread.as_router("/"))
            loop_thread = threading.get_ident()
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.get("/")
            assert response.status_code == 200
            assert int(response.text) != loop_thread

    asyncio.run(scenario())


def test_native_uuid_lookup_works_in_generic_views() -> None:
    from uuid import UUID, uuid4

    from obox.core.principal import ANONYMOUS
    from obox.db.session import session_scope
    from obox.views.generic import DetailView
    from sqlalchemy.orm import Mapped, mapped_column

    from tests.test_forms_integration import Base

    class Record(Base):
        __tablename__ = "v01_uuid_records"
        record_key: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
        name: Mapped[str] = mapped_column(sa.String(20))

    class Detail(DetailView):
        resource = resource_for(Record)

        async def render(self, request: Request, **context: Any) -> HTMLResponse:
            return HTMLResponse(str(context["object"].record_key))

    async def scenario() -> None:
        async with configured():
            async with session_scope() as session:
                record = await resource_for(Record)(session, ANONYMOUS).create({"name": "first"})
            app = FastAPI(openapi_url=None)
            _Runtime(app, enforce_permissions=False)
            app.include_router(Detail.as_router("/records/{pk:uuid}/"))
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                assert (await client.get(f"/records/{record.record_key}/")).text == str(
                    record.record_key
                )

    asyncio.run(scenario())
