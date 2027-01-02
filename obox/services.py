from __future__ import annotations

import inspect
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dc_field
from typing import TYPE_CHECKING, Any, ClassVar, cast

from sqlalchemy import delete, func, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from .db import Model, SoftDeleteMixin, Stamped, VersionMixin
from .fieldtypes import encode_pk, pk_condition

if TYPE_CHECKING:
    from .core import Context

__all__ = [
    "ModelService",
    "ProtectedDeleteError",
    "RelatedImpact",
    "collect_related",
    "get_service",
    "scoped_models",
]

_SERVICE_REGISTRY: dict[type[Model], type[ModelService[Any]]] = {}


class ProtectedDeleteError(ValueError):
    """Raised when deletion is blocked by protected (RESTRICT) foreign keys (§20.3)."""

    def __init__(self, message: str, *, protected: Sequence[RelatedImpact] = ()) -> None:
        super().__init__(message)
        self.message = message
        self.protected = list(protected)


@dataclass(frozen=True)
class RelatedImpact:
    model: type[Model]
    label: str
    count: int
    action: str  # "protected" | "cascade" | "set_null"
    field: str
    samples: list[str] = dc_field(default_factory=list[str])


async def collect_related(
    db: AsyncSession,
    obj: Model,
    models: Iterable[type[Model]],
    *,
    sample_limit: int = 5,
) -> tuple[list[RelatedImpact], list[RelatedImpact]]:
    """Inspect FK references to `obj`, returning (protected, affected) impacts (§20.2-20.3)."""
    target_table = obj.__tablename__
    pk = getattr(obj, "id", None)
    if pk is None:
        return [], []
    protected: list[RelatedImpact] = []
    affected: list[RelatedImpact] = []
    seen_pairs: set[tuple[str, str]] = set()
    for other in models:
        if other.__tablename__.startswith("obox_"):
            continue
        for column in other.__table__.columns:
            for fk_obj in column.foreign_keys:
                if fk_obj.column.table.name != target_table:
                    continue
                pair = (other.__tablename__, column.name)
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                col_attr = getattr(other, column.name)
                cond = col_attr == pk
                if issubclass(other, SoftDeleteMixin):
                    cond = cond & other.deleted_at.is_(None)
                count = int(
                    await db.scalar(select(func.count()).select_from(other).where(cond)) or 0
                )
                if count <= 0:
                    continue
                rows = list(await db.scalars(select(other).where(cond).limit(sample_limit)))
                samples = [str(r) for r in rows]
                ondelete = (fk_obj.ondelete or "RESTRICT").upper()
                model_label = other.__label__ or other.__name__
                if ondelete == "CASCADE":
                    affected.append(
                        RelatedImpact(
                            model=other,
                            label=model_label,
                            count=count,
                            action="cascade",
                            field=column.name,
                            samples=samples,
                        )
                    )
                elif ondelete == "SET NULL":
                    affected.append(
                        RelatedImpact(
                            model=other,
                            label=model_label,
                            count=count,
                            action="set_null",
                            field=column.name,
                            samples=samples,
                        )
                    )
                else:
                    protected.append(
                        RelatedImpact(
                            model=other,
                            label=model_label,
                            count=count,
                            action="protected",
                            field=column.name,
                            samples=samples,
                        )
                    )
    return protected, affected


def snapshot_model(obj: Model) -> dict[str, Any]:
    mapper = sa_inspect(type(obj))
    excluded = set(type(obj).__history_exclude__) | {"password_hash"}
    snap: dict[str, Any] = {}
    for col in mapper.columns:
        if col.key in excluded or col.info.get("hidden"):
            continue
        val = obj.__dict__.get(col.key)
        snap[col.key] = val
    return snap


async def _call_hook(fn: Any, *args: Any, **kwargs: Any) -> Any:
    if fn is None:
        return None
    result = fn(*args, **kwargs)
    return await result if inspect.isawaitable(result) else result


class ModelService[M: Model]:
    """Default service layer for a model with row-level scope, hooks, locking, and history (§6)."""

    model: ClassVar[type[Model]]

    def __init_subclass__(cls, model: type[Model] | None = None, **kw: Any) -> None:
        super().__init_subclass__(**kw)
        if model is not None:
            cls.model = model
        target = getattr(cls, "model", None)
        if target is not None and not vars(cls).get("__abstract__"):
            _SERVICE_REGISTRY[target] = cls

    def __init__(self, ctx: Context | None = None) -> None:
        self._ctx = ctx

    def _get_ctx(self, ctx: Context | None = None) -> Context:
        if ctx is not None:
            return ctx
        if self._ctx is not None:
            return self._ctx
        from .core import current

        active = current.get(None)
        if active is None:
            raise RuntimeError("ModelService requires an active Obox Context")
        return active

    def scope(self, user: Any) -> Any:
        """Return a row-level SQLAlchemy select() scoped for `user`, or None for all rows."""
        return None

    def get_queryset(
        self,
        ctx: Context | None = None,
        *,
        include_deleted: bool = False,
    ) -> Any:
        active = self._get_ctx(ctx)
        model = self.model
        stmt: Any = None
        if not active.elevated:
            scoped = self.scope(active.user)
            if scoped is None:
                stmt = active.q(model, include_deleted=include_deleted)
            elif isinstance(scoped, Mapping):
                from .query import where

                stmt = select(model).where(where(model, scoped, active))
            else:
                stmt = scoped
        else:
            stmt = select(model)
        if issubclass(model, SoftDeleteMixin) and not include_deleted:
            stmt = stmt.where(model.deleted_at.is_(None))
        return stmt

    async def get(
        self,
        pk: Any,
        *,
        ctx: Context | None = None,
        include_deleted: bool = False,
    ) -> M | None:
        active = self._get_ctx(ctx)
        try:
            cond = pk_condition(self.model, pk)
        except (ValueError, TypeError):
            return None
        stmt = self.get_queryset(active, include_deleted=include_deleted).where(cond)
        return cast("M | None", await active.db.scalar(stmt))

    async def before_create(self, obj: M, data: Mapping[str, Any]) -> None:
        return None

    async def after_create(self, obj: M) -> None:
        return None

    async def before_update(self, obj: M, data: Mapping[str, Any]) -> None:
        return None

    async def after_update(self, obj: M) -> None:
        return None

    async def before_delete(self, obj: M) -> None:
        return None

    async def after_delete(self, obj: M) -> None:
        return None

    async def create(
        self,
        data: Mapping[str, Any],
        *,
        ctx: Context | None = None,
        obj: M | None = None,
    ) -> M:
        active = self._get_ctx(ctx)
        model = self.model
        instance: M = obj if obj is not None else cast("M", model())
        mapper = sa_inspect(model)
        valid_cols = set(mapper.columns.keys())
        for key, value in data.items():
            if key in valid_cols and key != "id":
                setattr(instance, key, value)
        await _call_hook(self.before_create, instance, data)
        if isinstance(instance, Stamped) and getattr(instance, "created_by_id", None) is None:
            uid = getattr(active.user, "id", None)
            if uid is not None:
                instance.created_by_id = uid
        active.db.add(instance)
        await active.db.flush()
        if model.__history__:
            from .history import record_history

            await record_history(
                active,
                instance,
                "create",
                old_values={},
                new_values=snapshot_model(instance),
            )
        await _call_hook(self.after_create, instance)
        return instance

    async def update(
        self,
        obj: M,
        data: Mapping[str, Any],
        *,
        ctx: Context | None = None,
        expected_version: int | None = None,
    ) -> M:
        active = self._get_ctx(ctx)
        model = type(obj)
        if (
            expected_version is not None
            and isinstance(obj, VersionMixin)
            and int(obj.version) != int(expected_version)
        ):
            raise StaleDataError(
                f"Version conflict on {model.__name__}({obj.id}): "
                f"expected {expected_version}, found {obj.version}"
            )
        old_snap = snapshot_model(obj) if model.__history__ else {}
        mapper = sa_inspect(model)
        valid_cols = set(mapper.columns.keys())
        for key, value in data.items():
            if key in valid_cols and key not in ("id", "version"):
                setattr(obj, key, value)
        await _call_hook(self.before_update, obj, data)
        await active.db.flush()
        if model.__history__:
            from .history import record_history

            new_snap = snapshot_model(obj)
            if new_snap != old_snap:
                await record_history(
                    active,
                    obj,
                    "update",
                    old_values=old_snap,
                    new_values=new_snap,
                )
        await _call_hook(self.after_update, obj)
        return obj

    async def delete(
        self,
        obj: M,
        *,
        ctx: Context | None = None,
        soft: bool | None = None,
        attachment_policy: str = "purge",
        comment_policy: str = "keep",
        history_policy: str = "keep",
    ) -> None:
        active = self._get_ctx(ctx)
        model = type(obj)
        use_soft = (
            isinstance(obj, SoftDeleteMixin)
            if soft is None
            else (soft and isinstance(obj, SoftDeleteMixin))
        )
        old_snap = snapshot_model(obj) if model.__history__ else {}
        pk_str = encode_pk(obj)
        await _call_hook(self.before_delete, obj)
        if use_soft and isinstance(obj, SoftDeleteMixin):
            obj.soft_delete()
            await active.db.flush()
            action = "soft_delete"
        else:
            if attachment_policy == "purge":
                from .uploads import purge

                await purge(active, obj)
            if comment_policy == "purge":
                from .comments import Comment

                await active.db.execute(
                    delete(Comment).where(
                        Comment.table_name == model.__tablename__,
                        Comment.record_id == pk_str,
                    )
                )
            if history_policy == "purge":
                from .history import HistoryEntry

                await active.db.execute(
                    delete(HistoryEntry).where(
                        HistoryEntry.table_name == model.__tablename__,
                        HistoryEntry.record_id == pk_str,
                    )
                )
            try:
                await active.db.delete(obj)
                await active.db.flush()
            except IntegrityError as exc:
                raise ProtectedDeleteError(
                    "Cannot delete record because protected related records exist."
                ) from exc
            action = "delete"
        if model.__history__ and (action != "delete" or history_policy != "purge"):
            from .history import record_history

            await record_history(
                active,
                obj,
                action,
                old_values=old_snap,
                new_values={} if action == "delete" else snapshot_model(obj),
            )
        await _call_hook(self.after_delete, obj)

    async def restore(self, obj: M, *, ctx: Context | None = None) -> M:
        active = self._get_ctx(ctx)
        if not isinstance(obj, SoftDeleteMixin):
            raise TypeError(f"{type(obj).__name__} does not support soft delete / restore")
        old_snap = snapshot_model(obj) if type(obj).__history__ else {}
        obj.restore()
        await active.db.flush()
        if type(obj).__history__:
            from .history import record_history

            await record_history(
                active,
                obj,
                "restore",
                old_values=old_snap,
                new_values=snapshot_model(obj),
            )
        return obj

    async def bulk_update(
        self,
        objs: Sequence[M],
        data: Mapping[str, Any],
        *,
        ctx: Context | None = None,
    ) -> list[M]:
        active = self._get_ctx(ctx)
        return [await self.update(obj, data, ctx=active) for obj in objs]

    async def bulk_delete(
        self,
        objs: Sequence[M],
        *,
        ctx: Context | None = None,
        soft: bool | None = None,
    ) -> int:
        active = self._get_ctx(ctx)
        count = 0
        for obj in objs:
            await self.delete(obj, ctx=active, soft=soft)
            count += 1
        return count


def get_service[M: Model](model: type[M], ctx: Context | None = None) -> ModelService[M]:
    """Return the registered ModelService for `model`, or a default one."""
    service_cls = _SERVICE_REGISTRY.get(model)
    if service_cls is None:
        service_cls = type(f"Default{model.__name__}Service", (ModelService,), {"model": model})
    return cast("ModelService[M]", service_cls(ctx=ctx))


def scoped_models() -> set[type[Model]]:
    """Return all models whose ModelService overrides `scope()`."""
    return {
        model
        for model, svc_cls in _SERVICE_REGISTRY.items()
        if vars(svc_cls).get("scope") is not None
    }
