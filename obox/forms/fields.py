"""Field conversion and validation for Obox forms."""

from __future__ import annotations

import asyncio
from os import SEEK_END
from typing import Any, BinaryIO

from starlette.datastructures import UploadFile

from obox.core.exceptions import ValidationError
from obox.forms.widgets import CheckboxInput, FileInput, Select, Textarea, TextInput


class Field:
    widget: Any = TextInput

    def __init__(
        self,
        *,
        required: bool = True,
        label: str | None = None,
        initial: Any = None,
        help_text: str = "",
        widget: Any = None,
        disabled: bool = False,
    ) -> None:
        self.required, self.label, self.initial = required, label, initial
        self.help_text, self.disabled = help_text, disabled
        chosen = widget or type(self).widget
        self.widget = chosen() if isinstance(chosen, type) else chosen


class FileField(Field):
    widget: Any = FileInput

    async def clean(self, value: Any) -> UploadFile | None:
        if value in (None, ""):
            return None
        if not isinstance(value, UploadFile):
            raise ValidationError("Enter a valid file.", code="invalid")
        if not value.filename:
            return None
        limit = self.widget.max_size if isinstance(self.widget, FileInput) else None
        if limit is not None:
            size = value.size
            if size is None:
                try:
                    size = await asyncio.to_thread(self._measure_size, value.file)
                except (OSError, ValueError) as exc:
                    raise ValidationError(
                        "Cannot determine the uploaded file size.", code="invalid"
                    ) from exc
            if size > limit:
                raise ValidationError(
                    f"Ensure this file is at most {limit} bytes (it has {size}).", code="max_size"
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
    widget = CheckboxInput


class JSONField(Field):
    widget: Any = Textarea


class ChoiceField(Field):
    widget = Select

    def __init__(self, *, choices: Any = (), **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.choices = list(choices)
