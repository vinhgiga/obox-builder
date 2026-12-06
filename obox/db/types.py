from types import get_original_bases
from typing import Any, get_args, get_origin

from sqlalchemy.orm import InstrumentedAttribute

from obox.db import Base

type FieldName = str | InstrumentedAttribute[Any]


def field_name(value: FieldName) -> str:
    return value if isinstance(value, str) else value.key


def model_argument(cls: type, generic: type) -> type[Base]:
    for parent in cls.__mro__:
        for base in get_original_bases(parent):
            args = get_args(base)
            if get_origin(base) is generic and args:
                model = args[0]
                if isinstance(model, type) and issubclass(model, Base):
                    return model
    raise TypeError(f"{cls.__name__} must specify its model as a type argument")
