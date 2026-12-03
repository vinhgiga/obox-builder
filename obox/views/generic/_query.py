from collections.abc import Sequence

from pydantic import BaseModel, Field

from obox.db.filters import FilterGroup


class ViewConfig(BaseModel, frozen=True, extra="forbid"):
    filter: FilterGroup | None = None
    sort: Sequence[str] = Field(default=(), max_length=5)
    group: Sequence[str] = Field(default=(), max_length=3)
