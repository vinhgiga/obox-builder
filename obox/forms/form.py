"""Unified field system, ChoiceSource, Form, and ModelForm (§3.5, §13)."""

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
from functools import partial
from typing import TYPE_CHECKING, Any, ClassVar, cast

from sqlalchemy import Text as SAText
from sqlalchemy import inspect as sa_inspect
from starlette.exceptions import HTTPException

from obox.data.codecs import Codec, decode_pk, field_type_for, pk_columns
from obox.data.filters import Query, field_label, loaders, path, where
from obox.data.model import Choices, Model, is_attachment
from obox.data.service import get_service
from obox.infra.i18n import gettext_noop, normalize_nfc
from obox.ui import widgets as ui
from obox.ui.widgets import (
    attr_value,
    choice_text,
    load_tree_nodes,
    search_autocomplete,
    tree_values,
)

if TYPE_CHECKING:
    from obox.core.context import Context

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class FormError(ValueError):
    def __init__(self, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.message, self.field = message, field


def _is_empty(raw: Any) -> bool:
    return raw is None or (isinstance(raw, str) and not raw.strip())


def _extract_list(data: Mapping[str, Any], name: str, *, normalize: bool = False) -> list[str]:
    if getlist := getattr(data, "getlist", None):
        raw_items = [str(v) for v in getlist(name) if v != ""]
    else:
        val = data.get(name)
        if val in (None, ""):
            return []
        raw_items = (
            [str(v) for v in cast("Sequence[Any]", val) if v != ""]
            if isinstance(val, (list, tuple))
            else [str(val)]
        )
    return [normalize_nfc(v) for v in raw_items] if normalize else raw_items


def _as_list(raw: Any, *, required: bool) -> list[Any]:
    items = (
        list(cast("Sequence[Any]", raw))
        if isinstance(raw, (list, tuple))
        else ([raw] if raw else [])
    )
    if not items and required:
        raise FormError(gettext_noop("This field is required."))
    return items


class ChoiceSource:
    """Option loader and validator replacing choices, multi_choices, autocomplete, and trees."""

    async def options(
        self, ctx: Context | None, term: str | None = None
    ) -> tuple[list[tuple[Any, str]], list[dict[str, Any]], bool]:
        return [], [], False

    async def validate(self, ctx: Context | None, values: Sequence[str]) -> bool:
        return True

    def labels(self) -> dict[str, str]:
        return {}

    def colors(self) -> dict[str, str]:
        return {}


class StaticSource(ChoiceSource):
    def __init__(
        self, choices: Sequence[Any] | Mapping[str, str] | type[enum.Enum], *, tree: bool = False
    ) -> None:
        self.choices, self.tree = choices, tree

    def flat_options(self) -> list[tuple[str, str]]:
        c = self.choices
        if isinstance(c, type):
            return (
                c.options() if issubclass(c, Choices) else [(str(m.value), str(m.value)) for m in c]
            )
        if isinstance(c, Mapping):
            return [(str(k), str(v)) for k, v in c.items()]
        return [
            (str(t[0]), str(t[1]))
            if isinstance(x, tuple) and len(t := cast("tuple[Any, ...]", x)) == 2
            else (str(cast("object", x)), str(cast("object", x)))
            for x in c
        ]

    def labels(self) -> dict[str, str]:
        return (
            dict(self.choices.options())
            if isinstance(self.choices, type) and issubclass(self.choices, Choices)
            else {}
        )

    def colors(self) -> dict[str, str]:
        return (
            dict(self.choices.colors())
            if isinstance(self.choices, type) and issubclass(self.choices, Choices)
            else {}
        )

    async def options(
        self, ctx: Context | None, term: str | None = None
    ) -> tuple[list[tuple[Any, str]], list[dict[str, Any]], bool]:
        opts = self.flat_options()
        return (
            ([], [{"value": k, "label": v} for k, v in opts], False)
            if self.tree
            else (opts, [], False)
        )

    async def validate(self, ctx: Context | None, values: Sequence[str]) -> bool:
        allowed = {k for k, _ in self.flat_options()}
        return not allowed or all(str(v) in allowed for v in values)


class TreeSource(ChoiceSource):
    def __init__(self, nodes: Any) -> None:
        self._nodes = nodes

    async def _resolve(self, ctx: Context | None) -> list[dict[str, Any]]:
        if callable(self._nodes):
            if ctx is None:
                return []
            res = self._nodes(ctx, ctx.queryset)
            res = await res if inspect.isawaitable(res) else res
            return list(cast("Sequence[dict[str, Any]]", res or ()))
        return list(cast("Sequence[dict[str, Any]]", self._nodes or ()))

    async def options(
        self, ctx: Context | None, term: str | None = None
    ) -> tuple[list[tuple[Any, str]], list[dict[str, Any]], bool]:
        return [], await self._resolve(ctx), False

    async def validate(self, ctx: Context | None, values: Sequence[str]) -> bool:
        allowed = tree_values(await self._resolve(ctx))
        return all(str(v) in allowed for v in values)


class ModelSource(ChoiceSource):
    def __init__(
        self,
        model: type[Model],
        *,
        queryset: Any = None,
        widget: Any = None,
        strict_perm: bool = False,
        multiple: bool = False,
    ) -> None:
        self.model, self.queryset, self.widget = model, queryset, widget
        self.strict_perm, self.multiple = strict_perm, multiple

    async def _base_stmt(self, ctx: Context) -> Any:
        if self.strict_perm:
            spec = ctx.reg.find(self.model, "grid")
            if not spec:
                raise HTTPException(403)
            ctx.require(spec.perm)
        stmt = self.queryset if self.queryset is not None else ctx.q(self.model)
        if widget_where := getattr(self.widget, "where", None):
            cond = widget_where(ctx, stmt) if callable(widget_where) else widget_where
            if inspect.isawaitable(cond):
                cond = await cond
            stmt = stmt.where(where(self.model, cond, ctx))
        return stmt

    async def options(
        self, ctx: Context | None, term: str | None = None
    ) -> tuple[list[tuple[Any, str]], list[dict[str, Any]], bool]:
        if ctx is None:
            return [], [], False
        base_stmt, text, w = (
            await self._base_stmt(ctx),
            getattr(self.widget, "text", None),
            self.widget,
        )
        if term is not None:
            min_c = getattr(w, "min_chars", ui.Autocomplete.min_chars)
            lim = getattr(w, "limit", ui.Autocomplete.limit)
            matches = (
                await search_autocomplete(
                    ctx, self.model, term, text=text, limit=lim, base=base_stmt
                )
                if len(term) >= min_c
                else []
            )
            return [(v, str(lbl)) for v, lbl in matches], [], True
        if isinstance(w, ui.TreeSelect):
            return (
                [],
                await load_tree_nodes(
                    ctx, self.model, w.group_columns(), text=text, base=base_stmt
                ),
                False,
            )
        if self.multiple:
            q = Query(self.model, order_by=[text, "id"] if text else ["id"]).compile(
                ctx, base=base_stmt
            )
            if text:
                q = q.options(*loaders(self.model, [text]))
            return (
                [
                    (str(x.id), choice_text(attr_value(x, text)) if text else str(x))
                    for x in await ctx.db.scalars(q)
                ],
                [],
                False,
            )
        limit = ctx.settings.FK_AUTOCOMPLETE_THRESHOLD
        cache: Any = ("choices", self.model, id(w) if (getattr(w, "where", None) or text) else None)
        if cache not in ctx.memo:
            stmt = base_stmt.order_by(self.model.id).limit(limit + 1)
            if text:
                stmt = stmt.options(*loaders(self.model, [text]))
            ctx.memo[cache] = [
                (str(x.id), choice_text(attr_value(x, text)) if text else str(x))
                for x in await ctx.db.scalars(stmt)
            ]
        opts = ctx.memo[cache]
        remote = len(opts) > limit or isinstance(w, ui.Autocomplete) or w is ui.Autocomplete
        return ([] if remote else opts), [], remote

    async def validate(self, ctx: Context | None, values: Sequence[str]) -> bool:
        if not values:
            return True
        try:
            pks = [decode_pk(self.model, str(v).strip())[0] for v in values]
        except (ValueError, TypeError):
            return False
        if any(isinstance(pk, int) and (pk < 0 or pk > 2**31 - 1) for pk in pks):
            return False
        if ctx is None:
            return True
        base_stmt, pk_col = await self._base_stmt(ctx), pk_columns(self.model)[0]
        with ctx.db.no_autoflush:
            found = set(
                await ctx.db.scalars(base_stmt.with_only_columns(pk_col).where(pk_col.in_(pks)))
            )
        return found == set(pks)


@dataclass(kw_only=True)
class Field:
    """Single declarative field definition powering Form, ModelForm, and record views (§3.5)."""

    default_widget: ClassVar[type[ui.Component]] = ui.TextInput

    name: str = ""
    python_type: type[Any] = str
    codec: Codec | None = None
    label: str | None = None
    help_text: str = ""
    required: bool = True
    initial: Any = None
    default: Any = None
    readonly: bool = False
    hidden: bool = False
    widget: ui.Component | type[ui.Component] | None = None
    source: ChoiceSource | None = None
    multiple: bool = False
    is_file: bool = False
    column: Any = None
    validators: Sequence[Callable[..., Any]] = dc_field(default_factory=list[Callable[..., Any]])
    placeholder: str = ""
    min_length: int | None = None
    max_length: int | None = None
    strip: bool = True
    min_value: Any = None
    max_value: Any = None
    pattern: re.Pattern[str] | None = None
    pattern_message: str = gettext_noop("Enter a valid value.")
    error_message: str | None = None
    depends_on: Sequence[str] = dc_field(default_factory=list[str])
    show_if: Mapping[str, Any] | None = None

    def __set_name__(self, owner: type[Any], name: str) -> None:
        self.name = name

    @property
    def active_codec(self) -> Codec:
        return self.codec or field_type_for(self.python_type)

    def get_widget(self) -> ui.Component:
        if isinstance(self.widget, ui.Component):
            return self.widget
        cls = self.widget if isinstance(self.widget, type) else self.default_widget
        return cls(self.label or self.name)

    def resolve_initial(self, ctx: Context | None = None) -> Any:
        if ctx is not None and (from_qs := ctx.params.get(f"initial.{self.name}")) is not None:
            return from_qs
        val = self.initial if self.initial is not None else self.default
        return val() if callable(val) else val

    def extract_raw(self, data: Mapping[str, Any], name: str) -> Any:
        if self.multiple:
            return _extract_list(data, name, normalize=not isinstance(self.source, ModelSource))
        val = data.get(name, "")
        return normalize_nfc(val) if isinstance(val, str) else val

    def _parse_scalar(self, raw: Any, ctx: Context | None) -> Any:
        if isinstance(self.source, ModelSource):
            return decode_pk(self.source.model, str(raw).strip())[0]
        if self.python_type is str:
            text = normalize_nfc(str(raw)).strip() if self.strip else normalize_nfc(str(raw))
            if self.min_length is not None and len(text) < self.min_length:
                raise FormError(f"Must be at least {self.min_length} characters.")
            if self.max_length is not None and len(text) > self.max_length:
                raise FormError(f"Must be at most {self.max_length} characters.")
            if self.pattern is not None and not self.pattern.match(text):
                raise FormError(self.pattern_message)
            return text
        try:
            val = self.active_codec.parse(raw, ctx.locale if ctx is not None else None)
        except (ValueError, OverflowError, InvalidOperation) as exc:
            raise FormError(self.error_message or gettext_noop("Enter a valid value.")) from exc
        if self.min_value is not None and val < self.min_value:
            raise FormError(f"Must be at least {self.min_value}.")
        if self.max_value is not None and val > self.max_value:
            raise FormError(f"Must be at most {self.max_value}.")
        return val

    async def parse(self, raw: Any, ctx: Context | None = None) -> Any:
        if self.is_file:
            if not raw and self.required:
                raise FormError(gettext_noop("This field is required."))
            return raw
        if self.python_type is bool and not self.multiple:
            val = bool(self.active_codec.parse(raw, None))
            if self.required and not val:
                raise FormError(gettext_noop("This field is required."))
            return val
        if self.multiple:
            items = _as_list(raw, required=self.required)
            if not items:
                return []
            if self.source is not None and not await self.source.validate(ctx, items):
                raise FormError(gettext_noop("Select valid choices."))
            return [self._parse_scalar(item, ctx) for item in items]
        if _is_empty(raw):
            if self.required:
                raise FormError(gettext_noop("This field is required."))
            return "" if (self.python_type is str and self.default == "") else None
        if self.source is not None and not await self.source.validate(ctx, [str(raw).strip()]):
            msg = (
                "Select a valid record."
                if isinstance(self.source, ModelSource)
                else "Select a valid choice."
            )
            raise FormError(gettext_noop(msg))
        return self._parse_scalar(raw, ctx)

    async def validate(self, value: Any, ctx: Context | None = None) -> Any:
        for validator in self.validators:
            res = validator(value)
            if inspect.isawaitable(res):
                await res
        return value


CharField = partial(Field, python_type=str)
TextField = partial(Field, python_type=str, widget=ui.Textarea)
EmailField = partial(
    Field,
    python_type=str,
    pattern=_EMAIL_RE,
    pattern_message=gettext_noop("Enter a valid email address."),
)
IntegerField = partial(
    Field,
    python_type=int,
    widget=ui.NumberInput,
    error_message=gettext_noop("Enter a valid integer."),
)
FloatField = partial(
    Field,
    python_type=float,
    widget=ui.NumberInput,
    error_message=gettext_noop("Enter a valid number."),
)
DecimalField = partial(
    Field,
    python_type=Decimal,
    widget=ui.NumberInput,
    error_message=gettext_noop("Enter a valid decimal number."),
)
BooleanField = partial(Field, python_type=bool, required=False, widget=ui.Checkbox)
DateField = partial(
    Field,
    python_type=date,
    widget=ui.DatePickerInput,
    error_message=gettext_noop("Enter a valid date."),
)
DateTimeField = partial(
    Field,
    python_type=datetime,
    widget=ui.DatePickerInput,
    error_message=gettext_noop("Enter a valid date and time."),
)
FileField = partial(Field, is_file=True, required=False, widget=ui.FileInput)


def ChoiceField(  # noqa: N802
    *,
    choices: Sequence[Any] | Mapping[str, str] | type[enum.Enum] = (),
    enum_type: type[enum.Enum] | None = None,
    **kw: Any,
) -> Field:
    typ: type[Any] = enum_type or (choices if isinstance(choices, type) else str)
    return Field(
        python_type=typ, source=StaticSource(choices), widget=kw.pop("widget", ui.Select), **kw
    )


def MultipleChoiceField(  # noqa: N802
    *, choices: Sequence[Any] | Mapping[str, str] | type[enum.Enum] = (), **kw: Any
) -> Field:
    return Field(
        python_type=str,
        source=StaticSource(choices),
        multiple=True,
        widget=kw.pop("widget", ui.MultiSelect),
        **kw,
    )


def ModelChoiceField(*, model: type[Model], queryset: Any = None, **kw: Any) -> Field:  # noqa: N802
    return Field(
        python_type=pk_columns(model)[0].type.python_type,
        source=ModelSource(model, queryset=queryset),
        widget=kw.pop("widget", ui.Select),
        **kw,
    )


def ModelMultipleChoiceField(*, model: type[Model], queryset: Any = None, **kw: Any) -> Field:  # noqa: N802
    return Field(
        python_type=pk_columns(model)[0].type.python_type,
        source=ModelSource(model, queryset=queryset, multiple=True),
        multiple=True,
        widget=kw.pop("widget", ui.MultiSelect),
        **kw,
    )


def _source_for_column(
    column: Any, typ: type[Any], widget: Any, *, strict_perm: bool, multiple: bool
) -> ChoiceSource | None:
    if isinstance(widget, ui.TreeSelect) and widget.nodes:
        return TreeSource(widget.nodes)
    if column.foreign_keys:
        target_table = next(iter(column.foreign_keys)).column.table.name
        target = next(
            (m.class_ for m in Model.registry.mappers if m.class_.__tablename__ == target_table),
            None,
        )
        if target is not None:
            return ModelSource(target, widget=widget, strict_perm=strict_perm, multiple=multiple)
    is_tree = isinstance(widget, ui.TreeSelect)
    if issubclass(typ, enum.Enum):
        return StaticSource(typ, tree=is_tree)
    return (
        StaticSource(column.info["choices"], tree=is_tree) if column.info.get("choices") else None
    )


def field_from_column(
    model: type[Model],
    col_name: str,
    *,
    widget: Any = None,
    readonly: bool = False,
    strict_perm: bool = False,
    multiple: bool = False,
    label_override: str | None = None,
) -> Field:
    col = sa_inspect(model).columns[col_name]
    typ = col.type.python_type
    locked = bool(readonly or col.primary_key or col.info.get("readonly"))
    use_multi = multiple and not locked and isinstance(widget, ui.MultiSelect)
    return Field(
        name=col_name,
        python_type=typ,
        label=label_override or col.info.get("label") or col_name.replace("_", " ").capitalize(),
        help_text=col.info.get("help_text") or "",
        required=not col.nullable and col.default is None and typ is not bool,
        default=getattr(col.default, "arg", None) if col.default is not None else None,
        readonly=locked,
        hidden=bool(col.info.get("hidden")),
        widget=widget or (ui.Textarea if isinstance(col.type, SAText) else None),
        source=_source_for_column(col, typ, widget, strict_perm=strict_perm, multiple=use_multi),
        multiple=use_multi,
        column=col,
        max_length=getattr(col.type, "length", None) if typ is str else None,
    )


def fields_for(
    model: type[Model],
    names: Sequence[str] | None = None,
    overrides: Mapping[str, Any] | None = None,
    *,
    readonly_fields: Sequence[str] = (),
    exclude: Sequence[str] = (),
    strict_perm: bool = False,
    multi_allowed: bool = False,
    labels: Mapping[str, str] | None = None,
) -> dict[str, Field]:
    mapper = sa_inspect(model)
    ro_set, ex_set, widgets = set(readonly_fields), set(exclude), overrides or {}
    target_names = (
        list(names)
        if names is not None
        else [
            c.key
            for c in mapper.columns
            if c.key != "id" and not c.info.get("hidden") and c.key not in ex_set
        ]
    )
    out: dict[str, Field] = {}
    for name in target_names:
        if name in ex_set:
            continue
        if is_attachment(model, name):
            out[name] = Field(
                name=name,
                label=(labels or {}).get(name) or name.replace("_", " ").capitalize(),
                is_file=True,
                required=False,
                readonly=name in ro_set,
                widget=widgets.get(name) or ui.Attachments,
            )
        elif name in ro_set and name not in mapper.columns:
            col_obj = path(model, name)[1]
            typ: type[Any] = col_obj.type.python_type
            out[name] = Field(
                name=name,
                python_type=typ,
                label=field_label(model, name, labels),
                required=False,
                readonly=True,
                widget=widgets.get(name),
                source=StaticSource(typ) if issubclass(typ, enum.Enum) else None,
                column=col_obj,
            )
        elif name in mapper.columns or f"{name}_id" in mapper.columns:
            col_key = name if name in mapper.columns else f"{name}_id"
            lbl = (
                field_label(model, col_key, labels)
                if (labels is not None and col_key == name)
                else None
            )
            f = field_from_column(
                model,
                col_key,
                widget=widgets.get(name),
                readonly=name in ro_set,
                strict_perm=strict_perm,
                multiple=multi_allowed,
                label_override=lbl,
            )
            f.name = name
            out[name] = f
    return out


class Form:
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
        self.data, self.is_bound = data, data is not None
        self.initial, self.prefix, self.ctx = dict(initial) if initial else {}, prefix, ctx
        self.form_fields: dict[str, Field] = self._collect_fields()
        self.fields: dict[str, Field] = self.form_fields
        self.cleaned_data: dict[str, Any] = {}
        self.errors: dict[str, list[str]] = {}
        self.non_field_errors: list[str] = []
        self.bound_data: dict[str, Any] = {}
        self.selection: Any = None

    def _collect_fields(self) -> dict[str, Field]:
        collected: dict[str, Field] = {}
        for cls in reversed(type(self).__mro__):
            for name, val in vars(cls).items():
                if isinstance(val, Field):
                    f = copy(val)
                    f.name = name
                    if name in self.widgets and f.widget is None:
                        f.widget = self.widgets[name]
                    f.readonly = f.readonly or name in self.readonly_fields
                    f.hidden = f.hidden or name in self.hidden_fields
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
        if self.is_bound and name in self.bound_data:
            return self.bound_data[name]
        if name in self.initial:
            return self.initial[name]
        return self.fields[name].resolve_initial(self.ctx) if name in self.fields else ""

    async def clean(self) -> dict[str, Any] | None:
        return self.cleaned_data

    async def is_valid(self) -> bool:
        if not self.is_bound or self.data is None:
            return False
        self.cleaned_data, self.errors, self.non_field_errors, self.bound_data = {}, {}, [], {}
        for name, field_obj in self.fields.items():
            if field_obj.readonly or field_obj.hidden:
                self.cleaned_data[name] = self.initial.get(
                    name, field_obj.resolve_initial(self.ctx)
                )
                continue
            raw = field_obj.extract_raw(self.data, self.field_key(name))
            self.bound_data[name] = raw
            try:
                parsed = await field_obj.validate(await field_obj.parse(raw, self.ctx), self.ctx)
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
        merged = (
            {
                c.key: getattr(instance, c.key)
                for c in sa_inspect(type(instance)).columns
                if c.key in instance.__dict__
            }
            if instance is not None
            else {}
        )
        if initial:
            merged.update(initial)
        super().__init__(data, initial=merged, prefix=prefix, ctx=ctx)

    def _collect_fields(self) -> dict[str, Field]:
        model = getattr(type(self), "model", None)
        collected: dict[str, Field] = {}
        if model is not None:
            declared: Sequence[str] | None = None
            for base_cls in type(self).__mro__:
                if base_cls is ModelForm:
                    break
                if "fields" in vars(base_cls):
                    declared = cast("Sequence[str] | None", vars(base_cls)["fields"])
                    break
            collected = fields_for(
                model,
                declared,
                self.widgets,
                readonly_fields=self.readonly_fields,
                exclude=self.exclude,
            )
        collected.update(super()._collect_fields())
        for name, f in collected.items():
            f.readonly = f.readonly or name in self.readonly_fields
            f.hidden = f.hidden or name in self.hidden_fields
        return collected

    def writable_data(self) -> dict[str, Any]:
        model = getattr(type(self), "model", None)
        mapper = sa_inspect(model) if model is not None else None
        out: dict[str, Any] = {}
        for name, f in self.form_fields.items():
            if f.readonly or f.hidden or f.is_file or name not in self.cleaned_data:
                continue
            key = (
                f"{name}_id"
                if (
                    mapper is not None
                    and name not in mapper.columns
                    and f"{name}_id" in mapper.columns
                )
                else name
            )
            out[key] = self.cleaned_data[name]
        return out

    async def save(self, *, commit: bool = False) -> Model:
        if self.ctx is None:
            raise RuntimeError("ModelForm.save() requires ctx=")
        service, payload = get_service(type(self).model, ctx=self.ctx), self.writable_data()
        if self.instance is not None and getattr(self.instance, "id", None) is not None:
            obj = await service.update(self.instance, payload, ctx=self.ctx)
        else:
            obj = await service.create(payload, ctx=self.ctx, obj=self.instance)
            self.instance = obj
        if commit:
            await self.ctx.unit_of_work().commit()
        return obj


class InlineFormSet:
    def __init__(
        self,
        form_class: type[ModelForm],
        *,
        relation: str,
        parent: Model,
        data: Mapping[str, Any] | None = None,
        ctx: Context | None = None,
    ) -> None:
        self.form_class, self.relation, self.parent, self.data, self.ctx = (
            form_class,
            relation,
            parent,
            data,
            ctx,
        )
        self.forms: list[ModelForm] = []
        self.deleted_instances: list[Model] = []
        for idx, child in enumerate(list(getattr(parent, relation, ()) or ())):
            prefix = f"{relation}-{idx}-"
            if data is not None and data.get(prefix + "delete"):
                self.deleted_instances.append(child)
            else:
                self.forms.append(form_class(data, instance=child, prefix=prefix, ctx=ctx))
        if data is not None:
            for key in data:
                if (
                    key.startswith(f"{relation}-new-")
                    and key.endswith("-id")
                    and not data.get(key[:-2] + "delete")
                ):
                    self.forms.append(
                        form_class(data, instance=form_class.model(), prefix=key[:-2], ctx=ctx)
                    )

    async def is_valid(self) -> bool:
        return all([await form.is_valid() for form in self.forms])
