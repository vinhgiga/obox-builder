from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from typing_extensions import TypeIs

from obox.core.errors import RequestError

type Json = dict[str, Any]


def is_object(value: object) -> TypeIs[Json]:
    return isinstance(value, dict)


def is_array(value: object) -> TypeIs[list[Any]]:
    return isinstance(value, list)


METRICS = ("_count", "_sum", "_avg", "_min", "_max")


def invalid(message: str, path: str) -> RequestError:
    return RequestError(400, "INVALID_QUERY", message, path)


def disallowed(name: str, path: str) -> RequestError:
    return RequestError(400, "FIELD_NOT_ALLOWED", f"Field {name!r} is not allowed here", path)


def complex_query(path: str) -> RequestError:
    return RequestError(422, "QUERY_TOO_COMPLEX", "Query exceeds the complexity limit", path)


class QueryState(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    where: Json = Field(default_factory=dict)
    search: Json | None = None
    order_by: list[Json] = Field(default_factory=list[Json], alias="orderBy", max_length=50)
    skip: int = Field(default=0, ge=0)
    take: int = Field(default=20, ge=1, le=100)
    cursor: Json | None = None
    select: dict[str, bool] | None = None
    include: Json | None = None
    with_total: bool = Field(default=False, alias="withTotal")
    by: list[str | Json] | None = Field(default=None, max_length=5)
    count: dict[str, bool] = Field(default_factory=dict, alias="_count")
    sum: dict[str, bool] = Field(default_factory=dict, alias="_sum")
    avg: dict[str, bool] = Field(default_factory=dict, alias="_avg")
    min: dict[str, bool] = Field(default_factory=dict, alias="_min")
    max: dict[str, bool] = Field(default_factory=dict, alias="_max")
    having: Json = Field(default_factory=dict)

    @property
    def metrics(self) -> dict[str, dict[str, bool]]:
        return {
            "_count": self.count,
            "_sum": self.sum,
            "_avg": self.avg,
            "_min": self.min,
            "_max": self.max,
        }

    @model_validator(mode="after")
    def check_modes(self) -> QueryState:
        provided = self.model_fields_set
        if self.by is None:
            if provided & {"count", "sum", "avg", "min", "max", "having", "by"}:
                raise invalid("Aggregates and having require group mode", "by")
            if self.cursor is not None and (len(self.cursor) != 1 or not self.order_by):
                raise invalid("Cursor requires one unique field and an explicit orderBy", "cursor")
        else:
            for name in ("select", "include", "cursor", "with_total"):
                if name in provided:
                    raise invalid(
                        "Field is only supported in list mode",
                        "withTotal" if name == "with_total" else name,
                    )
            if provided & {"skip", "take"} and not self.order_by:
                raise invalid("Paging groups requires orderBy", "orderBy")
            if not self.by and not any(any(fields.values()) for fields in self.metrics.values()):
                raise invalid("At least one aggregate is required for by: []", "by")
        return self


def parse_query(payload: object) -> QueryState:
    try:
        return QueryState.model_validate(payload)
    except ValidationError as error:
        first = error.errors()[0]
        path = ".".join(map(str, first["loc"])) or "$"
        raise invalid(first["msg"], path) from error
