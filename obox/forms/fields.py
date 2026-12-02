"""HTML form control configuration."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from os import SEEK_END
from typing import Any, BinaryIO

from starlette.datastructures import UploadFile


class Field:
    kind = "text"
    parse_json = False

    def __init__(
        self,
        *,
        kind: str | None = None,
        required: bool = True,
        label: str | None = None,
        initial: Any = None,
        help_text: str = "",
        disabled: bool = False,
        attrs: Mapping[str, Any] | None = None,
        choices: Sequence[tuple[Any, Any]] = (),
        multiple: bool = False,
    ) -> None:
        self.kind = kind or type(self).kind
        self.required, self.label, self.initial = required, label, initial
        self.help_text, self.disabled = help_text, disabled
        self.attrs, self.choices = dict(attrs or {}), list(choices)
        self.multiple = multiple


class FileField(Field):
    kind = "file"

    def __init__(self, *, max_size: int | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if max_size is not None and (type(max_size) is not int or max_size < 0):
            raise ValueError("max_size must be a nonnegative integer or None.")
        self.max_size = max_size

    async def clean(self, value: Any) -> UploadFile | None:
        if value in (None, ""):
            return None
        if not isinstance(value, UploadFile):
            raise ValueError("Enter a valid file.")
        if not value.filename:
            return None
        if self.max_size is not None:
            size = value.size
            if size is None:
                try:
                    size = await asyncio.to_thread(self._measure_size, value.file)
                except (OSError, ValueError) as exc:
                    raise ValueError("Cannot determine the uploaded file size.") from exc
            if size > self.max_size:
                raise ValueError(
                    f"Ensure this file is at most {self.max_size} bytes (it has {size})."
                )
        return value

    @staticmethod
    def _measure_size(file: BinaryIO) -> int:
        position = file.tell()
        try:
            return file.seek(0, SEEK_END)
        finally:
            file.seek(position)


class BooleanField(Field):
    kind = "checkbox"


class JSONField(Field):
    kind = "textarea"
    parse_json = True


class ChoiceField(Field):
    kind = "select"

    def __init__(self, *, choices: Sequence[Any] = (), **kwargs: Any) -> None:
        super().__init__(choices=choices, **kwargs)


@dataclass(frozen=True, slots=True)
class TreeOption:
    value: str | int
    label: str
    disabled: bool = False


@dataclass(frozen=True, slots=True)
class TreeGroup:
    label: str
    children: Sequence[TreeGroup | TreeOption]


class TreeChoiceField(ChoiceField):
    """Select multiple allowed values from hierarchical choices."""

    def __init__(
        self,
        *,
        choices: Sequence[TreeGroup | TreeOption] = (),
        placeholder: str | None = None,
        expand_all: bool = False,
        **kwargs: Any,
    ) -> None:
        kwargs["multiple"] = True
        super().__init__(choices=choices, **kwargs)
        self.kind = "tree"
        self.placeholder = placeholder
        self.expand_all = expand_all

    def clean(self, value: Any) -> list[str | int]:
        if not isinstance(value, (list, tuple)):
            raise ValueError("Choose valid options.")
        if self.required and not value:
            raise ValueError("This field is required.")
        allowed: dict[str, str | int] = {}

        def collect(choices: Sequence[Any]) -> None:
            for choice in choices:
                if isinstance(choice, TreeGroup):
                    collect(choice.children)
                elif isinstance(choice, TreeOption):
                    if not choice.disabled:
                        allowed.setdefault(str(choice.value), choice.value)
                else:
                    raise TypeError("Tree choices must be TreeGroup or TreeOption instances.")

        collect(self.choices)
        selected = []
        seen = set()
        for item in value:
            if isinstance(item, bool) or not isinstance(item, (str, int)):
                raise ValueError("Choose valid options.")
            key = str(item)
            if key not in allowed:
                raise ValueError("Choose valid options.")
            if key not in seen:
                selected.append(allowed[key])
                seen.add(key)
        return selected
