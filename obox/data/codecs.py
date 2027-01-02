"""Unified Codec (FieldType) registry and primary-key codec (§3.5, §4.2, §5.2)."""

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

from obox.infra.i18n import normalize_nfc

if TYPE_CHECKING:
    from obox.infra.i18n import Localizer

    from .model import Model

_SCALAR_OPS = frozenset({"equals", "not", "in", "notIn"})
_ORDER_OPS = _SCALAR_OPS | frozenset({"lt", "lte", "gt", "gte"})
_TEXT_OPS = _ORDER_OPS | frozenset({"contains", "startsWith", "endsWith", "empty", "filled"})


@dataclass(frozen=True)
class FieldType:
    parse: Callable[[Any, Localizer | None], Any]
    load: Callable[[Any, Localizer | None], Any]
    format: Callable[[Any, Localizer | None], str]
    widget: str = "TextInput"
    ops: frozenset[str] = _SCALAR_OPS


Codec = FieldType


def _parse_bool(raw: Any, _loc: Localizer | None = None) -> bool:
    return raw if isinstance(raw, bool) else str(raw).strip().lower() in ("true", "on", "1", "yes")


def _parse_str(raw: Any, _loc: Localizer | None = None) -> str:
    return normalize_nfc(str(raw))


def _parse_int(raw: Any, loc: Localizer | None = None) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    if loc is not None and isinstance(raw, str):
        dec = loc.parse_decimal(raw)
        if dec != int(dec):
            raise ValueError(f"Not an integer: {raw!r}")
        return int(dec)
    return int(str(raw).strip())


def _parse_float(raw: Any, loc: Localizer | None = None) -> float:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    return float(loc.parse_decimal(raw) if (loc and isinstance(raw, str)) else str(raw).strip())


def _parse_decimal(raw: Any, loc: Localizer | None = None) -> Decimal:
    if isinstance(raw, Decimal):
        return raw
    return loc.parse_decimal(raw) if (loc and isinstance(raw, str)) else Decimal(str(raw).strip())


def _parse_date(raw: Any, loc: Localizer | None = None) -> date:
    if type(raw) is date:
        return raw
    if isinstance(raw, datetime):
        return raw.date()
    return loc.parse_date(str(raw)) if loc is not None else date.fromisoformat(str(raw).strip())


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
    return "" if val is None else str(loc.format(val) if loc is not None else val)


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
    _TYPES[python_type] = field_type


register_codec = register_type


def field_type_for(python_type: type[Any]) -> FieldType:
    if ft := _TYPES.get(python_type):
        return ft
    if issubclass(python_type, enum.Enum):
        return FieldType(
            lambda v, _: v if isinstance(v, python_type) else python_type(v),
            lambda v, _: v if isinstance(v, python_type) else python_type(v),
            lambda v, _: str(getattr(v, "label", v.value if isinstance(v, enum.Enum) else v)),
            "Select",
            _SCALAR_OPS,
        )
    return FieldType(
        lambda v, _: v if isinstance(v, python_type) else python_type(v),
        lambda v, _: v if isinstance(v, python_type) else python_type(v),
        _fmt,
        "TextInput",
        _SCALAR_OPS,
    )


def pk_columns(model: type[Model]) -> tuple[Any, ...]:
    return tuple(getattr(model, str(c.key)) for c in sa_inspect(model).primary_key)


def encode_pk(obj: Model) -> str:
    cols = sa_inspect(type(obj)).primary_key
    if len(cols) == 1:
        return str(getattr(obj, str(cols[0].key)))
    raw = json.dumps([str(getattr(obj, str(c.key))) for c in cols], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_pk(model: type[Model], raw: Any) -> tuple[Any, ...]:
    cols = sa_inspect(model).primary_key
    if len(cols) == 1:
        typ = cols[0].type.python_type
        return (raw if isinstance(raw, typ) else field_type_for(typ).load(raw, None),)
    parts = (
        list(cast("list[Any]", raw))
        if isinstance(raw, (list, tuple))
        else json.loads(base64.urlsafe_b64decode((str(raw) + "=" * (-len(str(raw)) % 4)).encode()))
    )
    if len(parts) != len(cols):
        raise ValueError(f"Invalid composite primary key for {model.__name__}")
    return tuple(
        field_type_for(c.type.python_type).load(p, None) for c, p in zip(cols, parts, strict=True)
    )


def pk_condition(model: type[Model], raw: Any) -> Any:
    cols, vals = pk_columns(model), decode_pk(model, raw)
    return cols[0] == vals[0] if len(cols) == 1 else tuple_(*cols) == vals
