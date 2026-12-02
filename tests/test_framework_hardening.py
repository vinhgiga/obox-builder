"""Regression coverage for request isolation and public builder configuration."""

import asyncio
from typing import Any, ClassVar, cast

import pytest
from fastapi import FastAPI
from obox.api import ModelApi
from obox.contrib.activity import Activity
from obox.contrib.analytics import Analytics
from obox.core.exceptions import ImproperlyConfigured, NotFound
from obox.core.principal import Principal
from obox.forms import Field as Control
from obox.forms import Form
from obox.resources import ModelResource
from obox.runtime.config import RuntimeConfig
from obox.web.dependencies import PUBLIC
from pydantic import BaseModel, ConfigDict, Field, create_model, field_validator
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from tests.runtime import build_runtime, resource_for, sessions_for


@pytest.mark.parametrize("feature", [Activity, Analytics])
@pytest.mark.parametrize("key", [None, "short"])
def test_signed_contrib_requires_a_production_key(feature: Any, key: str | None) -> None:
    sessions = sessions_for("sqlite+aiosqlite://")
    try:
        with pytest.raises(ImproperlyConfigured, match="SECRET_KEY must contain at least 32 bytes"):
            build_runtime(
                FastAPI(),
                RuntimeConfig(session_factory=sessions, secret_key=key, debug=False),
                features=[feature()],
            )
    finally:
        asyncio.run(sessions.kw["bind"].dispose())


class Base(DeclarativeBase):
    pass


class Example(Base):
    __tablename__ = "hardening_examples"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str]


class Examples(ModelApi[Example]):
    resource = resource_for(Example)
    prefix = "/examples"
    actions = ["list"]


@pytest.mark.parametrize(
    ("attribute", "value", "message"),
    [
        ("actions", "list", "supported"),
        ("actions", ("list", "bad"), "supported"),
        ("actions", ("list", "list"), "unique"),
        ("permissions", {"bad": "x.y"}, "permission"),
        ("permissions", {"create": "invalid"}, "permission"),
        ("permissions", {"list": ()}, "permission"),
        ("permissions", {"list": ("tests.view_example", "tests.view_example")}, "permission"),
        ("permissions", {"list": ["tests.view_example"]}, "permission"),
        ("permissions", {"patch": PUBLIC}, "PUBLIC.*GET and HEAD"),
        ("actions", ("list", []), "supported"),
        ("default_limit", True, "page limits"),
        ("max_limit", 100.5, "page limits"),
    ],
)
def test_api_rejects_invalid_declarations(attribute: str, value: Any, message: str) -> None:
    with pytest.raises(ImproperlyConfigured, match=message):
        type("InvalidApi", (Examples,), {attribute: value})


def test_schema_forms_run_explicit_field_validators_once() -> None:
    calls: list[str] = []

    class Input(BaseModel):
        name: str

        @field_validator("name")
        @classmethod
        def check_name(cls, value: str) -> str:
            calls.append(value)
            if value == "blocked":
                raise ValueError("Disallowed value")
            return value

    async def scenario() -> None:
        absent = Form({}, schema=Input)
        assert not await absent.is_valid()
        assert absent.errors["name"] == ["Field required"]
        valid = Form({"name": "allowed"}, schema=Input)
        assert await valid.is_valid()
        assert await valid.is_valid()
        assert calls == ["allowed"]
        denied = Form({"name": "blocked"}, schema=Input)
        assert not await denied.is_valid()
        assert denied.errors["name"] == ["Value error, Disallowed value"]
        assert calls == ["allowed", "blocked"]

    asyncio.run(scenario())


def test_schema_forms_preserve_strict_numeric_validation() -> None:
    class FieldStrictInput(BaseModel):
        value: int = Field(strict=True)

    class ModelStrictInput(BaseModel):
        model_config = ConfigDict(strict=True)
        value: int

    class LaxOverrideInput(BaseModel):
        model_config = ConfigDict(strict=True)
        value: int = Field(strict=False)

    async def scenario() -> None:
        for schema in (FieldStrictInput, ModelStrictInput):
            form = Form({"value": "7"}, schema=schema)
            assert not await form.is_valid()
            assert form.errors["value"] == ["Input should be a valid integer"]

            typed = Form({"value": 7}, schema=schema)
            assert await typed.is_valid()

        overridden = Form({"value": "7"}, schema=LaxOverrideInput)
        assert await overridden.is_valid()
        assert overridden.cleaned_data is not None
        assert overridden.cleaned_data.value == 7

    asyncio.run(scenario())


def test_base_resource_binding_reuses_compiled_metadata_without_shared_identity() -> None:
    source = resource_for(Example)()
    first = Principal(id=1)
    second = Principal(id=2)
    first_session, second_session = object(), object()
    bound_first = source.bind(cast(Any, first_session), first)
    bound_second = source.bind(cast(Any, second_session), second)

    assert bound_first is not source
    assert bound_second is not source
    assert source.session is None
    assert bound_first.principal is first
    assert bound_second.principal is second
    assert bound_first.session is first_session
    assert bound_second.session is second_session
    assert bound_first.specs is source.specs
    assert bound_second.input_schema is source.input_schema


def test_subclass_resource_bind_reuses_compiled_metadata() -> None:
    class Custom(ModelResource[Example]):
        model = Example
        calls = 0

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            type(self).calls += 1

    source = Custom()
    bound = source.bind(cast(Any, object()), Principal())
    assert isinstance(bound, Custom)
    assert Custom.calls == 1


def test_callable_form_initial_is_evaluated_once_per_instance() -> None:
    calls: list[int] = []

    def next_initial() -> str:
        calls.append(len(calls))
        return str(len(calls))

    class Profile(Form[Any]):
        schema = create_model("ProfileInput", name=(str, ""))
        field_options: ClassVar[dict[str, Control]] = {
            "name": Control(required=False, initial=next_initial)
        }

    first, second = Profile(), Profile()
    assert first["name"].value() == "1"
    assert first["name"].value() == "1"
    assert second["name"].value() == "2"
    assert calls == [0, 1]


def test_json_form_fields_preserve_empty_containers() -> None:
    class Input(BaseModel):
        payload: dict[str, int]
        tags: list[int]

    form = Form({"payload": "{}", "tags": "[]"}, schema=Input)
    assert asyncio.run(form.is_valid())
    assert form.cleaned_data is not None
    assert form.cleaned_data.payload == {}
    assert form.cleaned_data.tags == []


@pytest.mark.parametrize("invalid", [True, -1, 1.5, "5"])
def test_resource_rejects_invalid_list_windows(invalid: Any) -> None:
    resource = resource_for(Example)()
    with pytest.raises(ValueError, match="positive limit"):
        asyncio.run(resource.list(offset=invalid))
    with pytest.raises(ValueError, match="positive limit"):
        asyncio.run(resource.list(limit=invalid))


@pytest.mark.parametrize("invalid", [True, -1, 0, 1.5, "2"])
def test_resource_rejects_invalid_page_numbers(invalid: Any) -> None:
    resource = resource_for(Example)()
    with pytest.raises(NotFound):
        asyncio.run(resource.paginate(number=invalid))


@pytest.mark.parametrize("invalid", [True, -1, 0, 1.5, "2"])
def test_resource_rejects_invalid_page_sizes(invalid: Any) -> None:
    resource = resource_for(Example)()
    with pytest.raises(ImproperlyConfigured):
        asyncio.run(resource.paginate(page_size=invalid))
