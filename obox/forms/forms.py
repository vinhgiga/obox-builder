"""Pydantic-backed HTML form binding and validation."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from copy import deepcopy
from decimal import Decimal
from enum import Enum
from typing import Any, ClassVar, Generic, Literal, cast, get_args, get_origin

from fastapi import Request, Response
from pydantic import BaseModel, ValidationError
from pydantic.fields import FieldInfo
from starlette.datastructures import UploadFile
from typing_extensions import TypeVar

from obox.core.exceptions import NON_FIELD_ERRORS, ImproperlyConfigured
from obox.db.fields import SCALAR_KINDS, annotation_type
from obox.forms.fields import (
    BooleanField,
    ChoiceField,
    Field,
    FileField,
    JSONField,
    TreeChoiceField,
)
from obox.views.base import TemplateView

S = TypeVar("S", bound=BaseModel, default=BaseModel)
MISSING = object()


def _control(info: FieldInfo, annotation: Any, nullable: bool) -> Field:
    options: dict[str, Any] = {
        "required": info.is_required() and not nullable,
        "label": info.title,
        "help_text": info.description or "",
    }
    origin = get_origin(annotation)
    if annotation is bool or (
        origin is Literal and all(isinstance(value, bool) for value in get_args(annotation))
    ):
        return BooleanField(**{**options, "required": False})
    if origin is Literal:
        return ChoiceField(choices=[(value, value) for value in get_args(annotation)], **options)
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        return ChoiceField(choices=[(value.value, value.value) for value in annotation], **options)
    if isinstance(annotation, type) and issubclass(annotation, UploadFile):
        return FileField(**options)
    if origin is list:
        return JSONField(kind="select", multiple=True, **options)
    if origin is dict or annotation in {dict, list}:
        return JSONField(**options)
    attrs = {"step": "any"} if annotation in (float, Decimal) else {}
    if (
        annotation is str
        and isinstance(info.json_schema_extra, dict)
        and info.json_schema_extra.get("widget") == "textarea"
    ):
        return Field(kind="textarea", **options)
    return Field(kind=SCALAR_KINDS.get(annotation, "text"), attrs=attrs, **options)


class BoundField:
    def __init__(self, form: Form[Any], field: Field, name: str) -> None:
        self.form, self.field, self.name = form, field, name
        self.label = field.label or name.replace("_", " ").capitalize()
        self.id_for_label = f"id_{name}"

    @property
    def errors(self) -> list[str]:
        return self.form.errors.get(self.name, [])

    def value(self) -> Any:
        value = (
            self.form._initial_value(self.name, self.field)
            if not self.form.is_bound or self.field.disabled
            else self.form._data_value(self.name, self.field)
        )
        return None if value is MISSING else value

    def display_value(self) -> Any:
        value = self.value()
        if (
            self.field.parse_json
            and self.field.kind != "select"
            and (not self.form.is_bound or self.field.disabled or not isinstance(value, str))
        ):
            return json.dumps(value, ensure_ascii=False)
        return value.value if isinstance(value, Enum) else value

    def selected_values(self) -> set[str]:
        value = self.display_value()
        values = value if self.field.multiple and isinstance(value, (list, tuple)) else [value]
        return {"" if item is None else str(item) for item in values}


class Form(TemplateView, Generic[S]):
    template_name = "obox/generic/form.html"
    schema: type[BaseModel] | None = None
    field_options: ClassVar[Mapping[str, Field]] = {}

    def __init__(
        self,
        data: Mapping[str, Any] | None = None,
        *,
        schema: type[S] | None = None,
        initial: Mapping[str, Any] | None = None,
    ) -> None:
        chosen = schema or self.schema
        if not isinstance(chosen, type) or not issubclass(chosen, BaseModel):
            raise ImproperlyConfigured("Define a Pydantic form schema.")
        self._schema = cast(type[S], chosen)
        overrides: dict[str, Field] = {}
        for base in reversed(type(self).__mro__):
            overrides.update(vars(base).get("field_options", {}))
        if unknown := overrides.keys() - self._schema.model_fields.keys():
            raise ImproperlyConfigured(f"Unknown form field: {min(unknown)!r}.")
        self.fields: dict[str, Field] = {}
        self._nullable = set()
        for name, info in self._schema.model_fields.items():
            annotation, nullable = annotation_type(info.annotation)
            field = (
                deepcopy(overrides[name])
                if name in overrides
                else _control(info, annotation, nullable)
            )
            for metadata in info.metadata:
                for key, attr in (
                    ("ge", "min"),
                    ("le", "max"),
                    ("min_length", "minlength"),
                    ("max_length", "maxlength"),
                ):
                    if (value := getattr(metadata, key, None)) is not None:
                        field.attrs[attr] = value
            self.fields[name] = field
            if nullable:
                self._nullable.add(name)
        self.data = data if data is not None else {}
        self.is_bound = data is not None
        self.initial = dict(initial or {})
        self.cleaned_data: S | None = None
        self.errors: dict[str, list[str]] = {}
        self._validated = False
        self._defaults: dict[str, Any] = {}

    async def get(self, request: Request) -> Response:
        return await self.render(request, form=self)

    def _initial_value(self, name: str, field: Field) -> Any:
        if name in self.initial:
            return self.initial[name]
        if name not in self._defaults:
            info = self._schema.model_fields[name]
            if field.initial is not None:
                value = field.initial() if callable(field.initial) else field.initial
            elif info.is_required() or info.default_factory_takes_validated_data:
                value = None
            else:
                value = info.get_default(call_default_factory=True)
            self._defaults[name] = value
        return self._defaults[name]

    def __getitem__(self, name: str) -> BoundField:
        return BoundField(self, self.fields[name], name)

    def __iter__(self) -> Iterator[BoundField]:
        return (self[name] for name in self.fields)

    def _data_value(self, name: str, field: Field) -> Any:
        getlist = getattr(self.data, "getlist", None)
        if field.multiple and getlist is not None:
            return getlist(name) if name in self.data else MISSING
        return self.data.get(name, MISSING)

    def is_multipart(self) -> bool:
        return any(field.kind == "file" for field in self.fields.values())

    def has_tree_choices(self) -> bool:
        return any(isinstance(field, TreeChoiceField) for field in self.fields.values())

    async def is_valid(self) -> bool:
        if not self.is_bound or self._validated:
            return self.is_bound and not self.errors
        self.errors.clear()
        data = await self.input_data()
        try:
            parsed = self._schema.model_validate(data, by_name=True, by_alias=False)
            if not self.errors:
                self.cleaned_data = parsed
        except ValidationError as exc:
            for error in exc.errors(include_input=False, include_context=False, include_url=False):
                name = str(error["loc"][0]) if error["loc"] else None
                if name is None or name not in self.errors:
                    self.add_error(name if name in self.fields else None, error["msg"])
        self._validated = True
        return not self.errors

    async def input_data(self, *, partial: bool = False) -> dict[str, Any]:
        data = {}
        for name, field in self.fields.items():
            if partial and field.disabled:
                continue
            value = (
                self._initial_value(name, field)
                if field.disabled
                else self._data_value(name, field)
            )
            if value is MISSING:
                if isinstance(field, TreeChoiceField):
                    value = []
                elif field.kind != "checkbox":
                    continue
                else:
                    value = False
            try:
                if isinstance(field, FileField):
                    value = await field.clean(value)
                elif isinstance(field, TreeChoiceField):
                    value = field.clean(value)
                if value == "" and name in self._nullable:
                    value = None
                if field.parse_json and isinstance(value, str):
                    value = json.loads(value)
                data[name] = value
            except ValueError as exc:
                self.add_error(name, str(exc))
        return data

    def add_error(self, field: str | None, error: str | Sequence[str]) -> None:
        name = field or NON_FIELD_ERRORS
        if name != NON_FIELD_ERRORS and name not in self.fields:
            raise ValueError(f"{type(self).__name__!r} has no field named {name!r}.")
        self.errors.setdefault(name, []).extend([error] if isinstance(error, str) else error)
        self.cleaned_data = None

    def non_field_errors(self) -> list[str]:
        return self.errors.get(NON_FIELD_ERRORS, [])
