from typing import Any

from sqlalchemy import ForeignKey, MetaData
from sqlalchemy.ext.asyncio import AsyncAttrs
from sqlalchemy.orm import DeclarativeBase, Mapped, MappedColumn, declared_attr, mapped_column

from obox.core.names import snake_case

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(column_0_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(AsyncAttrs, DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)

    id: Mapped[int] = mapped_column(primary_key=True)

    @declared_attr.directive
    @classmethod
    def __tablename__(cls) -> str:
        module = cls.__module__.split(".")
        app = module[module.index("models") - 1] if "models" in module[1:] else module[0]
        return f"{app}_{snake_case(cls.__name__)}"


def fk(model: type[Base], **kwargs: Any) -> MappedColumn[Any]:
    return mapped_column(ForeignKey(model.id), **kwargs)
