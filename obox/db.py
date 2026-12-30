from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Any, ClassVar, TypedDict, cast

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from .core import Settings
import re
from datetime import UTC, datetime
from enum import StrEnum
from importlib import import_module
from zoneinfo import ZoneInfo

from sqlalchemy import (
    DateTime,
    ForeignKey,
    MetaData,
    Table,
    TypeDecorator,
    UniqueConstraint,
    event,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    MappedColumn,
    Relationship,
    Session,
    declared_attr,
    mapped_column,
    relationship,
)
from sqlalchemy.sql import visitors

from .theme import Color


class ModelConfig(TypedDict, total=False):
    label: str
    unique: Sequence[Sequence[str]]
    table: str
    source: str
    database: str
    public_fields: Collection[str]


_MODEL_CONFIG_KEYS = frozenset({"label", "unique", "table", "source", "database", "public_fields"})
_MODEL_CONFIG_DUNDERS = (
    ("table", "__tablename__"),
    ("source", "__source__"),
    ("database", "__database__"),
    ("public_fields", "__public_fields__"),
)


def _merge_unique_constraints(cls: type[Model], constraints: list[UniqueConstraint]) -> None:
    existing = vars(cls).get("__table_args__")
    if existing is None:
        merged: Any = tuple(constraints)
    elif isinstance(existing, dict):
        merged = (*constraints, existing)
    elif isinstance(existing, tuple):
        if existing and isinstance(existing[-1], dict):
            merged = (*existing[:-1], *constraints, existing[-1])
        else:
            merged = (*existing, *constraints)
    else:
        raise TypeError(f"{cls.__name__}.__table_args__ must be a tuple or dict")
    cls.__table_args__ = merged


def _apply_model_config(cls: type[Model], raw_cfg: object) -> bool:
    if not isinstance(raw_cfg, Mapping):
        raise TypeError(f"{cls.__name__}.model_config must be a mapping")
    cfg = cast("Mapping[str, Any]", raw_cfg)
    unknown = set(cfg) - _MODEL_CONFIG_KEYS
    if unknown:
        raise ValueError(f"{cls.__name__}.model_config has unknown keys: {sorted(unknown)}")
    ns = vars(cls)
    for cfg_key, dunder in _MODEL_CONFIG_DUNDERS:
        if cfg_key in cfg and dunder in ns:
            raise ValueError(f"{cls.__name__}: set either model_config[{cfg_key!r}] or {dunder}")
    has_label = "label" in cfg
    if has_label:
        val = cfg["label"]
        if not isinstance(val, str):
            raise TypeError(f"{cls.__name__}.model_config['label'] must be a str")
        cls.__label__ = val
    for cfg_key, dunder in _MODEL_CONFIG_DUNDERS[:3]:
        if cfg_key in cfg:
            val = cfg[cfg_key]
            if not isinstance(val, str):
                raise TypeError(f"{cls.__name__}.model_config[{cfg_key!r}] must be a str")
            setattr(cls, dunder, val)
    if "public_fields" in cfg:
        raw_fields = cfg["public_fields"]
        if isinstance(raw_fields, (str, bytes)) or not isinstance(raw_fields, Collection):
            raise TypeError(
                f"{cls.__name__}.model_config['public_fields'] must be a collection of str"
            )
        field_items = list(cast("Collection[object]", raw_fields))
        if not all(isinstance(item, str) for item in field_items):
            raise TypeError(
                f"{cls.__name__}.model_config['public_fields'] must be a collection of str"
            )
        cls.__public_fields__ = set(cast("list[str]", field_items))
    if "unique" in cfg:
        raw_unique = cfg["unique"]
        if isinstance(raw_unique, (str, bytes)) or not isinstance(raw_unique, Sequence):
            raise TypeError(
                f"{cls.__name__}.model_config['unique'] must be a sequence of field sequences"
            )
        constraints: list[UniqueConstraint] = []
        for group in cast("Sequence[object]", raw_unique):
            if isinstance(group, (str, bytes)) or not isinstance(group, Sequence) or not group:
                raise ValueError(
                    f"{cls.__name__}.model_config['unique'] entries must be "
                    "non-empty field sequences"
                )
            cols = list(cast("Sequence[object]", group))
            if not all(isinstance(col_name, str) and col_name for col_name in cols):
                raise ValueError(
                    f"{cls.__name__}.model_config['unique'] entries must contain "
                    "non-empty str names"
                )
            constraints.append(UniqueConstraint(*cast("list[str]", cols)))
        if constraints:
            _merge_unique_constraints(cls, constraints)
    return has_label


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
    model_config: ClassVar[ModelConfig] = {}
    __label__: ClassVar[str | None] = None
    __source__: ClassVar[str]
    __public_fields__: ClassVar[set[str]]
    __database__: ClassVar[str]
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
        ns = vars(cls)
        raw_cfg = ns.get("model_config")
        has_label = _apply_model_config(cls, raw_cfg) if raw_cfg is not None else False
        if not has_label:
            cls.__label__ = ns.get("__label__", None)
        if "__tablename__" not in vars(cls) and not vars(cls).get("__abstract__"):
            cls.__tablename__ = label(cls) + "_" + snake(cls.__name__)
        cls.__source__ = vars(cls).get("__source__", snake(cls.__name__))
        ns = vars(cls)
        for name, val in list(ns.items()):
            if isinstance(val, Relationship) and (spec := val.info.pop("_ref", None)) is not None:
                fk_col = ns.get(f"{name}_id")
                if isinstance(fk_col, MappedColumn):
                    mapped_fk = cast("MappedColumn[Any]", fk_col)
                    if mapped_fk.column.foreign_keys:
                        r_args, r_guarded, r_kw = cast(
                            "tuple[tuple[Any, ...], bool, dict[str, Any]]", spec
                        )
                        setattr(
                            cls,
                            name,
                            ref(*r_args, guarded=r_guarded, foreign_keys=[mapped_fk], **r_kw),
                        )
        for name, val in list(ns.items()):
            if not isinstance(val, MappedColumn):
                continue
            mapped_col = cast("MappedColumn[Any]", val)
            if (fk_spec := mapped_col.column.info.get("_fk")) is not None:
                target, rel_opt, guarded = cast("tuple[type[Model], str | bool, bool]", fk_spec)
                if isinstance(rel_opt, str):
                    rel_name = rel_opt
                    if hasattr(cls, rel_name):
                        raise ValueError(
                            f"{cls.__name__}: relationship {rel_name!r} for {name} "
                            "collides with existing attribute"
                        )
                elif name.endswith("_id") and len(name) > 3:
                    rel_name = name[:-3]
                    if hasattr(cls, rel_name):
                        continue
                else:
                    continue
                setattr(
                    cls,
                    rel_name,
                    relationship(
                        target,
                        foreign_keys=[mapped_col],
                        lazy="raise_on_sql",
                        viewonly=True,
                        info={"guarded": guarded},
                    ),
                )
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
    info: dict[str, Any] | None = None,
    **kw: Any,
):
    merged_info: dict[str, Any] = {
        **(info or {}),
        "label": label,
        "hidden": hidden,
        "readonly": readonly,
        "choices": choices,
    }
    return mapped_column(*args, info=merged_info, **kw)


def fk(
    model: type[Model],
    ondelete: str = "RESTRICT",
    *,
    rel: str | bool = True,
    guarded: bool = False,
    info: dict[str, Any] | None = None,
    **kw: Any,
):
    rel_arg = cast("object", rel)
    if isinstance(rel_arg, str):
        if not rel_arg.isidentifier() or rel_arg.startswith("_"):
            raise ValueError(f"Invalid relationship name {rel_arg!r}")
    elif not isinstance(rel_arg, bool):
        raise TypeError("fk() rel must be a bool or valid identifier string")
    if rel is False and guarded:
        raise ValueError("fk() guarded=True requires rel not to be False")
    merged_info = dict(info) if info else {}
    if rel is not False:
        merged_info["_fk"] = (model, rel, guarded)
    return col(ForeignKey(model.id, ondelete=ondelete), info=merged_info, **kw)


def ref(
    *args: Any,
    guarded: bool = False,
    info: dict[str, Any] | None = None,
    **kw: Any,
):
    merged_info: dict[str, Any] = {**(info or {}), "guarded": guarded}
    if "foreign_keys" not in kw and "primaryjoin" not in kw:
        merged_info["_ref"] = (args, guarded, kw)
    return relationship(*args, lazy="raise_on_sql", info=merged_info, **kw)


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
