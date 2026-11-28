"""Validation for HTTP query parameters."""

from __future__ import annotations

import re
from collections.abc import Iterable

from obox.core.exceptions import BuilderValidationError


def parameters(items: Iterable[tuple[str, str]], allowed: Iterable[str] = ()) -> dict[str, str]:
    result: dict[str, str] = {}
    for name, value in items:
        if name not in allowed:
            raise invalid(name or "query", "Unknown query parameter.", "unknown_parameter")
        if name in result:
            raise invalid(name, "Supply this parameter once.")
        result[name] = value
    return result


def invalid(name: str, message: str, code: str = "validation_error") -> BuilderValidationError:
    return BuilderValidationError({name: [message]}, code=code)


def integer(params: dict[str, str], name: str, default: int | None = None) -> int | None:
    raw = params.get(name)
    if raw is None:
        return default
    if not re.fullmatch(r"[0-9]+", raw):
        raise invalid(name, "Use a nonnegative integer.")
    try:
        return int(raw)
    except ValueError as exc:
        raise invalid(name, "Invalid integer.") from exc
