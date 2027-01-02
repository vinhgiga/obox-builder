from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Collection, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, ClassVar, TypedDict, cast
from zoneinfo import ZoneInfo

from sqlalchemy import Enum as SAEnum
from sqlalchemy import (
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Table,
    UniqueConstraint,
    event,
    inspect,
    text,
)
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

from obox.infra.runtime import DEFAULT_METADATA, Color, UTCDateTime, import_string, utcnow
from obox.infra.settings import Settings

_db_override: ContextVar[str | None] = ContextVar("obox_db_override", default=None)
_sticky_write: ContextVar[bool] = ContextVar("obox_sticky_write", default=False)
_orphan_cleaners: list[Callable[[Database, Session], Iterable[str]]] = []


def register_orphan_cleaner(fn: Callable[[Database, Session], Iterable[str]]) -> None:
    if fn not in _orphan_cleaners:
        _orphan_cleaners.append(fn)


def run_orphan_cleaners(database: Database, session: Session) -> list[str]:
    out: list[str] = []
    for cleaner in _orphan_cleaners:
        out.extend(cleaner(database, session))
    return out


class ModelConfig(TypedDict, total=False):
    label: str
    unique: Sequence[Sequence[str]]
    indexes: Sequence[Sequence[str] | str]
    ordering: Sequence[str]
    history: bool
    history_exclude: Collection[str]
    comments: bool
    managed: bool
    database: str
    resource: str
    source: str
    table: str
    public_fields: Collection[str]


_MODEL_CONFIG_DUNDERS = (
    ("table", "__tablename__"),
    ("resource", "__resource__"),
    ("source", "__source__"),
    ("database", "__database__"),
    ("public_fields", "__public_fields__"),
)


def snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def label(cls: type[Any]) -> str:
    return cls.__module__.split(".")[-2] if "." in cls.__module__ else cls.__module__


def unaccent_text(value: str | None) -> str | None:
    if value is None:
        return None
    decomposed = unicodedata.normalize("NFD", unicodedata.normalize("NFC", str(value)))
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return stripped.replace("đ", "d").replace("Đ", "d").lower()


def is_attachment(m: type[Model], key: str) -> bool:
    rel_prop = inspect(m).relationships.get(key)
    return bool(rel_prop is not None and rel_prop.info.get("attachments"))


def attachment_config(m: type[Model], key: str) -> dict[str, Any]:
    rel_prop = inspect(m).relationships.get(key)
    if rel_prop is None or not rel_prop.info.get("attachments"):
        return {}
    return dict(rel_prop.info)


def _merge_table_args(cls: type[Model], items: Sequence[Any]) -> None:
    if not items:
        return
    existing = vars(cls).get("__table_args__")
    if existing is None:
        merged: Any = tuple(items)
    elif isinstance(existing, dict):
        merged = (*items, existing)
    elif isinstance(existing, tuple):
        if existing and isinstance(existing[-1], dict):
            merged = (*existing[:-1], *items, existing[-1])
        else:
            merged = (*existing, *items)
    else:
        raise TypeError(f"{cls.__name__}.__table_args__ must be a tuple or dict")
    cls.__table_args__ = merged


def _table_name_for(cls: type[Model]) -> str:
    return vars(cls).get("__tablename__") or (label(cls) + "_" + snake(cls.__name__))


def _soft_unique_index(tname: str, cols: Sequence[str]) -> Index:
    return Index(
        f"uq_{tname}_{'_'.join(cols)}",
        *cols,
        unique=True,
        postgresql_where=text("deleted_at IS NULL"),
        sqlite_where=text("deleted_at IS NULL"),
    )


def _str_list(v: Any) -> list[str]:
    return [str(x) for x in v]


def _str_set(v: Any) -> set[str]:
    return {str(x) for x in v}


_MODEL_CONFIG_FIELDS: tuple[tuple[str, str, Callable[[Any], Any]], ...] = (
    ("label", "__label__", str),
    ("table", "__tablename__", str),
    ("database", "__database__", str),
    ("ordering", "__ordering__", _str_list),
    ("history", "__history__", bool),
    ("history_exclude", "__history_exclude__", _str_set),
    ("comments", "__comments__", bool),
    ("managed", "__managed__", bool),
    ("public_fields", "__public_fields__", _str_set),
)
_MODEL_CONFIG_KEYS = frozenset(
    {k for k, _, _ in _MODEL_CONFIG_FIELDS} | {"unique", "indexes", "resource", "source"}
)


def _build_config_constraints(
    cls: type[Model], cfg: Mapping[str, Any], *, soft_delete: bool
) -> list[Any]:
    items: list[Any] = []
    tname = _table_name_for(cls)
    for group in cfg.get("unique", ()):
        col_names = [str(c) for c in group]
        if not col_names:
            raise ValueError(f"{cls.__name__}.model_config['unique']: empty entry")
        items.append(
            _soft_unique_index(tname, col_names) if soft_delete else UniqueConstraint(*col_names)
        )
    for idx_spec in cfg.get("indexes", ()):
        col_names = [idx_spec] if isinstance(idx_spec, str) else [str(c) for c in idx_spec]
        if not col_names:
            raise ValueError(f"{cls.__name__}.model_config['indexes']: empty entry")
        items.append(Index(f"ix_{tname}_{'_'.join(col_names)}", *col_names))
    return items


def _apply_model_config(cls: type[Model], raw_cfg: object, *, soft_delete: bool) -> bool:
    if not isinstance(raw_cfg, Mapping):
        raise TypeError(f"{cls.__name__}.model_config must be a mapping")
    cfg = cast("Mapping[str, Any]", raw_cfg)
    if unknown := set(cfg) - _MODEL_CONFIG_KEYS:
        raise ValueError(f"{cls.__name__}.model_config has unknown keys: {sorted(unknown)}")
    ns = vars(cls)
    for cfg_key, dunder in _MODEL_CONFIG_DUNDERS:
        if cfg_key in cfg and dunder in ns:
            raise ValueError(f"{cls.__name__}: set either model_config[{cfg_key!r}] or {dunder}")
    if "resource" in cfg and "source" in cfg:
        raise ValueError(f"{cls.__name__}: set either model_config['resource'] or 'source'")
    for cfg_key, dunder, conv in _MODEL_CONFIG_FIELDS:
        if cfg_key in cfg:
            setattr(cls, dunder, conv(cfg[cfg_key]))
    if "resource" in cfg or "source" in cfg:
        cls.__resource__ = cls.__source__ = str(cfg.get("resource", cfg.get("source")))
    if table_items := _build_config_constraints(cls, cfg, soft_delete=soft_delete):
        _merge_table_args(cls, table_items)
    return "label" in cfg


class Choices(StrEnum):
    label: str
    color: Color | None

    def __new__(cls, value: str, label: str = "", color: Color | None = None) -> Choices:
        obj = str.__new__(cls, value)
        obj._value_ = value
        obj.label = label or value
        obj.color = color
        return obj

    @classmethod
    def options(cls) -> list[tuple[str, str]]:
        return [(member.value, str(member.label)) for member in cls]

    @classmethod
    def colors(cls) -> dict[str, Color]:
        return {member.value: member.color for member in cls if member.color is not None}


def _choice_values(enum_cls: type[Choices]) -> list[str]:
    return [member.value for member in enum_cls]


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, info={"readonly": True}
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, onupdate=utcnow, info={"readonly": True}
    )


Timestamped = TimestampMixin


class Stamped(TimestampMixin):
    created_by_id: Mapped[int] = mapped_column(
        ForeignKey("obox_user.id", ondelete="RESTRICT"), info={"readonly": True}
    )


class SoftDeleteMixin:
    deleted_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(), nullable=True, default=None, info={"hidden": True, "readonly": True}
    )

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    def soft_delete(self) -> None:
        self.deleted_at = utcnow()

    def restore(self) -> None:
        self.deleted_at = None


class VersionMixin:
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1", info={"hidden": True}
    )


def _resolve_fk_target(cls: type[Model], target: type[Model] | str) -> str:
    if isinstance(target, type):
        return f"{target.__tablename__}.id"
    if target == "self":
        return f"{_table_name_for(cls)}.id"
    if "." in target:
        app_part, _, model_part = target.partition(".")
        if model_part and model_part[0].isupper():
            for mapper in Model.registry.mappers:
                mcls = mapper.class_
                if mcls.__name__ == model_part and label(mcls) == app_part:
                    return f"{mcls.__tablename__}.id"
            return f"{app_part}_{snake(model_part)}.id"
        return target
    for mapper in Model.registry.mappers:
        if mapper.class_.__name__ == target:
            return f"{mapper.class_.__tablename__}.id"
    return f"{label(cls)}_{snake(target)}.id"


def _wire_model_columns(cls: type[Model], *, is_abstract: bool, soft_delete: bool) -> None:
    if issubclass(cls, VersionMixin) and not is_abstract:
        existing_ma = dict(cast("Mapping[str, Any]", vars(cls).get("__mapper_args__", {})))
        if "version_id_col" not in existing_ma:
            ver_col = mapped_column(
                Integer, nullable=False, default=1, server_default="1", info={"hidden": True}
            )
            cls.version = ver_col  # type: ignore[assignment]
            existing_ma["version_id_col"] = ver_col
            cls.__mapper_args__ = existing_ma
    tname = _table_name_for(cls)
    soft_unique_indexes: list[Index] = []
    for name, val in list(vars(cls).items()):
        if not isinstance(val, MappedColumn):
            continue
        mapped_col = cast("MappedColumn[Any]", val)
        if (deferred_fk := mapped_col.column.info.pop("_fk_deferred", None)) is not None:
            raw_target, ondelete = cast("tuple[type[Model] | str, str]", deferred_fk)
            mapped_col.column.append_foreign_key(
                ForeignKey(_resolve_fk_target(cls, raw_target), ondelete=ondelete)
            )
        if soft_delete and not is_abstract and mapped_col.column.unique:
            mapped_col.column.unique = False
            soft_unique_indexes.append(_soft_unique_index(tname, [name]))
    if soft_unique_indexes:
        _merge_table_args(cls, soft_unique_indexes)


def _wire_model_relations(cls: type[Model]) -> None:
    ns = vars(cls)
    for name, val in list(ns.items()):
        if getattr(val, "_obox_attachment_spec", False):
            setattr(cls, name, val.build_relationship(name))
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
                        rel(*r_args, guarded=r_guarded, foreign_keys=[mapped_fk], **r_kw),
                    )


class Model(DeclarativeBase):
    model_config: ClassVar[ModelConfig] = {}
    __label__: ClassVar[str | None] = None
    __resource__: ClassVar[str]
    __source__: ClassVar[str]
    __ordering__: ClassVar[list[str]] = []
    __history__: ClassVar[bool] = False
    __history_exclude__: ClassVar[set[str]] = set()
    __comments__: ClassVar[bool] = False
    __managed__: ClassVar[bool] = True
    __public_fields__: ClassVar[set[str]]
    __database__: ClassVar[str]

    type_annotation_map = {
        datetime: UTCDateTime(),
        Decimal: Numeric(18, 2),
        Choices: SAEnum(native_enum=False, values_callable=_choice_values),
    }
    metadata = DEFAULT_METADATA

    @declared_attr
    def id(cls) -> Mapped[int]:  # noqa: N805
        return mapped_column(primary_key=True)

    def __init_subclass__(cls, **kw: Any) -> None:
        ns = vars(cls)
        is_abstract = bool(ns.get("__abstract__"))
        soft_delete = issubclass(cls, SoftDeleteMixin)
        for attr, default in (
            ("__ordering__", list[str]()),
            ("__history__", False),
            ("__history_exclude__", set[str]()),
            ("__comments__", False),
            ("__managed__", True),
        ):
            if attr not in ns:
                setattr(cls, attr, default)
        raw_cfg: Any = ns.get("model_config")
        if (
            "__tablename__" not in ns
            and not is_abstract
            and not (isinstance(raw_cfg, Mapping) and "table" in raw_cfg)
        ):
            cls.__tablename__ = label(cls) + "_" + snake(cls.__name__)
        has_label = (
            _apply_model_config(cls, cast("object", raw_cfg), soft_delete=soft_delete)
            if raw_cfg is not None
            else False
        )
        if not has_label:
            cls.__label__ = ns.get("__label__", None)
        default_resource = snake(cls.__name__)
        if "__resource__" not in vars(cls):
            cls.__resource__ = vars(cls).get("__source__", default_resource)
        cls.__source__ = vars(cls).get("__source__", cls.__resource__)
        _wire_model_columns(cls, is_abstract=is_abstract, soft_delete=soft_delete)
        _wire_model_relations(cls)
        super().__init_subclass__(**kw)
        if not is_abstract and hasattr(cls, "__table__"):
            cast("Table", cls.__table__).info["managed"] = cls.__managed__

    def __str__(self) -> str:
        return str(getattr(self, "name", self.id))


def col(
    *args: Any,
    label: str | None = None,
    help_text: str | None = None,
    hidden: bool = False,
    readonly: bool = False,
    choices: Any = None,
    info: dict[str, Any] | None = None,
    **kw: Any,
) -> Any:
    return mapped_column(
        *args,
        info={
            **(info or {}),
            "label": label,
            "help_text": help_text,
            "hidden": hidden,
            "readonly": readonly,
            "choices": choices,
        },
        **kw,
    )


def fk(
    model: type[Model] | str,
    ondelete: str = "RESTRICT",
    *,
    info: dict[str, Any] | None = None,
    **kw: Any,
) -> Any:
    merged_info = dict(info) if info else {}
    if isinstance(model, type):
        return col(ForeignKey(model.id, ondelete=ondelete), info=merged_info, **kw)
    merged_info["_fk_deferred"] = (model, ondelete)
    return col(info=merged_info, **kw)


def rel(
    *args: Any,
    lazy: Any = "raise",
    guarded: bool = False,
    info: dict[str, Any] | None = None,
    **kw: Any,
) -> Any:
    merged_info: dict[str, Any] = {**(info or {}), "guarded": guarded}
    if "foreign_keys" not in kw and "primaryjoin" not in kw and "back_populates" not in kw:
        merged_info["_ref"] = (args, guarded, {**kw, "lazy": lazy})
    return relationship(*args, lazy=lazy, info=merged_info, **kw)


ref = rel


def owned(*args: Any, lazy: Any = "raise", **kw: Any) -> Any:
    return relationship(*args, lazy=lazy, cascade="all, delete-orphan", info={"owned": True}, **kw)


async def reorder(
    db: AsyncSession,
    items: Sequence[Model],
    orders: Sequence[int] | None = None,
    *,
    field: str = "order",
) -> None:
    item_list = list(items)
    if not item_list:
        return
    item_cls = type(item_list[0])
    if orders is not None and len(orders) != len(item_list):
        raise ValueError("orders must match the length of items")
    target_orders = (
        [int(getattr(item, field)) for item in item_list]
        if orders is None
        else [int(o) for o in orders]
    )
    used: set[int] = set(target_orders) | {
        int(val)
        for deleted_obj in db.deleted
        if isinstance(deleted_obj, item_cls)
        and (val := getattr(deleted_obj, field, None)) is not None
    }
    changed: list[tuple[Model, int]] = []
    for item, target in zip(item_list, target_orders, strict=True):
        if orders is None:
            hist = inspect(item).attrs[field].history
            used.update(int(v) for v in hist.deleted if v is not None)
            if hist.has_changes():
                changed.append((item, target))
        else:
            if (cur := getattr(item, field, None)) is not None:
                used.add(int(cur))
            if cur != target:
                changed.append((item, target))
    if not changed:
        return
    temp = min(used, default=0) - 1
    for item, _ in changed:
        setattr(item, field, temp)
        temp -= 1
    await db.flush()
    for item, target in changed:
        setattr(item, field, target)
    await db.flush()


class CrossDatabaseQuery(ValueError):  # noqa: N818
    pass


class Router:
    def db_for_read(self, model: type[Model]) -> str | None:
        return None

    def db_for_write(self, model: type[Model]) -> str | None:
        return None

    def allow_migrate(self, db: str, app_label: str, model_name: str) -> bool | None:
        return None


@contextmanager
def using_database(alias: str) -> Generator[None, None, None]:
    token = _db_override.set(alias)
    try:
        yield
    finally:
        _db_override.reset(token)


@contextmanager
def sticky_write_reads(active: bool = True) -> Generator[None, None, None]:
    token = _sticky_write.set(active)
    try:
        yield
    finally:
        _sticky_write.reset(token)


def local_time(value: str | None, zone: str) -> str | None:
    if value:
        return (
            datetime.fromisoformat(value)
            .replace(tzinfo=UTC)
            .astimezone(ZoneInfo(zone))
            .strftime("%Y-%m-%d %H:%M:%S")
        )
    return None


def foreign_keys(conn: Any, _: Any) -> None:
    conn.execute("PRAGMA foreign_keys=ON")

    def lower(v: str | None) -> str | None:
        return unicodedata.normalize("NFC", str(v)).lower() if v is not None else None

    conn.create_function("lower", 1, lower)
    conn.create_function("obox_unaccent", 1, unaccent_text)
    conn.create_function("obox_local", 2, local_time)


class Database:
    def __init__(self, settings: Settings, models: list[type[Model]]) -> None:
        if "default" not in settings.DATABASES:
            raise ValueError("DATABASES must define a 'default' database")
        self.engines: dict[str, AsyncEngine] = {}
        self.replicas: dict[str, str] = {}
        self.routers: list[Any] = [
            cls() if callable(cls) else cls
            for cls in (import_string(p) for p in settings.DATABASE_ROUTERS)
        ]
        for alias, spec in settings.DATABASES.items():
            url = spec if isinstance(spec, str) else spec["url"]
            if isinstance(spec, dict) and spec.get("replica_of"):
                self.replicas[spec["replica_of"]] = alias
            options = dict(spec.get("options", {})) if isinstance(spec, dict) else {}
            engine = self.engines[alias] = create_async_engine(url, **options)
            if url.startswith("sqlite"):
                event.listen(engine.sync_engine, "connect", foreign_keys)
        self.models: dict[str, type[Model]] = {m.__tablename__: m for m in models}
        self.aliases: dict[str, str] = {
            name: self.route(m, "write") for name, m in self.models.items()
        }
        for name, m in self.models.items():
            if self.aliases[name] not in self.engines:
                raise ValueError(f"Unknown database {self.aliases[name]!r} for {name}")
            for key in m.__table__.foreign_keys:
                target_table = key.column.table.name
                if (
                    target_table in self.aliases
                    and self.aliases[target_table] != self.aliases[name]
                ):
                    raise CrossDatabaseQuery(f"Cross-database FK from {name} to {target_table}")

    def route(self, m: type[Model], op: str) -> str:
        if m.__tablename__.startswith("obox_"):
            return "default"
        for router in self.routers:
            fn = getattr(router, "db_for_" + op, None)
            if fn and (choice := fn(m)):
                return str(choice)
        return getattr(m, "__database__", "default")

    def using(self, alias: str) -> Any:
        if alias not in self.engines:
            raise ValueError(f"Unknown database alias {alias!r}")
        return using_database(alias)

    def session(self, alias: str | None = None) -> AsyncSession:
        db = self

        class RoutingSession(Session):
            def get_bind(self, mapper: Any = None, *, clause: Any = None, **kw: Any) -> Any:
                override = alias or _db_override.get()
                names: set[str] = (
                    {t.name for t in visitors.iterate(clause) if isinstance(t, Table)}
                    if clause is not None
                    else set()
                )
                if mapper is not None:
                    names.add(mapper.local_table.name)
                aliases = {db.aliases[n] for n in names if n in db.aliases}
                if len(aliases) > 1 and not override:
                    raise CrossDatabaseQuery(str(names))
                key = override or next(iter(aliases), "default")
                if self._flushing or getattr(clause, "is_dml", False):
                    self.info["written"] = True
                elif not override and not self.info.get("written") and not _sticky_write.get():
                    target_model: type[Model] | None = (
                        mapper.class_
                        if mapper is not None
                        else (db.models.get(next(iter(names))) if len(names) == 1 else None)
                    )
                    if target_model is not None:
                        read_db = db.route(target_model, "read")
                        key = read_db if read_db != key else db.replicas.get(key, key)
                    else:
                        key = db.replicas.get(key, key)
                return db.engines[key].sync_engine

        @event.listens_for(RoutingSession, "after_flush_postexec")
        def clean_deleted(session: Session, flush: Any) -> None:
            if _orphan_cleaners and any(deleted for deleted, _ in flush.states.values()):
                for cleaner in _orphan_cleaners:
                    session.info.setdefault("removed_files", []).extend(cleaner(db, session))

        return AsyncSession(sync_session_class=RoutingSession, expire_on_commit=False)

    async def dispose(self) -> None:
        for engine in self.engines.values():
            await engine.dispose()
