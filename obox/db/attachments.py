from collections.abc import Mapping
from uuid import UUID

from sqlalchemy import JSON, Dialect, TypeDecorator


class AttachmentList(TypeDecorator[list[UUID]]):
    impl = JSON
    cache_ok = True

    def __init__(
        self, types: Mapping[str, str] | None, max_size: int, min_count: int, max_count: int | None
    ) -> None:
        if max_size < 1 or min_count < 0 or (max_count is not None and max_count < min_count):
            raise ValueError("Use a positive file size and consistent attachment counts")
        if types is not None and (
            not types
            or any(
                not extension.startswith(".")
                or extension != extension.lower()
                or not 1 <= len(mime) <= 127
                for extension, mime in types.items()
            )
        ):
            raise ValueError("Use a mapping of lowercase extensions to media types")
        self.types = tuple(sorted(types.items())) if types is not None else ()
        self.max_size = max_size
        self.min_count = min_count
        self.max_count = max_count
        super().__init__()

    @property
    def python_type(self) -> type[list[UUID]]:
        return list

    def process_bind_param(self, value: list[UUID] | None, dialect: Dialect) -> list[str]:
        return [str(item) for item in value or []]

    def process_result_value(self, value: list[str] | None, dialect: Dialect) -> list[UUID]:
        return [UUID(item) for item in value or []]
