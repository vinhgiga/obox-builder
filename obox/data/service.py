from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dc_field
from typing import Any, ClassVar, cast

from sqlalchemy import delete, func, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError
from starlette.exceptions import HTTPException

from obox.infra.runtime import DomainError, current

from .codecs import encode_pk, pk_condition
from .filters import where
from .history import HistoryEntry, record_history
from .model import Model, SoftDeleteMixin, Stamped, VersionMixin

SERVICE_REGISTRY: dict[type[Model], type[ModelService[Any]]] = {}
_SERVICE_REGISTRY = SERVICE_REGISTRY
_PURGE_HOOKS: dict[str, Callable[[Any, Model, type[Model], str], Awaitable[None]]] = {}


def register_purge_hook(
    kind: str, fn: Callable[[Any, Model, type[Model], str], Awaitable[None]]
) -> None:
    _PURGE_HOOKS[kind] = fn


class ProtectedDeleteError(DomainError, ValueError):
    def __init__(self, message: str, *, protected: Sequence[RelatedImpact] = ()) -> None:
        super().__init__(message)
        self.message = message
        self.protected = list(protected)


@dataclass(frozen=True)
class RelatedImpact:
    model: type[Model]
    label: str
    count: int
    action: str
    field: str
    samples: list[str] = dc_field(default_factory=list[str])


@dataclass(frozen=True)
class DeletePolicy:
    soft: bool | None = None
    attachments: str = "purge"
    comments: str = "keep"
    history: str = "keep"


@dataclass
class Changeset:
    values: Mapping[str, Any]
    apply_inlines: Callable[[Model], Awaitable[None]] | None = None
    clean: Callable[[Model], Awaitable[None]] | None = None
    store_files: Callable[[Model], Awaitable[None]] | None = None


type Changes = Mapping[str, Any] | Changeset


async def collect_related(
    db: AsyncSession, obj: Model, models: Iterable[type[Model]], *, sample_limit: int = 5
) -> tuple[list[RelatedImpact], list[RelatedImpact]]:
    target_table, pk = obj.__tablename__, getattr(obj, "id", None)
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
                pair = (other.__tablename__, column.name)
                if fk_obj.column.table.name != target_table or pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                cond = getattr(other, column.name) == pk
                if issubclass(other, SoftDeleteMixin):
                    cond = cond & other.deleted_at.is_(None)
                count = int(
                    await db.scalar(select(func.count()).select_from(other).where(cond)) or 0
                )
                if count <= 0:
                    continue
                rows = list(await db.scalars(select(other).where(cond).limit(sample_limit)))
                action = {"CASCADE": "cascade", "SET NULL": "set_null"}.get(
                    (fk_obj.ondelete or "RESTRICT").upper(), "protected"
                )
                impact = RelatedImpact(
                    model=other,
                    label=other.__label__ or other.__name__,
                    count=count,
                    action=action,
                    field=column.name,
                    samples=[str(r) for r in rows],
                )
                (protected if action == "protected" else affected).append(impact)
    return protected, affected


def snapshot_model(obj: Model) -> dict[str, Any]:
    excluded = set(type(obj).__history_exclude__) | {"password_hash"}
    return {
        col.key: obj.__dict__.get(col.key)
        for col in sa_inspect(type(obj)).columns
        if col.key not in excluded and not col.info.get("hidden")
    }


async def _call_hook(fn: Any, *args: Any, **kwargs: Any) -> Any:
    if fn is None:
        return None
    result = fn(*args, **kwargs)
    return await result if inspect.isawaitable(result) else result


def _as_changeset(changes: Changes) -> Changeset:
    return changes if isinstance(changes, Changeset) else Changeset(values=changes)


class ModelService[M: Model]:
    model: ClassVar[type[Model]]

    def __init_subclass__(cls, model: type[Model] | None = None, **kw: Any) -> None:
        super().__init_subclass__(**kw)
        if model is not None:
            cls.model = model
        target = getattr(cls, "model", None)
        if target is not None and not vars(cls).get("__abstract__"):
            _SERVICE_REGISTRY[target] = cls

    def __init__(self, ctx: Any = None) -> None:
        self._ctx = ctx

    @property
    def ctx(self) -> Any:
        if self._ctx is not None:
            return self._ctx
        if (active := current.get(None)) is None:
            raise RuntimeError("ModelService requires an active Obox Context")
        return active

    def _get_ctx(self, ctx: Any = None) -> Any:
        return ctx if ctx is not None else self.ctx

    def scope(self, user: Any) -> Any:
        return None

    def query(self, *, deleted: bool = False) -> Any:
        return self.get_queryset(include_deleted=deleted)

    def get_queryset(self, ctx: Any = None, *, include_deleted: bool = False) -> Any:
        active, model = self._get_ctx(ctx), self.model
        if not active.elevated:
            scoped = self.scope(active.user)
            if scoped is None:
                stmt: Any = active.q(model, include_deleted=include_deleted)
            elif isinstance(scoped, Mapping):
                stmt = select(model).where(where(model, scoped, active))
            else:
                stmt = scoped
        else:
            stmt = select(model)
        if issubclass(model, SoftDeleteMixin) and not include_deleted:
            stmt = stmt.where(model.deleted_at.is_(None))
        return stmt

    async def get(self, pk: Any, *, ctx: Any = None, include_deleted: bool = False) -> M | None:
        active = self._get_ctx(ctx)
        try:
            cond = pk_condition(self.model, pk)
        except (ValueError, TypeError):
            return None
        return cast(
            "M | None",
            await active.db.scalar(
                self.get_queryset(active, include_deleted=include_deleted).where(cond)
            ),
        )

    async def get_or_404(self, pk: Any, *, ctx: Any = None, include_deleted: bool = False) -> M:
        obj = await self.get(pk, ctx=ctx, include_deleted=include_deleted)
        if obj is None:
            raise HTTPException(404)
        return obj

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

    async def _verify_scope(self, active: Any, obj: Model) -> None:
        if active.elevated or self.scope(active.user) is None:
            return
        cond = pk_condition(type(obj), encode_pk(obj))
        if await active.db.scalar(active.q(type(obj)).where(cond)) is None:
            raise HTTPException(403)

    async def _finish_write(
        self,
        active: Any,
        obj: M,
        cs: Changeset,
        action: str,
        old_snap: dict[str, Any],
        *,
        then: Callable[[M], Awaitable[Any]] | None,
        check_scope: bool,
    ) -> M:
        await active.db.flush()
        if cs.store_files is not None:
            await cs.store_files(obj)
        if then is not None:
            await then(obj)
        if type(obj).__history__:
            new_snap = snapshot_model(obj)
            if action == "create" or new_snap != old_snap:
                await record_history(active, obj, action, old_values=old_snap, new_values=new_snap)
        await _call_hook(self.after_create if action == "create" else self.after_update, obj)
        await active.db.flush()
        if check_scope:
            await self._verify_scope(active, obj)
        return obj

    async def create(
        self,
        changes: Changes,
        *,
        ctx: Any = None,
        obj: M | None = None,
        then: Callable[[M], Awaitable[Any]] | None = None,
        check_scope: bool = True,
    ) -> M:
        active, cs = self._get_ctx(ctx), _as_changeset(changes)
        valid_cols = set(sa_inspect(self.model).columns.keys())
        with active.db.no_autoflush:
            instance: M = obj if obj is not None else cast("M", self.model())
            active.obj = instance
            for key, value in cs.values.items():
                if key in valid_cols and key != "id":
                    setattr(instance, key, value)
            if cs.apply_inlines is not None:
                await cs.apply_inlines(instance)
            await _call_hook(self.before_create, instance, cs.values)
            if cs.clean is not None:
                await cs.clean(instance)
            if isinstance(instance, Stamped) and getattr(instance, "created_by_id", None) is None:
                if (uid := getattr(active.user, "id", None)) is not None:
                    instance.created_by_id = uid
                elif active.has_request and not active.elevated:
                    raise HTTPException(403)
            active.db.add(instance)
        return await self._finish_write(
            active, instance, cs, "create", {}, then=then, check_scope=check_scope
        )

    async def update(
        self,
        obj: M,
        changes: Changes,
        *,
        ctx: Any = None,
        expected_version: int | None = None,
        then: Callable[[M], Awaitable[Any]] | None = None,
        check_scope: bool = True,
    ) -> M:
        active, cs, model = self._get_ctx(ctx), _as_changeset(changes), type(obj)
        valid_cols = set(sa_inspect(model).columns.keys())
        with active.db.no_autoflush:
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
            active.obj = obj
            for key, value in cs.values.items():
                if key in valid_cols and key not in ("id", "version"):
                    setattr(obj, key, value)
            if cs.apply_inlines is not None:
                await cs.apply_inlines(obj)
            await _call_hook(self.before_update, obj, cs.values)
            if cs.clean is not None:
                await cs.clean(obj)
        return await self._finish_write(
            active, obj, cs, "update", old_snap, then=then, check_scope=check_scope
        )

    async def delete(
        self,
        obj: M,
        *,
        ctx: Any = None,
        policy: DeletePolicy | None = None,
        soft: bool | None = None,
        attachment_policy: str = "purge",
        comment_policy: str = "keep",
        history_policy: str = "keep",
    ) -> None:
        active = self._get_ctx(ctx)
        pol = policy or DeletePolicy(
            soft=soft,
            attachments=attachment_policy,
            comments=comment_policy,
            history=history_policy,
        )
        model = type(obj)
        use_soft = (
            isinstance(obj, SoftDeleteMixin)
            if pol.soft is None
            else (pol.soft and isinstance(obj, SoftDeleteMixin))
        )
        old_snap = snapshot_model(obj) if model.__history__ else {}
        pk_str = encode_pk(obj)
        await _call_hook(self.before_delete, obj)
        if use_soft and isinstance(obj, SoftDeleteMixin):
            obj.soft_delete()
            await active.db.flush()
            action = "soft_delete"
        else:
            await self._purge_dependents(active, obj, model, pk_str, pol)
            try:
                await active.db.delete(obj)
                await active.db.flush()
            except IntegrityError as exc:
                raise ProtectedDeleteError(
                    "Cannot delete record because protected related records exist."
                ) from exc
            action = "delete"
        if model.__history__ and (action != "delete" or pol.history != "purge"):
            await record_history(
                active,
                obj,
                action,
                old_values=old_snap,
                new_values={} if action == "delete" else snapshot_model(obj),
            )
        await _call_hook(self.after_delete, obj)

    async def _purge_dependents(
        self, active: Any, obj: Model, model: type[Model], pk_str: str, pol: DeletePolicy
    ) -> None:
        if pol.attachments == "purge" and (hook := _PURGE_HOOKS.get("attachments")):
            await hook(active, obj, model, pk_str)
        if pol.comments == "purge" and (hook := _PURGE_HOOKS.get("comments")):
            await hook(active, obj, model, pk_str)
        if pol.history == "purge":
            await active.db.execute(
                delete(HistoryEntry).where(
                    HistoryEntry.table_name == model.__tablename__,
                    HistoryEntry.record_id == pk_str,
                )
            )

    async def restore(self, obj: M, *, ctx: Any = None) -> M:
        active = self._get_ctx(ctx)
        if not isinstance(obj, SoftDeleteMixin):
            raise TypeError(f"{type(obj).__name__} does not support soft delete / restore")
        old_snap = snapshot_model(obj) if type(obj).__history__ else {}
        obj.restore()
        await active.db.flush()
        if type(obj).__history__:
            await record_history(
                active, obj, "restore", old_values=old_snap, new_values=snapshot_model(obj)
            )
        return obj

    async def bulk_update(
        self, objs: Sequence[M], data: Mapping[str, Any], *, ctx: Any = None
    ) -> int:
        active = self._get_ctx(ctx)
        for obj in objs:
            await self.update(obj, data, ctx=active)
        return len(objs)

    async def bulk_delete(
        self, objs: Sequence[M], *, ctx: Any = None, soft: bool | None = None
    ) -> int:
        active = self._get_ctx(ctx)
        for obj in objs:
            await self.delete(obj, ctx=active, soft=soft)
        return len(objs)


def get_service[M: Model](model: type[M], ctx: Any = None) -> ModelService[M]:
    service_cls = _SERVICE_REGISTRY.get(model)
    if service_cls is not None:
        return cast("ModelService[M]", service_cls(ctx))
    svc: Any = ModelService[Any](ctx)
    svc.model = model
    return cast("ModelService[M]", svc)


def scoped_models() -> set[type[Model]]:
    base_scope: Any = ModelService[Any].scope
    return {model for model, cls in SERVICE_REGISTRY.items() if cls.scope is not base_scope}
