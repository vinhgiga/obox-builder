"""Schema-backed HTML forms with request-local controls and cached validation."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator, Mapping, Sequence
from enum import Enum
from typing import Any, ClassVar, Generic, cast

from pydantic import BaseModel
from pydantic import ValidationError as SchemaValidationError
from typing_extensions import TypeVar

from obox.core.exceptions import NON_FIELD_ERRORS, ImproperlyConfigured, ValidationError
from obox.forms._schema import MISSING, kind, schema_fields
from obox.forms.fields import (
    BooleanField,
    ChoiceField,
    Field,
    FileField,
    JSONField,
)
from obox.forms.tree import TreeChoiceField

S = TypeVar("S", bound=BaseModel, default=BaseModel)


class BoundField:
    def __init__(self, form: Form[Any], field: Field, name: str) -> None:
        self.form, self.field, self.name = form, field, name
        self.label = field.label or name.replace("_", " ").capitalize()
        self.html_name = form.add_prefix(name)
        self.id_for_label = f"id_{self.html_name}"

    @property
    def errors(self) -> list[str]:
        return self.form.errors.get(self.name, [])

    def value(self) -> Any:
        value = (
            self.form._initial_value(self.name, self.field)
            if not self.form.is_bound or self.field.disabled
            else self.form._data_value(self.name, self.field)
        )
        if value is MISSING:
            return None
        return value

    def __html__(self) -> str:
        attrs: dict[str, Any] = {"id": self.id_for_label}
        if self.field.required:
            attrs["required"] = True
        if self.field.disabled:
            attrs["disabled"] = True
        if isinstance(self.field, ChoiceField):
            self.field.widget.choices = self.field.choices
        if self.renders_label:
            attrs["label"] = self.label
            descriptions = []
            if self.field.help_text:
                descriptions.append(f"{self.id_for_label}-hint")
            if self.errors:
                attrs["aria-invalid"] = "true"
                descriptions.append(f"{self.id_for_label}-errors")
            if descriptions:
                attrs["aria-describedby"] = " ".join(descriptions)
        value = self.value()
        if isinstance(self.field, JSONField) and (
            not self.form.is_bound or self.field.disabled or not isinstance(value, str)
        ):
            value = json.dumps(value, ensure_ascii=False)
        if isinstance(value, Enum):
            value = value.value
        return str(self.field.widget.render(self.html_name, value, attrs))

    def __str__(self) -> str:
        return self.__html__()

    @property
    def is_hidden(self) -> bool:
        return bool(self.field.widget.input_type == "hidden")

    @property
    def renders_label(self) -> bool:
        return isinstance(self.field, TreeChoiceField)


class Form(Generic[S]):
    schema: type[BaseModel] | None = None
    field_options: ClassVar[Mapping[str, Field]] = {}

    def __init__(
        self,
        data: Mapping[str, Any] | None = None,
        *,
        schema: type[S] | None = None,
        initial: Mapping[str, Any] | None = None,
        prefix: str | None = None,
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
        self.fields = schema_fields(self._schema, overrides)
        self.data = data if data is not None else {}
        self.is_bound = data is not None
        self.initial, self.prefix = dict(initial or {}), prefix
        self.cleaned_data: S | None = None
        self.errors: dict[str, list[str]] = {}
        self._error_codes: dict[str, list[str | None]] = {}
        self._validated = False
        self._validation_lock = asyncio.Lock()
        self._defaults: dict[str, Any] = {}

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

    def add_prefix(self, field_name: str) -> str:
        return f"{self.prefix}-{field_name}" if self.prefix else field_name

    def __getitem__(self, name: str) -> BoundField:
        return BoundField(self, self.fields[name], name)

    def __iter__(self) -> Iterator[BoundField]:
        return (self[name] for name in self.fields)

    def _data_value(self, name: str, field: Field) -> Any:
        key = self.add_prefix(name)
        getlist = getattr(self.data, "getlist", None)
        if field.widget.allow_multiple_selected and getlist is not None:
            return getlist(key)
        if isinstance(field, TreeChoiceField):
            return self.data.get(key, [])
        return self.data.get(key, MISSING)

    def has_tree_choices(self) -> bool:
        return any(isinstance(field, TreeChoiceField) for field in self.fields.values())

    def is_multipart(self) -> bool:
        return any(
            getattr(field.widget, "needs_multipart_form", False) for field in self.fields.values()
        )

    async def is_valid(self) -> bool:
        async with self._validation_lock:
            if not self._validated:
                await self.full_clean()
        return self.is_bound and not self.errors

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
                if not isinstance(field, BooleanField):
                    continue
                value = False
            try:
                if isinstance(field, FileField):
                    value = await field.clean(value)
                elif isinstance(field, TreeChoiceField) and not field.disabled:
                    value = field.clean(value)
                if value == "" and kind(self._schema.model_fields[name].annotation)[1]:
                    value = None
                if isinstance(field, JSONField) and isinstance(value, str):
                    value = json.loads(value)
                data[name] = value
            except (ValidationError, ValueError) as exc:
                self.add_error(name, exc)
        return data

    async def full_clean(self) -> None:
        self.cleaned_data = None
        self.errors, self._error_codes = {}, {}
        self._validated = False
        if not self.is_bound:
            self._validated = True
            return
        data = await self.input_data()
        try:
            parsed = self._schema.model_validate(data, by_name=True, by_alias=False)
            if not self.errors:
                self.cleaned_data = parsed
        except SchemaValidationError as exc:
            for error in exc.errors(include_input=False, include_context=False, include_url=False):
                error_field = str(error["loc"][0]) if error["loc"] else None
                if error_field is not None and error_field in self.errors:
                    continue
                code, message = error["type"], error["msg"]
                self.add_error(
                    error_field if error_field in self.fields else None,
                    ValidationError(message, code=code),
                )
        if self.cleaned_data is not None:
            await self.post_clean()
        self._validated = True

    async def post_clean(self) -> None:
        pass

    def add_error(
        self, field: str | None, error: str | Sequence[str] | ValidationError | ValueError
    ) -> None:
        name = field or NON_FIELD_ERRORS
        if name != NON_FIELD_ERRORS and name not in self.fields:
            raise ValueError(f"{type(self).__name__!r} has no field named {name!r}.")
        messages = [str(error)] if isinstance(error, str | Exception) else error
        self.errors.setdefault(name, []).extend(messages)
        if isinstance(error, ValidationError):
            self._error_codes.setdefault(name, []).append(error.code)
        self.cleaned_data = None

    def non_field_errors(self) -> list[str]:
        return self.errors.get(NON_FIELD_ERRORS, [])

    def has_error(self, field: str, code: str | None = None) -> bool:
        return field in self.errors and (code is None or code in self._error_codes.get(field, ()))
