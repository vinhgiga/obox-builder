"""Unified FieldType registry and primary-key codec (§4.2, §5.2, §5.3, §6)."""

from __future__ import annotations

import base64
import enum
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import tuple_

from .i18n import normalize_nfc

if TYPE_CHECKING:
    from .db import Model
    from .i18n import Localizer

__all__ = [
    "FieldType",
    "decode_pk",
    "encode_pk",
    "field_type_for",
    "pk_columns",
    "pk_condition",
    "register_type",
]

_SCALAR_OPS = frozenset({"equals", "not", "in", "notIn"})
_ORDER_OPS = _SCALAR_OPS | frozenset({"lt", "lte", "gt", "gte"})
_TEXT_OPS = _ORDER_OPS | frozenset({"contains", "startsWith", "endsWith", "empty", "filled"})


@dataclass(frozen=True)
class FieldType:
    """Single source of truth for parsing, loading, formatting, widget, and Filter DSL ops."""

    parse: Callable[[Any, Localizer | None], Any]
    load: Callable[[Any, Localizer | None], Any]
    format: Callable[[Any, Localizer | None], str]
    widget: str = "TextInput"
    ops: frozenset[str] = _SCALAR_OPS


def _parse_bool(raw: Any, _loc: Localizer | None = None) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in ("true", "on", "1", "yes")


def _parse_str(raw: Any, _loc: Localizer | None = None) -> str:
    return normalize_nfc(str(raw))


def _parse_int(raw: Any, loc: Localizer | None = None) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    if loc is not None and isinstance(raw, str):
        return int(loc.parse_decimal(raw))
    return int(str(raw).strip())


def _parse_float(raw: Any, loc: Localizer | None = None) -> float:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    if loc is not None and isinstance(raw, str):
        return float(loc.parse_decimal(raw))
    return float(str(raw).strip())


def _parse_decimal(raw: Any, loc: Localizer | None = None) -> Decimal:
    if isinstance(raw, Decimal):
        return raw
    if loc is not None and isinstance(raw, str):
        return loc.parse_decimal(raw)
    return Decimal(str(raw).strip())


def _parse_date(raw: Any, loc: Localizer | None = None) -> date:
    if type(raw) is date:
        return raw
    if isinstance(raw, datetime):
        return raw.date()
    if loc is not None:
        return loc.parse_date(str(raw))
    return date.fromisoformat(str(raw).strip())


def _parse_datetime(raw: Any, loc: Localizer | None = None) -> datetime:
    if isinstance(raw, datetime):
        stamp = raw
    elif loc is not None:
        return loc.parse_datetime(str(raw))
    else:
        stamp = datetime.fromisoformat(str(raw).strip())
    if stamp.tzinfo is None and loc is not None:
        stamp = stamp.replace(tzinfo=loc.timezone)
    return stamp.astimezone(UTC) if stamp.tzinfo else stamp


def _parse_uuid(raw: Any, _loc: Localizer | None = None) -> uuid.UUID:
    return raw if isinstance(raw, uuid.UUID) else uuid.UUID(str(raw).strip())


def _fmt(val: Any, loc: Localizer | None = None) -> str:
    if val is None:
        return ""
    return str(loc.format(val)) if loc is not None else str(val)


_TYPES: dict[type[Any], FieldType] = {
    str: FieldType(_parse_str, _parse_str, _fmt, "TextInput", _TEXT_OPS),
    int: FieldType(_parse_int, lambda v, _: int(v), _fmt, "NumberInput", _ORDER_OPS),
    float: FieldType(_parse_float, lambda v, _: float(v), _fmt, "NumberInput", _ORDER_OPS),
    Decimal: FieldType(
        _parse_decimal, lambda v, _: Decimal(str(v)), _fmt, "NumberInput", _ORDER_OPS
    ),
    bool: FieldType(_parse_bool, _parse_bool, _fmt, "Checkbox", _SCALAR_OPS),
    date: FieldType(_parse_date, _parse_date, _fmt, "DatePickerInput", _ORDER_OPS),
    datetime: FieldType(_parse_datetime, _parse_datetime, _fmt, "DatePickerInput", _ORDER_OPS),
    uuid.UUID: FieldType(_parse_uuid, _parse_uuid, _fmt, "TextInput", _SCALAR_OPS),
}


def register_type(python_type: type[Any], field_type: FieldType) -> None:
    """Register a custom Python type with Obox's unified FieldType registry (§6)."""
    _TYPES[python_type] = field_type


def field_type_for(python_type: type[Any]) -> FieldType:
    """Return the FieldType registered for `python_type` (with Enum fallback)."""
    if ft := _TYPES.get(python_type):
        return ft
    if issubclass(python_type, enum.Enum):
        return FieldType(
            parse=lambda v, _: v if isinstance(v, python_type) else python_type(v),
            load=lambda v, _: v if isinstance(v, python_type) else python_type(v),
            format=lambda v, _: str(
                getattr(v, "label", v.value if isinstance(v, enum.Enum) else v)
            ),
            widget="Select",
            ops=_SCALAR_OPS,
        )
    return FieldType(
        parse=lambda v, _: v if isinstance(v, python_type) else python_type(v),
        load=lambda v, _: v if isinstance(v, python_type) else python_type(v),
        format=_fmt,
        widget="TextInput",
        ops=_SCALAR_OPS,
    )


def pk_columns(model: type[Model]) -> tuple[Any, ...]:
    """Return the primary key ORM column attributes for `model`."""
    mapper = sa_inspect(model)
    return tuple(getattr(model, str(col.key)) for col in mapper.primary_key)


def encode_pk(obj: Model) -> str:
    """Encode an ORM object's primary key (int, UUID, str, or composite) as a URL path segment."""
    mapper = sa_inspect(type(obj))
    cols = mapper.primary_key
    if len(cols) == 1:
        return str(getattr(obj, str(cols[0].key)))
    vals = [str(getattr(obj, str(col.key))) for col in cols]
    raw = json.dumps(vals, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_pk(model: type[Model], raw: Any) -> tuple[Any, ...]:
    """Decode a URL/param primary key into typed values matching `pk_columns(model)`."""
    mapper = sa_inspect(model)
    cols = mapper.primary_key
    if len(cols) == 1:
        col = cols[0]
        ft = field_type_for(col.type.python_type)
        val = raw if isinstance(raw, col.type.python_type) else ft.load(raw, None)
        return (val,)
    if isinstance(raw, (list, tuple)):
        parts = list(cast("list[Any]", raw))
    else:
        s = str(raw)
        padded = s + "=" * (-len(s) % 4)
        parts = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    if len(parts) != len(cols):
        raise ValueError(f"Invalid composite primary key for {model.__name__}")
    return tuple(
        field_type_for(col.type.python_type).load(part, None)
        for col, part in zip(cols, parts, strict=True)
    )


def pk_condition(model: type[Model], raw: Any) -> Any:
    """Return a SQLAlchemy predicate matching `model`'s primary key(s) against `raw`."""
    cols = pk_columns(model)
    vals = decode_pk(model, raw)
    if len(cols) == 1:
        return cols[0] == vals[0]
    return tuple_(*cols) == vals
