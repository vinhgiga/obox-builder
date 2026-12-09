from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.sql.type_api import TypeEngine

type FilterOperator = Callable[[Any, Any, str], Any]


@dataclass(frozen=True, slots=True)
class FieldType:
    python_type: Any
    widget: str = "text"
    cell: str = ""
    operators: Mapping[str, FilterOperator] = field(default_factory=dict[str, FilterOperator])
    filter_only: bool = False


field_types: dict[type[TypeEngine[Any]], FieldType] = {}
widgets: dict[str, str] = {
    "text": "obox/widgets.html",
    "number": "obox/widgets.html",
    "checkbox": "obox/widgets.html",
    "select": "obox/widgets.html",
    "autocomplete": "obox/widgets.html",
    "date": "obox/widgets.html",
    "datetime-local": "obox/widgets.html",
}


def field_type_for(sql_type: TypeEngine[Any]) -> FieldType | None:
    return next((spec for kind, spec in field_types.items() if isinstance(sql_type, kind)), None)


__all__ = ["FieldType", "field_types", "widgets"]
