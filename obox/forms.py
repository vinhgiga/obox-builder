from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, ClassVar

from sqlalchemy import Text, inspect
from sqlalchemy.ext.asyncio import AsyncSession

from .core import Context, current
from .db import Model
from .fields import (
    BooleanField,
    CharField,
    ChoiceField,
    DateField,
    DateTimeField,
    DateTimeInput,
    DecimalField,
    EmailField,
    EmailInput,
    Field,
    FloatField,
    IntegerField,
    MultipleChoiceField,
    ValidationError,
    validate_email,
)
from .ui import (
    DatePickerInput,
    Inline,
    MultiSelect,
    NumberInput,
    RadioGroup,
    SegmentedControl,
    Select,
    Switch,
    Textarea,
    TextInput,
)

__all__ = [
    "BooleanField",
    "BulkForm",
    "CharField",
    "ChoiceField",
    "DateField",
    "DatePickerInput",
    "DateTimeField",
    "DateTimeInput",
    "DecimalField",
    "EmailField",
    "EmailInput",
    "Field",
    "FloatField",
    "Form",
    "FormSet",
    "Inline",
    "IntegerField",
    "ModelForm",
    "MultiSelect",
    "MultipleChoiceField",
    "NumberInput",
    "RadioGroup",
    "SegmentedControl",
    "Select",
    "Switch",
    "TextInput",
    "Textarea",
    "ValidationError",
    "formset_factory",
    "validate_email",
]


class Form:
    empty_permitted = False

    def __init__(
        self,
        data: Mapping[str, Any] | None = None,
        *,
        initial: Mapping[str, Any] | None = None,
        prefix: str = "",
    ):
        self.data: Mapping[str, Any] = data if data is not None else {}
        self.is_bound = data is not None
        self.prefix = prefix
        self.fields: dict[str, Field] = {}
        for cls in reversed(type(self).__mro__):
            for name, field in vars(cls).items():
                if isinstance(field, Field):
                    self.fields[name] = deepcopy(field)
                elif field is None:
                    self.fields.pop(name, None)
        self.initial = dict(initial or {})
        self.cleaned_data: dict[str, Any] = {}
        self._errors: dict[str, list[str]] = {}
        self._cleaned = False

    def add_prefix(self, name: str):
        return f"{self.prefix}-{name}" if self.prefix else name

    def value(self, name: str):
        field = self.fields[name]
        if self.is_bound and not field.disabled:
            return field.widget.value_from_data(self.data, self.add_prefix(name))
        return self.initial.get(name, field.initial)

    def add_error(self, name: str | None, error: str | ValidationError):
        if name is not None and name not in self.fields:
            raise KeyError(name)
        key = name or "__all__"
        self.errors.setdefault(key, []).append(str(error))
        self.cleaned_data.pop(key, None)

    def clean(self) -> dict[str, Any] | None:
        return self.cleaned_data

    def full_clean(self):
        self._errors.clear()
        self.cleaned_data.clear()
        self._cleaned = True
        if not self.is_bound or (
            self.empty_permitted
            and all(
                field.disabled or self.value(name) in ("", None, [])
                for name, field in self.fields.items()
            )
        ):
            return
        for name, field in self.fields.items():
            try:
                self.cleaned_data[name] = field.clean(self.value(name))
                if hook := getattr(self, f"clean_{name}", None):
                    self.cleaned_data[name] = hook()
            except ValidationError as exc:
                self.add_error(name, exc)
        try:
            cleaned = self.clean()
            if cleaned is not None:
                self.cleaned_data = cleaned
        except ValidationError as exc:
            self.add_error(None, exc)

    @property
    def errors(self):
        if not self._cleaned:
            self.full_clean()
        return self._errors

    def non_field_errors(self):
        return self.errors.get("__all__", [])

    def is_valid(self):
        return self.is_bound and not self.errors

    def __iter__(self):
        for name, field in self.fields.items():
            value = self.value(name)
            if isinstance(value, datetime) and (ctx := current.get(None)):
                value = ctx.local(value).strftime("%Y-%m-%d %H:%M")
            yield {
                "key": field.label or name,
                "name": self.add_prefix(name),
                "widget": field.widget,
                "kind": field.widget.kind,
                "val": "" if value is None else getattr(value, "value", value),
                "required": field.required and not self.empty_permitted,
                "readonly": field.disabled,
                "options": [(str(k), label) for k, label in field.choices],
                "option_colors": getattr(field.widget, "option_colors", {}),
                "errors": self.errors.get(name, []),
            }


def model_field(column: Any, widget: Any = None) -> Field:
    typ = column.type.python_type
    default = column.default
    options: dict[str, Any] = {
        "label": column.info.get("label") or "",
        "initial": default.arg if default is not None and default.is_scalar else None,
        "required": not column.nullable
        and default is None
        and column.server_default is None
        and typ is not bool,
        "widget": widget,
    }
    if issubclass(typ, Enum):
        options["choices"] = [(item.value, str(item.value)) for item in typ]
        return EnumField(typ, **options)
    if choices := column.info.get("choices"):
        return ChoiceField(choices=[(item, str(item)) for item in choices], **options)
    if typ is str:
        if widget is None and isinstance(column.type, Text):
            options["widget"] = Textarea
        field = CharField(max_length=column.type.length, **options)
        if column.nullable:
            field.empty_value = None
        return field
    types: dict[type, type[Field]] = {
        int: IntegerField,
        float: FloatField,
        Decimal: DecimalField,
        bool: BooleanField,
        date: DateField,
        datetime: DateTimeField,
    }
    if typ not in types:
        raise TypeError(f"Declare a field for {column.key}")
    return types[typ](**options)


class EnumField(ChoiceField):
    def __init__(self, enum: type[Enum], **kwargs: Any):
        super().__init__(**kwargs)
        self.enum = enum

    def clean(self, value: Any):
        key = super().clean(getattr(value, "value", value))
        return self.enum(key) if key is not None else None


class ModelForm(Form):
    class Meta:
        model: type[Model]
        fields: Sequence[str]
        widgets: dict[str, Any] = {}

    def __init__(
        self,
        data: Mapping[str, Any] | None = None,
        *,
        instance: Model | None = None,
        initial: Mapping[str, Any] | None = None,
        prefix: str = "",
    ):
        super().__init__(data, initial=initial, prefix=prefix)
        meta = self.Meta
        if not hasattr(meta, "fields") or isinstance(meta.fields, str):
            raise TypeError("Set Meta.fields to a list of editable column names")
        if instance is not None and not isinstance(instance, meta.model):
            raise TypeError("Unexpected model instance")
        self.instance = instance if instance is not None else meta.model()
        columns = inspect(meta.model).columns
        self._columns: dict[str, Any] = {}
        declared = self.fields
        self.fields = {}
        for name in meta.fields:
            column = columns[name]
            if column.primary_key or column.info.get("readonly") or column.computed is not None:
                raise ValueError(f"{name} is not editable")
            self._columns[name] = column
            widget = getattr(meta, "widgets", {}).get(name)
            self.fields[name] = declared.get(name) or model_field(column, widget)
            if instance is not None:
                self.initial.setdefault(name, getattr(instance, name))
        self.fields.update(declared)

    def save(self, session: AsyncSession | None = None):
        """Apply validated data and optionally stage the instance in the caller's transaction."""
        if not self.is_valid() or (self.empty_permitted and not self.cleaned_data):
            raise ValueError("Cannot save an unbound or invalid form")
        for name, column in self._columns.items():
            if name not in self.cleaned_data or self.fields[name].disabled:
                continue
            if (column.default is not None or column.server_default is not None) and (
                self.value(name) in ("", None) and column.type.python_type is not bool
            ):
                continue
            setattr(self.instance, name, self.cleaned_data[name])
        if session is not None:
            session.add(self.instance)
        return self.instance


class BulkForm:
    template_name = "bulk.html"
    selection_name = "_selected"

    async def context(self, ctx: Context, rows: list[Any], available: Any) -> dict[str, Any]:
        """Build the intermediate form from selected rows and the permitted query."""
        view = ctx.spec.view
        choices = await ctx.db.scalars(available.order_by(view.model.id))
        return {
            "picker": {
                "name": self.selection_name,
                "label": view.label or view.model.__name__,
                "value": {str(row.id): row for row in rows},
            },
            "options": [(str(row.id), str(row)) for row in choices],
        }

    async def clean(self, ctx: Context, rows: list[Any]) -> dict[str, Any]:
        """Validate submitted fields and return keyword arguments for the handler."""
        return {}


class FormSet:
    form: ClassVar[type[Form]]
    extra = 1
    min_num = 0
    max_num = 1000

    def __init__(
        self,
        data: Mapping[str, Any] | None = None,
        *,
        initial: Sequence[Mapping[str, Any]] = (),
        prefix: str = "form",
    ):
        self.is_bound = data is not None
        self.forms: list[Form] = []
        self._errors: list[str] = []
        self._validated = False
        initial_count = len(initial)
        total = min(max(initial_count, self.min_num) + self.extra, self.max_num)
        if initial_count > self.max_num:
            raise ValueError("Too many initial forms")
        if data is not None:
            try:
                total = int(str(data[f"{prefix}-TOTAL_FORMS"]))
                count = int(str(data[f"{prefix}-INITIAL_FORMS"]))
                if count != initial_count or not count <= total <= self.max_num:
                    raise ValueError
            except (ValueError, KeyError):
                self._errors.append("Invalid form count.")
                total = 0
        self.management_form = {
            f"{prefix}-TOTAL_FORMS": total,
            f"{prefix}-INITIAL_FORMS": initial_count,
        }
        for index in range(total):
            row = initial[index] if index < initial_count else None
            form = self.form(data, initial=row, prefix=f"{prefix}-{index}")
            if index >= max(initial_count, self.min_num):
                form.empty_permitted = True
            self.forms.append(form)

    def __iter__(self):
        return iter(self.forms)

    def clean(self) -> None:
        """Raise ValidationError for constraints spanning multiple rows."""

    @property
    def errors(self):
        errors = [form.errors for form in self.forms]
        if self.is_bound and not self._validated:
            self._validated = True
            if len(self.forms) < self.min_num and not self._errors:
                self._errors.append("Too few forms.")
            if not any(errors) and not self._errors:
                try:
                    self.clean()
                except ValidationError as exc:
                    self._errors.append(str(exc))
        return errors

    def non_form_errors(self):
        _ = self.errors
        return self._errors

    def is_valid(self):
        return self.is_bound and not any(self.errors) and not self._errors

    @property
    def cleaned_data(self):
        if not self.is_valid():
            raise ValueError("Formset is unbound or invalid")
        return [form.cleaned_data for form in self.forms]


def formset_factory(
    form: type[Form],
    *,
    extra: int = 1,
    min_num: int = 0,
    max_num: int = 1000,
    formset: type[FormSet] = FormSet,
) -> type[FormSet]:
    if extra < 0 or not 0 <= min_num <= max_num:
        raise ValueError("Invalid formset limits")
    return type(
        f"{form.__name__}FormSet",
        (formset,),
        {
            "form": form,
            "extra": extra,
            "min_num": min_num,
            "max_num": max_num,
        },
    )
