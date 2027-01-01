from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Any, ClassVar, TypedDict, cast
from zoneinfo import ZoneInfo

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    Table,
    TypeDecorator,
    UniqueConstraint,
    event,
    inspect,
    text,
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

from .settings import Settings, import_string
from .theme import Color

if TYPE_CHECKING:
    pass

__all__ = [
    "Choices",
    "CrossDatabaseQuery",
    "Database",
    "Mapped",
    "Model",
    "ModelConfig",
    "Router",
    "SoftDeleteMixin",
    "Stamped",
    "TimestampMixin",
    "Timestamped",
    "UTCDateTime",
    "VersionMixin",
    "col",
    "fk",
    "label",
    "owned",
    "ref",
    "rel",
    "reorder",
    "snake",
    "unaccent_text",
    "using_database",
    "utcnow",
]

_db_override: ContextVar[str | None] = ContextVar("obox_db_override", default=None)
_sticky_write: ContextVar[bool] = ContextVar("obox_sticky_write", default=False)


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


_MODEL_CONFIG_KEYS = frozenset(
    {
        "label",
        "unique",
        "indexes",
        "ordering",
        "history",
        "history_exclude",
        "comments",
        "managed",
        "database",
        "resource",
        "source",
        "table",
        "public_fields",
    }
)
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
    normalized = unicodedata.normalize("NFC", str(value))
    decomposed = unicodedata.normalize("NFD", normalized)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return stripped.replace("đ", "d").replace("Đ", "d").lower()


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


def _apply_model_config(cls: type[Model], raw_cfg: object, *, soft_delete: bool) -> bool:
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
    if "resource" in cfg and "source" in cfg:
        raise ValueError(f"{cls.__name__}: set either model_config['resource'] or 'source'")
    has_label = "label" in cfg
    if has_label:
        val = cfg["label"]
        if not isinstance(val, str):
            raise TypeError(f"{cls.__name__}.model_config['label'] must be a str")
        cls.__label__ = val
    for cfg_key, dunder in (
        ("table", "__tablename__"),
        ("database", "__database__"),
    ):
        if cfg_key in cfg:
            val = cfg[cfg_key]
            if not isinstance(val, str):
                raise TypeError(f"{cls.__name__}.model_config[{cfg_key!r}] must be a str")
            setattr(cls, dunder, val)
    if "resource" in cfg or "source" in cfg:
        res_key = "resource" if "resource" in cfg else "source"
        val = cfg[res_key]
        if not isinstance(val, str):
            raise TypeError(f"{cls.__name__}.model_config[{res_key!r}] must be a str")
        cls.__resource__ = val
        cls.__source__ = val
    if "ordering" in cfg:
        raw_ord = cfg["ordering"]
        if isinstance(raw_ord, (str, bytes)) or not isinstance(raw_ord, Sequence):
            raise TypeError(f"{cls.__name__}.model_config['ordering'] must be a sequence of str")
        cls.__ordering__ = [str(item) for item in cast("Sequence[object]", raw_ord)]
    if "history" in cfg:
        cls.__history__ = bool(cfg["history"])
    if "history_exclude" in cfg:
        raw_ex = cfg["history_exclude"]
        if isinstance(raw_ex, (str, bytes)) or not isinstance(raw_ex, Collection):
            raise TypeError(
                f"{cls.__name__}.model_config['history_exclude'] must be a collection of str"
            )
        cls.__history_exclude__ = {str(x) for x in cast("Collection[object]", raw_ex)}
    if "comments" in cfg:
        cls.__comments__ = bool(cfg["comments"])
    if "managed" in cfg:
        cls.__managed__ = bool(cfg["managed"])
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

    table_items: list[Any] = []
    tname = _table_name_for(cls)
    if "unique" in cfg:
        raw_unique = cfg["unique"]
        if isinstance(raw_unique, (str, bytes)) or not isinstance(raw_unique, Sequence):
            raise TypeError(
                f"{cls.__name__}.model_config['unique'] must be a sequence of field sequences"
            )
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
            col_names = cast("list[str]", cols)
            if soft_delete:
                idx_name = f"uq_{tname}_{'_'.join(col_names)}"
                table_items.append(
                    Index(
                        idx_name,
                        *col_names,
                        unique=True,
                        postgresql_where=text("deleted_at IS NULL"),
                        sqlite_where=text("deleted_at IS NULL"),
                    )
                )
            else:
                table_items.append(UniqueConstraint(*col_names))
    if "indexes" in cfg:
        raw_indexes = cfg["indexes"]
        if isinstance(raw_indexes, (str, bytes)) or not isinstance(raw_indexes, Sequence):
            raise TypeError(f"{cls.__name__}.model_config['indexes'] must be a sequence")
        for idx_spec in cast("Sequence[object]", raw_indexes):
            if isinstance(idx_spec, str):
                col_names = [idx_spec]
            elif isinstance(idx_spec, Sequence) and not isinstance(idx_spec, bytes):
                col_names = [str(c) for c in cast("Sequence[object]", idx_spec)]
            else:
                raise ValueError(f"{cls.__name__}.model_config['indexes']: invalid entry")
            if not col_names:
                raise ValueError(f"{cls.__name__}.model_config['indexes']: empty entry")
            idx_name = f"ix_{tname}_{'_'.join(col_names)}"
            table_items.append(Index(idx_name, *col_names))
    if table_items:
        _merge_table_args(cls, table_items)
    return has_label


class UTCDateTime(TypeDecorator[datetime]):
    impl = DateTime(timezone=True)
    cache_ok = True

    @property
    def python_type(self) -> type[datetime]:
        return datetime

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        return value.astimezone(UTC) if value and value.tzinfo else value

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        return value.replace(tzinfo=UTC) if value and not value.tzinfo else value


class Choices(StrEnum):
    """String enum carrying UI display labels (translatable) and optional theme colors."""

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


def utcnow() -> datetime:
    return datetime.now(UTC)


class TimestampMixin:
    """Built-in timestamps mixin (§4.9)."""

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
    """Built-in soft delete mixin (§4.9, §4.17, §20.5)."""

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
    """Built-in optimistic locking version mixin (§4.9, §6.7, §19.7)."""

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
            # Check already-registered mappers first for custom __tablename__
            for mapper in Model.registry.mappers:
                mcls = mapper.class_
                if mcls.__name__ == model_part and label(mcls) == app_part:
                    return f"{mcls.__tablename__}.id"
            return f"{app_part}_{snake(model_part)}.id"
        # Explicit "table.column"
        return target
    # Single model name in same app
    for mapper in Model.registry.mappers:
        if mapper.class_.__name__ == target:
            return f"{mapper.class_.__tablename__}.id"
    return f"{label(cls)}_{snake(target)}.id"


def _resolve_rel_target(cls: type[Model], target: type[Model] | str) -> Any:
    if isinstance(target, type):
        return target
    if target == "self":
        return cls
    if "." in target:
        _, _, model_part = target.partition(".")
        if model_part and model_part[0].isupper():
            return model_part
    return target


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
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "pk": "pk_%(table_name)s",
        }
    )

    @declared_attr
    def id(cls) -> Mapped[int]:  # noqa: N805
        return mapped_column(primary_key=True)

    def __init_subclass__(cls, **kw: Any) -> None:
        ns = vars(cls)
        is_abstract = bool(ns.get("__abstract__"))
        soft_delete = issubclass(cls, SoftDeleteMixin)

        # Reset inheritable ModelConfig defaults unless explicitly overridden
        if "__ordering__" not in ns:
            cls.__ordering__ = []
        if "__history__" not in ns:
            cls.__history__ = False
        if "__history_exclude__" not in ns:
            cls.__history_exclude__ = set()
        if "__comments__" not in ns:
            cls.__comments__ = False
        if "__managed__" not in ns:
            cls.__managed__ = True

        if "__tablename__" not in ns and not is_abstract:
            raw_cfg = ns.get("model_config")
            if not (isinstance(raw_cfg, Mapping) and "table" in raw_cfg):
                cls.__tablename__ = label(cls) + "_" + snake(cls.__name__)

        raw_cfg = ns.get("model_config")
        has_label = (
            _apply_model_config(cls, raw_cfg, soft_delete=soft_delete)
            if raw_cfg is not None
            else False
        )
        if not has_label:
            cls.__label__ = ns.get("__label__", None)

        default_resource = snake(cls.__name__)
        if "__resource__" not in vars(cls):
            cls.__resource__ = vars(cls).get("__source__", default_resource)
        cls.__source__ = vars(cls).get("__source__", cls.__resource__)

        # Wire VersionMixin optimistic locking
        if issubclass(cls, VersionMixin) and not is_abstract:
            existing_ma = dict(cast("Mapping[str, Any]", vars(cls).get("__mapper_args__", {})))
            if "version_id_col" not in existing_ma:
                # Create a class-local MappedColumn for version so version_id_col points to THIS
                # table's column (SQLAlchemy requires table-local Column object).
                ver_col = mapped_column(
                    Integer, nullable=False, default=1, server_default="1", info={"hidden": True}
                )
                cls.version = ver_col  # type: ignore[assignment]
                existing_ma["version_id_col"] = ver_col
                cls.__mapper_args__ = existing_ma

        # Resolve deferred fk() targets ("self", "app.Model") & soft-delete unique columns
        tname = _table_name_for(cls)
        soft_unique_indexes: list[Index] = []
        ns = vars(cls)
        for name, val in list(ns.items()):
            if not isinstance(val, MappedColumn):
                continue
            mapped_col = cast("MappedColumn[Any]", val)
            deferred_fk = mapped_col.column.info.pop("_fk_deferred", None)
            if deferred_fk is not None:
                raw_target, ondelete = cast("tuple[type[Model] | str, str]", deferred_fk)
                fk_ref = _resolve_fk_target(cls, raw_target)
                mapped_col.column.append_foreign_key(ForeignKey(fk_ref, ondelete=ondelete))
            if soft_delete and not is_abstract and mapped_col.column.unique:
                mapped_col.column.unique = False
                soft_unique_indexes.append(
                    Index(
                        f"uq_{tname}_{name}",
                        name,
                        unique=True,
                        postgresql_where=text("deleted_at IS NULL"),
                        sqlite_where=text("deleted_at IS NULL"),
                    )
                )
        if soft_unique_indexes:
            _merge_table_args(cls, soft_unique_indexes)

        # Wire explicit attachment() fields with automatic attribute-name inference (§25)
        ns = vars(cls)
        for name, val in list(ns.items()):
            if getattr(val, "_obox_attachment_spec", False):
                setattr(cls, name, val.build_relationship(name))

        # Wire explicit rel()/ref() without explicit foreign_keys to matching <name>_id column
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

        # Auto-create viewonly convenience relationship for fk() if not explicitly declared
        for name, val in list(ns.items()):
            if not isinstance(val, MappedColumn):
                continue
            mapped_col = cast("MappedColumn[Any]", val)
            if (fk_spec := mapped_col.column.info.get("_fk")) is not None:
                raw_target, rel_opt, guarded = cast(
                    "tuple[type[Model] | str, str | bool, bool]", fk_spec
                )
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
                target_arg = _resolve_rel_target(cls, raw_target)
                rel_kw: dict[str, Any] = {
                    "foreign_keys": [mapped_col],
                    "lazy": "raise",
                    "viewonly": True,
                    "info": {"guarded": guarded},
                }
                if raw_target == "self":
                    rel_kw["remote_side"] = [cls.id]
                setattr(cls, rel_name, relationship(target_arg, **rel_kw))

        super().__init_subclass__(**kw)
        if not is_abstract and hasattr(cls, "__table__"):
            cast("Table", cls.__table__).info["managed"] = cls.__managed__

    def __str__(self) -> str:
        return str(getattr(self, "name", self.id))

    @classmethod
    def scope(cls, ctx: Any) -> Any:
        return None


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
    """Thin wrapper over SQLAlchemy mapped_column() with Obox UI metadata (§4.3)."""
    merged_info: dict[str, Any] = {
        **(info or {}),
        "label": label,
        "help_text": help_text,
        "hidden": hidden,
        "readonly": readonly,
        "choices": choices,
    }
    return mapped_column(*args, info=merged_info, **kw)


def fk(
    model: type[Model] | str,
    ondelete: str = "RESTRICT",
    *,
    rel: str | bool = True,
    guarded: bool = False,
    info: dict[str, Any] | None = None,
    **kw: Any,
) -> Any:
    """Thin wrapper over mapped_column(ForeignKey(...)) accepting class, 'app.Model', or 'self'."""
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
    """Thin wrapper over SQLAlchemy relationship() defaulting to lazy='raise' (§4.6)."""
    merged_info: dict[str, Any] = {**(info or {}), "guarded": guarded}
    if "foreign_keys" not in kw and "primaryjoin" not in kw and "back_populates" not in kw:
        merged_info["_ref"] = (args, guarded, {**kw, "lazy": lazy})
    return relationship(*args, lazy=lazy, info=merged_info, **kw)


ref = rel


def owned(*args: Any, lazy: Any = "raise", **kw: Any) -> Any:
    """Relationship helper for owned one-to-many inline collections."""
    return relationship(
        *args,
        lazy=lazy,
        cascade="all, delete-orphan",
        info={"owned": True},
        **kw,
    )


async def reorder(
    db: AsyncSession,
    items: Sequence[Model],
    orders: Sequence[int] | None = None,
    *,
    field: str = "order",
) -> None:
    """Safely reorder rows subject to a unique (scope, order) constraint in two steps (§4.18).

    Works reliably on both PostgreSQL and SQLite by temporarily moving changed rows to
    non-colliding negative values, flushing, and then assigning final positions.
    """
    item_list = list(items)
    if not item_list:
        return
    item_cls = type(item_list[0])
    if orders is None:
        # Derive target orders from current attributes of modified items
        target_orders = [int(getattr(item, field)) for item in item_list]
        changed: list[tuple[Model, int]] = []
        used: set[int] = set()
        for item, target in zip(item_list, target_orders, strict=True):
            used.add(target)
            state = inspect(item)
            hist = state.attrs[field].history
            used.update(int(v) for v in hist.deleted if v is not None)
            if hist.has_changes():
                changed.append((item, target))
        for deleted_obj in db.deleted:
            if isinstance(deleted_obj, item_cls):
                val = getattr(deleted_obj, field, None)
                if val is not None:
                    used.add(int(val))
        if not changed:
            return
    else:
        if len(orders) != len(item_list):
            raise ValueError("orders must match the length of items")
        target_orders = [int(o) for o in orders]
        used = set(target_orders)
        for item in item_list:
            cur = getattr(item, field, None)
            if cur is not None:
                used.add(int(cur))
        for deleted_obj in db.deleted:
            if isinstance(deleted_obj, item_cls):
                val = getattr(deleted_obj, field, None)
                if val is not None:
                    used.add(int(val))
        changed = [
            (item, target)
            for item, target in zip(item_list, target_orders, strict=True)
            if getattr(item, field, None) != target
        ]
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
    """Base DB router (§6.12); sync methods because SQLAlchemy selects binds synchronously."""

    def db_for_read(self, model: type[Model]) -> str | None:
        return None

    def db_for_write(self, model: type[Model]) -> str | None:
        return None

    def allow_migrate(self, db: str, app_label: str, model_name: str) -> bool | None:
        return None


@contextmanager
def using_database(alias: str) -> Generator[None, None, None]:
    """Explicitly route queries inside this block to the given database alias (§6.13)."""
    token = _db_override.set(alias)
    try:
        yield
    finally:
        _db_override.reset(token)


@contextmanager
def sticky_write_reads(active: bool = True) -> Generator[None, None, None]:
    """Force reads in this block to use the write database (replica stickiness §6.15)."""
    token = _sticky_write.set(active)
    try:
        yield
    finally:
        _sticky_write.reset(token)


def foreign_keys(conn: Any, _: Any) -> None:
    conn.execute("PRAGMA foreign_keys=ON")

    def lower(value: str | None) -> str | None:
        return unicodedata.normalize("NFC", str(value)).lower() if value is not None else None

    conn.create_function("lower", 1, lower)
    conn.create_function("obox_unaccent", 1, unaccent_text)
    conn.create_function("obox_local", 2, local_time)


def local_time(value: str | None, zone: str) -> str | None:
    if value:
        return (
            datetime.fromisoformat(value)
            .replace(tzinfo=UTC)
            .astimezone(ZoneInfo(zone))
            .strftime("%Y-%m-%d %H:%M:%S")
        )
    return None


class Database:
    def __init__(self, settings: Settings, models: list[type[Model]]) -> None:
        if "default" not in settings.DATABASES:
            raise ValueError("DATABASES must define a 'default' database")
        self.engines: dict[str, AsyncEngine] = {}
        self.replicas: dict[str, str] = {}
        self.routers: list[Any] = []
        for router_path in settings.DATABASE_ROUTERS:
            router_cls = import_string(router_path)
            self.routers.append(router_cls() if callable(router_cls) else router_cls)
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
        # Built-in framework tables always live in `default` (§6.16)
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
                    # Check router db_for_read on mapper or table model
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

        from .uploads import remove_orphans

        @event.listens_for(RoutingSession, "after_flush_postexec")
        def clean_deleted(session: Session, flush: Any) -> None:
            if any(deleted for deleted, _ in flush.states.values()):
                session.info.setdefault("removed_files", []).extend(remove_orphans(db, session))

        return AsyncSession(sync_session_class=RoutingSession, expire_on_commit=False)

    async def dispose(self) -> None:
        for engine in self.engines.values():
            await engine.dispose()
