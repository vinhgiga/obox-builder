from enum import StrEnum, unique
from types import UnionType
from typing import Annotated, Literal, Self, TypeAliasType, Union, get_args, get_origin


class TextChoices(StrEnum):
    """A string enum whose members also carry display labels."""

    label: str

    def __new__(cls, value: str, label: str) -> Self:
        if not value:
            raise ValueError("Choice values must be non-empty")
        member = str.__new__(cls, value)
        member._value_ = value
        member.label = label
        return member

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        unique(cls)


def choice_options(annotation: object) -> tuple[dict[str, str], bool]:
    if isinstance(annotation, TypeAliasType):
        return choice_options(annotation.__value__)
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is Annotated:
        return choice_options(args[0])
    if origin in (Union, UnionType) and len(args) == 2 and type(None) in args:
        options, _ = choice_options(next(arg for arg in args if arg is not type(None)))
        return options, bool(options)
    if isinstance(annotation, type) and issubclass(annotation, TextChoices):
        return {member.value: member.label for member in annotation}, False
    if origin is Literal and all(isinstance(value, str) and value for value in args):
        return {value: value for value in args}, False
    return {}, False
