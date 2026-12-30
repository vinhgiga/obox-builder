from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from .core import Settings
import re
from datetime import UTC, datetime
from enum import StrEnum
from importlib import import_module
from zoneinfo import ZoneInfo

from sqlalchemy import DateTime, ForeignKey, MetaData, Table, TypeDecorator, event
from sqlalchemy import Enum as SAEnum
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    declared_attr,
    mapped_column,
    relationship,
)
from sqlalchemy.sql import visitors

from .theme import Color


def snake(name: str):
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def label(cls: type):
    return cls.__module__.split(".")[-2] if "." in cls.__module__ else cls.__module__


class UTCDateTime(TypeDecorator[datetime]):
    impl = DateTime(timezone=True)
    cache_ok = True

    @property
    def python_type(self):
        return datetime

    def process_bind_param(self, value: datetime | None, dialect: Any):
        return value.astimezone(UTC) if value and value.tzinfo else value

    def process_result_value(self, value: datetime | None, dialect: Any):
        return value.replace(tzinfo=UTC) if value and not value.tzinfo else value


class Choices(StrEnum):
    """String enum carrying UI display labels and optional theme colors."""

    label: str
    color: Color | None

    def __new__(cls, value: str, label: str = "", color: Color | None = None):
        obj = str.__new__(cls, value)
        obj._value_ = value
        obj.label = label or value
        obj.color = color
        return obj

    @classmethod
    def options(cls) -> list[tuple[str, str]]:
        return [(member.value, member.label) for member in cls]

    @classmethod
    def colors(cls) -> dict[str, Color]:
        return {member.value: member.color for member in cls if member.color is not None}


def _choice_values(enum_cls: type[Choices]) -> list[str]:
    return [member.value for member in enum_cls]


class Model(DeclarativeBase):
    __source__: ClassVar[str]
    type_annotation_map = {
        datetime: UTCDateTime(),
        Choices: SAEnum(native_enum=False, values_callable=_choice_values),
    }
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "pk": "pk_%(table_name)s",
        }
    )

    @declared_attr
    def id(cls) -> Mapped[int]:  # noqa: N805
        return mapped_column(primary_key=True)

    def __init_subclass__(cls, **kw: Any):
        if "__tablename__" not in vars(cls):
            cls.__tablename__ = label(cls) + "_" + snake(cls.__name__)
        cls.__source__ = cls.__dict__.get("__source__", snake(cls.__name__))
        super().__init_subclass__(**kw)

    def __str__(self):
        return str(getattr(self, "name", self.id))

    @classmethod
    def scope(cls, ctx: Any) -> Any:
        return None


def col(
    *args: Any,
    label: str | None = None,
    hidden: bool = False,
    readonly: bool = False,
    choices: Any = None,
    **kw: Any,
):
    return mapped_column(
        *args,
        info={"label": label, "hidden": hidden, "readonly": readonly, "choices": choices},
        **kw,
    )


def fk(model: type[Model], ondelete: str = "RESTRICT", **kw: Any):
    return col(ForeignKey(model.id, ondelete=ondelete), **kw)


def ref(*args: Any, guarded: bool = False, **kw: Any):
    return relationship(*args, lazy="raise_on_sql", info={"guarded": guarded}, **kw)


def owned(*args: Any, **kw: Any):
    return relationship(
        *args, lazy="raise_on_sql", cascade="all, delete-orphan", info={"owned": True}, **kw
    )


def utcnow():
    return datetime.now(UTC)


class Timestamped:
    created_at: Mapped[datetime] = col(default=utcnow, readonly=True)
    updated_at: Mapped[datetime] = col(default=utcnow, onupdate=utcnow, readonly=True)


class Stamped(Timestamped):
    created_by_id: Mapped[int] = col(ForeignKey("obox_user.id", ondelete="RESTRICT"), readonly=True)


class CrossDatabaseQuery(ValueError):  # noqa: N818
    pass


def foreign_keys(conn: Any, _: Any):
    conn.execute("PRAGMA foreign_keys=ON")

    def lower(value: str | None):
        return str(value).lower() if value is not None else None

    conn.create_function("lower", 1, lower)
    conn.create_function("obox_local", 2, local_time)


def local_time(value: str | None, zone: str):
    if value:
        return (
            datetime.fromisoformat(value)
            .replace(tzinfo=UTC)
            .astimezone(ZoneInfo(zone))
            .strftime("%Y-%m-%d %H:%M:%S")
        )
    return None


class Database:
    def __init__(self, settings: Settings, models: list[type[Model]]):
        self.engines: dict[str, AsyncEngine] = {}
        self.replicas: dict[str, str] = {}
        self.routers: list[Any] = []
        for path in settings.DATABASE_ROUTERS:
            mod, name = path.rsplit(".", 1)
            self.routers.append(getattr(import_module(mod), name)())
        for alias, spec in settings.DATABASES.items():
            url = spec if isinstance(spec, str) else spec["url"]
            if isinstance(spec, dict) and spec.get("replica_of"):
                self.replicas[spec["replica_of"]] = alias
            engine = self.engines[alias] = create_async_engine(
                url, **(spec.get("options", {}) if isinstance(spec, dict) else {})
            )
            if url.startswith("sqlite"):
                event.listen(engine.sync_engine, "connect", foreign_keys)
        self.models = {m.__tablename__: m for m in models}
        self.aliases: dict[str, str] = {
            name: self.route(m, "write") for name, m in self.models.items()
        }
        for name, m in self.models.items():
            if self.aliases[name] not in self.engines:
                raise ValueError(f"Unknown database for {name}")
            for key in m.__table__.foreign_keys:
                if self.aliases.get(key.column.table.name) != self.aliases[name]:
                    raise CrossDatabaseQuery(name)

    def route(self, m: type[Model], op: str) -> str:
        for router in self.routers:
            fn = getattr(router, "db_for_" + op, None)
            if fn and (choice := fn(m)):
                return choice
        return getattr(m, "__database__", "default")

    def session(self, alias: str | None = None):
        db = self

        class RoutingSession(Session):
            def get_bind(self, mapper: Any = None, *, clause: Any = None, **kw: Any):
                names: set[str] = (
                    {t.name for t in visitors.iterate(clause) if isinstance(t, Table)}
                    if clause is not None
                    else set()
                )
                if mapper:
                    names.add(mapper.local_table.name)
                aliases = {db.aliases[n] for n in names if n in db.aliases}
                if len(aliases) > 1:
                    raise CrossDatabaseQuery(str(names))
                key = alias or next(iter(aliases), "default")
                if self._flushing or getattr(clause, "is_dml", False):
                    self.info["written"] = True
                elif not alias and not self.info.get("written"):
                    if mapper and db.route(mapper.class_, "read") != key:
                        key = db.route(mapper.class_, "read")
                    else:
                        key = db.replicas.get(key, key)
                return db.engines[key].sync_engine

        from .uploads import remove_orphans

        @event.listens_for(RoutingSession, "after_flush_postexec")
        def clean_deleted(session: Session, flush: Any):
            if any(deleted for deleted, _ in flush.states.values()):
                session.info.setdefault("removed_files", []).extend(remove_orphans(db, session))

        return AsyncSession(sync_session_class=RoutingSession, expire_on_commit=False)

    async def dispose(self):
        for e in self.engines.values():
            await e.dispose()
