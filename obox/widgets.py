from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Select:
    options: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class Autocomplete:
    options: Callable[[Any], Sequence[str] | Awaitable[Sequence[str]]] | None = None


type Widget = Select | Autocomplete

__all__ = ["Autocomplete", "Select", "Widget"]
