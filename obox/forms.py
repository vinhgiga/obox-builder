from __future__ import annotations

import enum
import inspect
import re
from collections.abc import Callable, Mapping, Sequence
from copy import copy
from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, ClassVar, cast

from sqlalchemy import Text as SAText
from sqlalchemy import inspect as sa_inspect

from . import ui
from .db import Choices, Model
from .fieldtypes import decode_pk, field_type_for, pk_columns, pk_condition
from .i18n import gettext_noop, normalize_nfc
from .uploads import is_attachment

if TYPE_CHECKING:
    from .core import Context

__all__ = [
    "BooleanField",
    "CharField",
    "ChoiceField",
    "DateField",
    "DateTimeField",
    "DecimalField",
    "EmailField",
    "Field",
    "FileField",
    "FloatField",
    "Form",
    "FormError",
    "InlineFormSet",
    "IntegerField",
    "ModelChoiceField",
    "ModelForm",
    "ModelMultipleChoiceField",
    "MultipleChoiceField",
    "TextField",
]

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class FormError(ValueError):
    """Raised inside clean_<field>() or clean() to report a form validation error."""

    def __init__(self, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.field = field


def _is_empty(raw: Any) -> bool:
    return raw is None or (isinstance(raw, str) and raw.strip() == "")


def _extract_list(data: Mapping[str, Any], name: str, *, normalize: bool = False) -> list[str]:
    if getlist := getattr(data, "getlist", None):
        raw_items = [str(v) for v in getlist(name) if v != ""]
    else:
        val = data.get(name)
        if val is None or val == "":
            return []
        raw_items = (
            [str(v) for v in cast("Sequence[Any]", val) if v != ""]
            if isinstance(val, (list, tuple))
            else [str(val)]
        )
    return [normalize_nfc(v) for v in raw_items] if normalize else raw_items


@dataclass(kw_only=True)
class Field:
    """Declarative form field with default widget, parsing, and async validation (§13)."""

    default_widget: ClassVar[type[ui.Component]] = ui.TextInput

    name: str = ""
    label: str | None = None
    help_text: str = ""
    required: bool = True
    initial: Any = None
    default: Any = None
    readonly: bool = False
    hidden: bool = False
    widget: ui.Component | type[ui.Component] | None = None
    validators: Sequence[Callable[..., Any]] = dc_field(default_factory=list[Callable[..., Any]])
    placeholder: str = ""
    depends_on: Sequence[str] = dc_field(default_factory=list[str])
    show_if: Mapping[str, Any] | None = None

    def __set_name__(self, owner: type[Any], name: str) -> None:
        self.name = name

    def get_widget(self) -> ui.Component:
        if isinstance(self.widget, ui.Component):
            return self.widget
        if isinstance(self.widget, type):
            return self.widget(self.label or self.name)
        return self.default_widget(self.label or self.name)

    def resolve_initial(self, ctx: Context | None = None) -> Any:
        if ctx is not None and (from_qs := ctx.params.get(f"initial.{self.name}")) is not None:
            return from_qs
        val = self.initial if self.initial is not None else self.default
        return val() if callable(val) else val

    def extract_raw(self, data: Mapping[str, Any], name: str) -> Any:
        val = data.get(name, "")
        return normalize_nfc(val) if isinstance(val, str) else val

    async def parse(self, raw: Any, ctx: Context | None = None) -> Any:
        if _is_empty(raw):
            if self.required:
                raise FormError(gettext_noop("This field is required."))
            return None
        return raw.strip() if isinstance(raw, str) else raw

    async def validate(self, value: Any, ctx: Context | None = None) -> Any:
        for validator in self.validators:
            res = validator(value)
            if inspect.isawaitable(res):
                await res
        return value


@dataclass(kw_only=True)
class CharField(Field):
    min_length: int | None = None
    max_length: int | None = None
    strip: bool = True

    async def parse(self, raw: Any, ctx: Context | None = None) -> str | None:
        text = str(raw) if raw is not None else ""
        if self.strip:
            text = text.strip()
        if not text:
            if self.required:
                raise FormError(gettext_noop("This field is required."))
            return "" if self.default == "" else None
        if self.min_length is not None and len(text) < self.min_length:
            raise FormError(f"Must be at least {self.min_length} characters.")
        if self.max_length is not None and len(text) > self.max_length:
            raise FormError(f"Must be at most {self.max_length} characters.")
        return text


class TextField(CharField):
    default_widget = ui.Textarea


class EmailField(CharField):
    async def parse(self, raw: Any, ctx: Context | None = None) -> str | None:
        val = await super().parse(raw, ctx)
        if val and not _EMAIL_RE.match(val):
            raise FormError(gettext_noop("Enter a valid email address."))
        return val


@dataclass(kw_only=True)
class _NumberField(Field):
    default_widget: ClassVar[type[ui.Component]] = ui.NumberInput
    python_type: ClassVar[type[Any]] = int
    error_message: ClassVar[str] = gettext_noop("Enter a valid number.")

    min_value: Any = None
    max_value: Any = None

    async def parse(self, raw: Any, ctx: Context | None = None) -> Any:
        if _is_empty(raw):
            if self.required:
                raise FormError(gettext_noop("This field is required."))
            return None
        try:
            loc = ctx.locale if ctx is not None else None
            if self.python_type is int and loc is not None and isinstance(raw, str):
                dec = loc.parse_decimal(raw)
                if dec != int(dec):
                    raise ValueError("not an integer")
                val: Any = int(dec)
            else:
                val = field_type_for(self.python_type).parse(raw, loc)
        except (ValueError, InvalidOperation) as exc:
            raise FormError(self.error_message) from exc
        if self.min_value is not None and val < self.min_value:
            raise FormError(f"Must be at least {self.min_value}.")
        if self.max_value is not None and val > self.max_value:
            raise FormError(f"Must be at most {self.max_value}.")
        return val


class IntegerField(_NumberField):
    python_type = int
    error_message = gettext_noop("Enter a valid integer.")


class FloatField(_NumberField):
    python_type = float


class DecimalField(_NumberField):
    python_type = Decimal
    error_message = gettext_noop("Enter a valid decimal number.")


@dataclass(kw_only=True)
class BooleanField(Field):
    default_widget: ClassVar[type[ui.Component]] = ui.Checkbox
    required: bool = False

    async def parse(self, raw: Any, ctx: Context | None = None) -> bool:
        val = bool(field_type_for(bool).parse(raw, None))
        if self.required and not val:
            raise FormError(gettext_noop("This field is required."))
        return val


class _TemporalField(Field):
    default_widget: ClassVar[type[ui.Component]] = ui.DatePickerInput
    python_type: ClassVar[type[Any]] = date
    error_message: ClassVar[str] = gettext_noop("Enter a valid date.")

    async def parse(self, raw: Any, ctx: Context | None = None) -> Any:
        if _is_empty(raw):
            if self.required:
                raise FormError(gettext_noop("This field is required."))
            return None
        try:
            return field_type_for(self.python_type).parse(raw, ctx.locale if ctx else None)
        except ValueError as exc:
            raise FormError(self.error_message) from exc


class DateField(_TemporalField):
    python_type = date
    error_message = gettext_noop("Enter a valid date.")


class DateTimeField(_TemporalField):
    python_type = datetime
    error_message = gettext_noop("Enter a valid date and time.")


@dataclass(kw_only=True)
class ChoiceField(Field):
    default_widget: ClassVar[type[ui.Component]] = ui.Select

    choices: Sequence[Any] | Mapping[str, str] | type[enum.Enum] = ()
    enum_type: type[enum.Enum] | None = None

    def get_options(self) -> list[tuple[str, str]]:
        if isinstance(self.choices, type):
            if issubclass(self.choices, Choices):
                return self.choices.options()
            return [(str(m.value), str(m.value)) for m in self.choices]
        if isinstance(self.choices, Mapping):
            return [(str(k), str(v)) for k, v in self.choices.items()]
        opts: list[tuple[str, str]] = []
        for item in self.choices:
            if isinstance(item, tuple):
                tup = cast("tuple[Any, ...]", item)
                opts.append((str(tup[0]), str(tup[1])) if len(tup) == 2 else (str(tup), str(tup)))
            else:
                opts.append((str(item), str(item)))
        return opts

    async def parse(self, raw: Any, ctx: Context | None = None) -> Any:
        if _is_empty(raw):
            if self.required:
                raise FormError(gettext_noop("This field is required."))
            return None
        val = str(raw).strip()
        allowed = {k for k, _ in self.get_options()}
        if allowed and val not in allowed:
            raise FormError(gettext_noop("Select a valid choice."))
        if self.enum_type is not None:
            return self.enum_type(val)
        return self.choices(val) if isinstance(self.choices, type) else val


class MultipleChoiceField(ChoiceField):
    default_widget = ui.MultiSelect

    def extract_raw(self, data: Mapping[str, Any], name: str) -> list[str]:
        return _extract_list(data, name, normalize=True)

    async def parse(self, raw: Any, ctx: Context | None = None) -> list[Any]:
        items: list[Any] = (
            list(cast("Sequence[Any]", raw))
            if isinstance(raw, (list, tuple))
            else ([raw] if raw else [])
        )
        if not items:
            if self.required:
                raise FormError(gettext_noop("This field is required."))
            return []
        allowed = {k for k, _ in self.get_options()}
        if allowed and any(str(item) not in allowed for item in items):
            raise FormError(gettext_noop("Select valid choices."))
        return items


@dataclass(kw_only=True)
class ModelChoiceField(Field):
    default_widget: ClassVar[type[ui.Component]] = ui.Select

    model: type[Model]
    queryset: Any = None

    async def parse(self, raw: Any, ctx: Context | None = None) -> Any:
        if _is_empty(raw):
            if self.required:
                raise FormError(gettext_noop("This field is required."))
            return None
        try:
            pk = decode_pk(self.model, str(raw).strip())[0]
            cond = pk_condition(self.model, pk)
        except (ValueError, TypeError) as exc:
            raise FormError(gettext_noop("Select a valid record.")) from exc
        if ctx is not None:
            stmt = self.queryset if self.queryset is not None else ctx.q(self.model)
            if await ctx.db.scalar(stmt.where(cond)) is None:
                raise FormError(gettext_noop("Select a valid record."))
        return pk


class ModelMultipleChoiceField(ModelChoiceField):
    default_widget = ui.MultiSelect

    def extract_raw(self, data: Mapping[str, Any], name: str) -> list[str]:
        return _extract_list(data, name)

    async def parse(self, raw: Any, ctx: Context | None = None) -> list[Any]:
        items: list[Any] = (
            list(cast("Sequence[Any]", raw))
            if isinstance(raw, (list, tuple))
            else ([raw] if raw else [])
        )
        if not items:
            if self.required:
                raise FormError(gettext_noop("This field is required."))
            return []
        parsed: list[Any] = []
        for item in items:
            try:
                parsed.append(decode_pk(self.model, str(item).strip())[0])
            except (ValueError, TypeError) as exc:
                raise FormError(gettext_noop("Select valid records.")) from exc
        if ctx is not None:
            stmt = self.queryset if self.queryset is not None else ctx.q(self.model)
            pk_col = pk_columns(self.model)[0]
            found = set(
                await ctx.db.scalars(stmt.with_only_columns(pk_col).where(pk_col.in_(parsed)))
            )
            if found != set(parsed):
                raise FormError(gettext_noop("Select valid records."))
        return parsed


@dataclass(kw_only=True)
class FileField(Field):
    default_widget: ClassVar[type[ui.Component]] = ui.FileInput
    required: bool = False

    async def parse(self, raw: Any, ctx: Context | None = None) -> Any:
        if not raw and self.required:
            raise FormError(gettext_noop("This field is required."))
        return raw


_SCALAR_FIELDS: dict[type[Any], type[Field]] = {
    bool: BooleanField,
    int: IntegerField,
    float: FloatField,
    Decimal: DecimalField,
    datetime: DateTimeField,
    date: DateField,
}


def _field_from_column(model: type[Model], col_name: str, *, widget: Any = None) -> Field:
    column = sa_inspect(model).columns[col_name]
    typ = column.type.python_type
    common: dict[str, Any] = {
        "name": col_name,
        "label": column.info.get("label") or col_name.replace("_", " ").capitalize(),
        "help_text": column.info.get("help_text") or "",
        "required": not column.nullable and column.default is None and typ is not bool,
        "default": getattr(column.default, "arg", None) if column.default is not None else None,
        "readonly": bool(column.primary_key or column.info.get("readonly")),
        "hidden": bool(column.info.get("hidden")),
        "widget": widget,
    }
    if column.foreign_keys:
        target_table = next(iter(column.foreign_keys)).column.table.name
        target_model = next(
            (m.class_ for m in Model.registry.mappers if m.class_.__tablename__ == target_table),
            None,
        )
        if target_model is not None:
            return ModelChoiceField(model=target_model, **common)
    if issubclass(typ, enum.Enum):
        return ChoiceField(choices=typ, enum_type=typ, **common)
    if column.info.get("choices"):
        return ChoiceField(choices=column.info["choices"], **common)
    if field_cls := _SCALAR_FIELDS.get(typ):
        if typ is bool:
            common["required"] = False
        return field_cls(**common)
    if isinstance(column.type, SAText):
        return TextField(**common)
    return CharField(max_length=getattr(column.type, "length", None), **common)


class Form:
    """Declarative standalone async form with validation, layout, and error retention (§13)."""

    template_name: ClassVar[str | None] = None
    layout: ClassVar[ui.LayoutNode | None] = None
    widgets: ClassVar[dict[str, Any]] = {}
    readonly_fields: ClassVar[list[str]] = []
    hidden_fields: ClassVar[list[str]] = []

    def __init__(
        self,
        data: Mapping[str, Any] | None = None,
        *,
        initial: Mapping[str, Any] | None = None,
        prefix: str = "",
        ctx: Context | None = None,
    ) -> None:
        self.data = data
        self.is_bound = data is not None
        self.initial = dict(initial) if initial else {}
        self.prefix = prefix
        self.ctx = ctx
        self.form_fields: dict[str, Field] = self._collect_fields()
        self.fields: dict[str, Field] = self.form_fields
        self.cleaned_data: dict[str, Any] = {}
        self.errors: dict[str, list[str]] = {}
        self.non_field_errors: list[str] = []
        self.bound_data: dict[str, Any] = {}

    def _collect_fields(self) -> dict[str, Field]:
        collected: dict[str, Field] = {}
        for cls in reversed(type(self).__mro__):
            for name, value in vars(cls).items():
                if isinstance(value, Field):
                    f = copy(value)
                    f.name = name
                    if name in self.widgets and f.widget is None:
                        f.widget = self.widgets[name]
                    if name in self.readonly_fields:
                        f.readonly = True
                    if name in self.hidden_fields:
                        f.hidden = True
                    collected[name] = f
        return collected

    def field_key(self, name: str) -> str:
        return f"{self.prefix}{name}"

    def add_error(self, field_name: str | None, message: str) -> None:
        if field_name is None or field_name not in self.fields:
            self.non_field_errors.append(message)
        else:
            self.errors.setdefault(field_name, []).append(message)

    def value_for(self, name: str) -> Any:
        """Return submitted input on validation failure, or initial value otherwise (UC13.6)."""
        if self.is_bound and name in self.bound_data:
            return self.bound_data[name]
        if name in self.initial:
            return self.initial[name]
        if name in self.fields:
            return self.fields[name].resolve_initial(self.ctx)
        return ""

    async def clean(self) -> dict[str, Any] | None:
        return self.cleaned_data

    async def is_valid(self) -> bool:
        if not self.is_bound or self.data is None:
            return False
        self.cleaned_data = {}
        self.errors = {}
        self.non_field_errors = []
        self.bound_data = {}

        for name, field_obj in self.fields.items():
            # Server enforces read-only and hidden fields: ignore tampered submissions (UC13.10)
            if field_obj.readonly or field_obj.hidden:
                self.cleaned_data[name] = self.initial.get(
                    name, field_obj.resolve_initial(self.ctx)
                )
                continue
            raw = field_obj.extract_raw(self.data, self.field_key(name))
            self.bound_data[name] = raw
            try:
                parsed = await field_obj.parse(raw, self.ctx)
                parsed = await field_obj.validate(parsed, self.ctx)
                if callable(cleaner := getattr(self, f"clean_{name}", None)):
                    res = cleaner(parsed)
                    parsed = await res if inspect.isawaitable(res) else res
                self.cleaned_data[name] = parsed
            except FormError as exc:
                self.add_error(exc.field or name, exc.message)
            except ValueError as exc:
                self.add_error(name, str(exc))

        if not self.errors:
            try:
                res = self.clean()
                cleaned = await res if inspect.isawaitable(res) else res
                if isinstance(cleaned, dict):
                    self.cleaned_data = cleaned
            except FormError as exc:
                self.add_error(exc.field, exc.message)
            except ValueError as exc:
                self.add_error(None, str(exc))

        return not self.errors and not self.non_field_errors


class ModelForm(Form):
    """Model-backed form supporting `class ItemForm(ModelForm, model=Item):` (§13)."""

    model: ClassVar[type[Model]]
    fields: Any = None
    exclude: ClassVar[list[str]] = []

    def __init_subclass__(cls, model: type[Model] | None = None, **kw: Any) -> None:
        super().__init_subclass__(**kw)
        if model is not None:
            cls.model = model

    @classmethod
    def for_model(
        cls,
        model: type[Model],
        *,
        fields: Sequence[str] | None = None,
        readonly_fields: Sequence[str] = (),
        widgets: Mapping[str, Any] | None = None,
    ) -> type[ModelForm]:
        """Build a ModelForm subclass dynamically for views without an explicit form_class."""
        return type(
            f"{model.__name__}AutoForm",
            (cls,),
            {
                "model": model,
                "fields": list(fields) if fields is not None else None,
                "readonly_fields": list(readonly_fields),
                "widgets": dict(widgets or {}),
            },
        )

    def __init__(
        self,
        data: Mapping[str, Any] | None = None,
        *,
        instance: Model | None = None,
        initial: Mapping[str, Any] | None = None,
        prefix: str = "",
        ctx: Context | None = None,
    ) -> None:
        self.instance = instance
        merged_initial: dict[str, Any] = {}
        if instance is not None:
            for col in sa_inspect(type(instance)).columns:
                if col.key in instance.__dict__:
                    merged_initial[col.key] = getattr(instance, col.key)
        if initial:
            merged_initial.update(initial)
        super().__init__(data, initial=merged_initial, prefix=prefix, ctx=ctx)

    def _collect_fields(self) -> dict[str, Field]:
        model = getattr(type(self), "model", None)
        collected: dict[str, Field] = {}
        if model is not None:
            mapper = sa_inspect(model)
            declared_fields: Sequence[str] | None = None
            for base_cls in type(self).__mro__:
                if base_cls is ModelForm:
                    break
                if "fields" in vars(base_cls):
                    declared_fields = cast("Sequence[str] | None", vars(base_cls)["fields"])
                    break
            names = (
                list(declared_fields)
                if declared_fields is not None
                else [
                    c.key
                    for c in mapper.columns
                    if c.key != "id" and not c.info.get("hidden") and c.key not in self.exclude
                ]
            )
            for name in names:
                if name in self.exclude:
                    continue
                if is_attachment(model, name):
                    collected[name] = FileField(
                        name=name,
                        label=name.replace("_", " ").capitalize(),
                        widget=self.widgets.get(name) or ui.Dropzone,
                    )
                elif name in mapper.columns:
                    collected[name] = _field_from_column(model, name, widget=self.widgets.get(name))
                elif f"{name}_id" in mapper.columns:
                    col_field = _field_from_column(
                        model, f"{name}_id", widget=self.widgets.get(name)
                    )
                    col_field.name = name
                    collected[name] = col_field
        collected.update(super()._collect_fields())
        for name, field_obj in collected.items():
            if name in self.readonly_fields:
                field_obj.readonly = True
            if name in self.hidden_fields:
                field_obj.hidden = True
        return collected

    def writable_data(self) -> dict[str, Any]:
        """Return only editable listed field values mapped to model column names (UC13.10)."""
        model = getattr(type(self), "model", None)
        mapper = sa_inspect(model) if model is not None else None
        out: dict[str, Any] = {}
        for name, field_obj in self.form_fields.items():
            if field_obj.readonly or field_obj.hidden or isinstance(field_obj, FileField):
                continue
            if name not in self.cleaned_data:
                continue
            target_col = (
                f"{name}_id"
                if mapper is not None
                and name not in mapper.columns
                and f"{name}_id" in mapper.columns
                else name
            )
            out[target_col] = self.cleaned_data[name]
        return out

    async def save(self, *, commit: bool = False) -> Model:
        """Persist changes through the model's ModelService (§6, §13)."""
        from .services import get_service

        if self.ctx is None:
            raise RuntimeError("ModelForm.save() requires ctx=")
        service = get_service(type(self).model, ctx=self.ctx)
        payload = self.writable_data()
        if self.instance is not None and getattr(self.instance, "id", None) is not None:
            obj = await service.update(self.instance, payload, ctx=self.ctx)
        else:
            obj = await service.create(payload, ctx=self.ctx, obj=self.instance)
            self.instance = obj
        if commit:
            await self.ctx.db.commit()
        return obj


class InlineFormSet:
    """One-to-many inline child formset helper (UC13.8)."""

    def __init__(
        self,
        form_class: type[ModelForm],
        *,
        relation: str,
        parent: Model,
        data: Mapping[str, Any] | None = None,
        ctx: Context | None = None,
    ) -> None:
        self.form_class = form_class
        self.relation = relation
        self.parent = parent
        self.data = data
        self.ctx = ctx
        self.forms: list[ModelForm] = []
        self.deleted_instances: list[Model] = []
        self._build_forms()

    def _build_forms(self) -> None:
        for idx, child in enumerate(list(getattr(self.parent, self.relation, ()) or ())):
            prefix = f"{self.relation}-{idx}-"
            if self.data is not None and self.data.get(prefix + "delete"):
                self.deleted_instances.append(child)
                continue
            self.forms.append(
                self.form_class(self.data, instance=child, prefix=prefix, ctx=self.ctx)
            )
        if self.data is not None:
            for key in self.data:
                if key.startswith(f"{self.relation}-new-") and key.endswith("-id"):
                    prefix = key[:-2]
                    if not self.data.get(prefix + "delete"):
                        self.forms.append(
                            self.form_class(
                                self.data,
                                instance=self.form_class.model(),
                                prefix=prefix,
                                ctx=self.ctx,
                            )
                        )

    async def is_valid(self) -> bool:
        ok = True
        for form in self.forms:
            if not await form.is_valid():
                ok = False
        return ok
