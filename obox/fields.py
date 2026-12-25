from __future__ import annotations

import math
import re
from collections.abc import Callable, Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, cast

from .ui import DatePickerInput, MultiSelect, NumberInput, Select, Switch, TextInput


class ValidationError(ValueError):
    """A user-facing validation failure."""

    def __init__(self, message: str, **params: object):
        from .core import current

        ctx = current.get(None)
        super().__init__(
            ctx.locale.gettext(message, **params)
            if ctx
            else message.format(**params)
            if params
            else message
        )


class Field:
    default_widget: type[TextInput] = TextInput
    empty_value: Any = None

    def __init__(
        self,
        *,
        label: str = "",
        required: bool = True,
        initial: Any = None,
        disabled: bool = False,
        widget: TextInput | type[TextInput] | None = None,
        validators: Sequence[Callable[[Any], None]] = (),
    ):
        self.label = label
        self.required = required
        self.initial = initial
        self.disabled = disabled
        self.validators = list(validators)
        widget = widget or self.default_widget
        self.widget = widget() if isinstance(widget, type) else widget
        self.choices: list[tuple[Any, str]] = []

    def to_python(self, value: Any) -> Any:
        return value

    def clean(self, value: Any) -> Any:
        if value is None or value == "" or value == []:
            if self.required:
                raise ValidationError("This field is required.")
            return self.empty_value
        try:
            value = self.to_python(value)
        except ValidationError:
            raise
        except (ValueError, TypeError, OverflowError, InvalidOperation) as exc:
            raise ValidationError("Enter a valid value.") from exc
        for validator in self.validators:
            validator(value)
        return value


class CharField(Field):
    empty_value = ""

    def __init__(
        self,
        *,
        min_length: int = 0,
        max_length: int | None = None,
        strip: bool = True,
        **kwargs: Any,
    ):
        super().__init__(**kwargs)
        self.min_length = min_length
        self.max_length = max_length
        self.strip = strip

    def clean(self, value: Any):
        if value is not None:
            value = str(value)
            if self.strip:
                value = value.strip()
        return super().clean(value)

    def to_python(self, value: str):
        if len(value) < self.min_length:
            raise ValidationError("Enter at least {limit} characters.", limit=self.min_length)
        if self.max_length is not None and len(value) > self.max_length:
            raise ValidationError("Enter at most {limit} characters.", limit=self.max_length)
        return value


def validate_email(value: str):
    if not re.fullmatch(r"[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+", value):
        raise ValidationError("Enter a valid email address.")


class EmailInput(TextInput):
    kind = "email"


class EmailField(CharField):
    default_widget = EmailInput

    def __init__(self, **kwargs: Any):
        super().__init__(**kwargs)
        self.validators.insert(0, validate_email)


class IntegerField(Field):
    default_widget = NumberInput
    number_type: type = int

    def __init__(self, *, min_value: Any = None, max_value: Any = None, **kwargs: Any):
        super().__init__(**kwargs)
        self.min_value = min_value
        self.max_value = max_value

    def to_python(self, value: Any) -> Any:
        number = self.number_type(str(value))
        if isinstance(number, Decimal) and not number.is_finite():
            raise ValueError
        if isinstance(number, float) and not math.isfinite(number):
            raise ValueError
        if self.min_value is not None and number < self.min_value:
            raise ValidationError("Enter a value of at least {limit}.", limit=self.min_value)
        if self.max_value is not None and number > self.max_value:
            raise ValidationError("Enter a value of at most {limit}.", limit=self.max_value)
        return number


class FloatField(IntegerField):
    number_type = float


class DecimalField(IntegerField):
    number_type = Decimal


class BooleanField(Field):
    default_widget = Switch
    empty_value = False

    def to_python(self, value: Any):
        if str(value).lower() in ("1", "on", "true"):
            return True
        if str(value).lower() not in ("0", "off", "false"):
            raise ValueError
        if self.required:
            raise ValidationError("This field is required.")
        return False


class DateField(Field):
    default_widget = DatePickerInput

    def to_python(self, value: Any):
        return date.fromisoformat(str(value))


class DateTimeInput(DatePickerInput):
    kind = "datetime-local"


class DateTimeField(Field):
    default_widget = DateTimeInput

    def to_python(self, value: Any):
        from datetime import UTC

        from .core import current

        stamp = datetime.fromisoformat(str(value))
        ctx = current.get(None)
        if ctx and not stamp.tzinfo:
            return stamp.replace(tzinfo=ctx.locale.timezone).astimezone(UTC)
        return stamp


class ChoiceField(Field):
    default_widget = Select

    def __init__(self, *, choices: Sequence[tuple[Any, str]], **kwargs: Any):
        super().__init__(**kwargs)
        self.choices = list(choices)

    def to_python(self, value: Any) -> Any:
        for key, _ in self.choices:
            if str(key) == str(value):
                return key
        raise ValidationError("Select a valid choice.")


class MultipleChoiceField(ChoiceField):
    default_widget = MultiSelect

    def clean(self, value: Any) -> list[Any]:
        if value is None or value == []:
            super().clean(None)
            return []
        if isinstance(value, str) or not isinstance(value, Sequence):
            raise ValidationError("Enter a list of choices.")
        values = list(map(self.to_python, cast("Sequence[Any]", value)))
        for validator in self.validators:
            validator(values)
        return values
