"""Unified Column, DataSource, Selection, and ListPlan query engine (§3.6)."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Self, cast

from sqlalchemy import false, func, or_, select
from sqlalchemy import inspect as sa_inspect
from starlette.exceptions import HTTPException

from obox.infra.i18n import gettext_noop
from obox.infra.runtime import FilterError, call

from .codecs import encode_pk, pk_columns, pk_condition
from .filters import (
    Aggregate,
    Count,
    Predicate,
    Query,
    Search,
    coerce,
    decode_cursor,
    encode_cursor,
    field_label,
    keyset_condition,
    loaders,
    order_clause,
    path,
    row_value,
    where,
)
from .model import is_attachment

if TYPE_CHECKING:
    from .model import Model


class Selection:
    """Selected rows (or 'select all matching' queryset) passed to bulk actions (§17.16)."""

    def __init__(self, ctx: Any, model: type[Model], queryset: Any) -> None:
        self.ctx, self.model, self.queryset = ctx, model, queryset

    async def ids(self) -> list[Any]:
        return list(
            await self.ctx.db.scalars(
                self.queryset.with_only_columns(self.model.id).order_by(self.model.id)
            )
        )

    async def records(self) -> list[Any]:
        return list(await self.ctx.db.scalars(self.queryset.order_by(self.model.id)))

    async def count(self) -> int:
        sub = self.queryset.with_only_columns(self.model.id).subquery()
        return int(await self.ctx.db.scalar(select(func.count()).select_from(sub)) or 0)


@dataclass(frozen=True)
class DataSource:
    """Scoped read gateway for views, components, actions, and tasks."""

    ctx: Any
    model: type[Model]
    stmt: Any
    allowed: frozenset[str] = frozenset()

    def filter(
        self, clause: Mapping[str, Any] | Predicate | None, *, trusted: bool = False
    ) -> Self:
        if not clause:
            return self
        cond = where(self.model, clause, self.ctx, None if trusted else set(self.allowed))
        return type(self)(self.ctx, self.model, self.stmt.where(cond), self.allowed)

    def search(self, term: str, fields: Sequence[str], *, accent_insensitive: bool = False) -> Self:
        if not term or not fields:
            return self
        compiled = Query(
            self.model, search=Search(fields, term, accent_insensitive=accent_insensitive)
        ).compile(self.ctx, base=self.stmt)
        return type(self)(self.ctx, self.model, compiled, self.allowed)

    def order(self, *keys: str) -> Self:
        tie = [c.key for c in pk_columns(self.model)]
        order_keys = [*keys, *(k for k in tie if k not in keys and f"-{k}" not in keys)]
        compiled = Query(self.model, order_by=order_keys).compile(self.ctx, base=self.stmt)
        return type(self)(self.ctx, self.model, compiled, self.allowed)

    async def get_or_404(self, pk: Any) -> Any:
        try:
            cond = pk_condition(self.model, pk)
        except (ValueError, TypeError) as exc:
            raise HTTPException(404) from exc
        obj = await self.ctx.db.scalar(self.stmt.where(cond))
        if obj is None:
            raise HTTPException(404)
        return obj

    async def aggregate(self, *, by: Sequence[str] = (), **measures: Aggregate) -> list[Any]:
        stmt = Query(self.model, group_by=list(by), aggregates=measures).compile(
            self.ctx, base=self.stmt
        )
        return list(await self.ctx.db.execute(stmt))

    def selection(self, ids: Sequence[Any] = (), *, all_matching: bool = False) -> Selection:
        if all_matching:
            stmt = self.stmt
        else:
            conds = [pk_condition(self.model, pk) for pk in ids]
            stmt = self.stmt.where(or_(*conds) if conds else false())
        return Selection(self.ctx, self.model, stmt)


@dataclass(frozen=True)
class Column:
    name: str
    label: str
    expr: Any = None
    render: Callable[[Any], Any] | None = None
    kind: str = "str"
    column: Any = None
    is_annotation: bool = False

    def cell(self, obj: Any, ann_vals: Mapping[str, Any], *, plain: bool = False) -> Any:
        if self.is_annotation:
            return ann_vals[self.name]
        if self.render is not None:
            disp = self.render(obj)
            return disp.label if (plain and getattr(disp, "is_component", False)) else disp
        return row_value(obj, self.name)


@dataclass(frozen=True)
class ListState:
    conditions: list[Any]
    filters: Any
    grouping: list[str]
    sorts: list[str]
    order: list[str]
    search: Search | None
    page: int
    cursor: str
    last_group: list[Any]


def _ordering_param(params: Mapping[str, str], key: str, choices: Sequence[str]) -> list[str]:
    parts = params[key].split(",") if params.get(key) else []
    seen: set[str] = set()
    for part_item in parts:
        name = part_item.removeprefix("-")
        if name in seen or name not in choices:
            raise FilterError(
                gettext_noop("Invalid or duplicate field '{field}' in '{param}'."),
                field=name,
                param=key,
            )
        seen.add(name)
    return parts


def parse_where_params(params: Mapping[str, str]) -> list[Any]:
    try:
        conditions: list[Any] = [json.loads(params.get("where", "{}"))]
    except (ValueError, RecursionError) as exc:
        raise FilterError(gettext_noop("Invalid JSON in 'where'.")) from exc
    for k, x in params.items():
        if k.startswith("f.") and x:
            criterion: Any = x
            if ".." in x:
                lo, hi = x.split("..", 1)
                criterion = {"gte": lo, "lte": hi}
            conditions.append({k[2:]: criterion})
    return conditions


class ListPlan:
    def __init__(
        self,
        ctx: Any,
        model: type[Model],
        base: Any,
        *,
        columns: Sequence[Column] = (),
        filterable: Sequence[str] = (),
        search_fields: Sequence[str] = (),
        default_grouping: Sequence[str] = (),
        default_ordering: Sequence[str] = (),
        load: Sequence[str] = (),
        accent_insensitive: bool = False,
    ) -> None:
        self.ctx, self.model, self.base = ctx, model, base
        self.columns = list(columns)
        self.col_map = {c.name: c for c in self.columns}
        self.annotations = {c.name: c.expr for c in self.columns if c.is_annotation}
        self.sql_names = [c.name for c in self.columns if c.render is None]
        self.db_paths = [c.name for c in self.columns if c.render is None and not c.is_annotation]
        self.allowed = set(filterable)
        self.search_fields = list(search_fields)
        self.default_grouping = list(default_grouping)
        self.default_ordering = list(default_ordering)
        self.load = list(load)
        self.accent_insensitive = accent_insensitive
        self.group_fields = list(
            dict.fromkeys(
                [*self.sql_names, *self.allowed, *(k.removeprefix("-") for k in default_grouping)]
            )
        )
        self.sortable_fields = list(dict.fromkeys([*self.sql_names, *self.allowed]))

    @classmethod
    def for_grid(
        cls,
        ctx: Any,
        view_cls: type[Any],
        default_ordering: Sequence[str],
        explicit: Sequence[str] | None = None,
    ) -> ListPlan:
        view_inst = ctx.view_instance(view_cls)
        m = view_cls.model
        anns = ctx.reg.annotations_map.get(view_cls, {})
        disps = ctx.reg.displays_map.get(view_cls, {})
        raw_names = (
            list(explicit)
            if explicit is not None
            else [c.key for c in sa_inspect(m).columns if not c.info.get("hidden")]
        )
        names = [
            k for k in raw_names if not is_attachment(m, k) and (k != "id" or explicit is not None)
        ]
        cols: list[Column] = []
        for k in names:
            if k in anns:
                cols.append(
                    Column(
                        k,
                        ctx.locale.gettext(anns[k].label),
                        expr=anns[k].fn(view_inst),
                        kind="Decimal",
                        is_annotation=True,
                    )
                )
            elif k in disps:
                fn = disps[k].fn
                cols.append(
                    Column(
                        k,
                        ctx.locale.gettext(disps[k].label),
                        render=lambda obj, _fn=fn: _fn(view_inst, obj),
                        kind="display",
                    )
                )
            else:
                col_obj = path(m, k)[1]
                cols.append(
                    Column(
                        k,
                        ctx.locale.gettext(field_label(m, k, view_cls.labels)),
                        expr=col_obj,
                        kind=col_obj.type.python_type.__name__,
                        column=col_obj,
                    )
                )
        return cls(
            ctx,
            m,
            ctx.base_queryset,
            columns=cols,
            filterable=view_cls.filterable,
            search_fields=view_cls.search,
            default_grouping=view_cls.grouping,
            default_ordering=default_ordering,
            load=view_cls.load,
            accent_insensitive=bool(getattr(view_cls, "accent_insensitive", False)),
        )

    def expr_for(self, key: str) -> Any:
        bare = key.removeprefix("-")
        return self.annotations[bare] if bare in self.annotations else path(self.model, bare)[1]

    def parse(self, params: Mapping[str, str]) -> ListState:
        conditions = parse_where_params(params)
        filters = where(
            self.model, {"AND": conditions}, self.ctx, self.allowed, extra_columns=self.annotations
        )
        grouping = (
            _ordering_param(params, "group", self.group_fields)
            if "group" in params
            else list(self.default_grouping)
        )
        sorts = (
            _ordering_param(params, "sort", self.sortable_fields)
            if "sort" in params
            else list(self.default_ordering)
        )
        pk_keys = [c.key for c in pk_columns(self.model)]
        order = [*grouping, *sorts, *(k for k in pk_keys if k not in grouping and k not in sorts)]
        accent_ins = self.accent_insensitive or params.get("accent_insensitive") == "1"
        search = (
            Search(self.search_fields, params["q"], accent_insensitive=accent_ins)
            if self.search_fields and params.get("q")
            else None
        )
        cursor, page_num = params.get("cursor", ""), 1
        if not cursor:
            try:
                page_num = max(1, int(params.get("page", 1)))
            except ValueError as exc:
                raise FilterError(gettext_noop("'page' must be an integer.")) from exc
        last_group: list[Any] = []
        if raw_lg := params.get("last_group"):
            try:
                parsed = json.loads(raw_lg)
                if isinstance(parsed, list):
                    last_group = list(cast("list[Any]", parsed))
            except ValueError:
                pass
        return ListState(
            conditions, filters, grouping, sorts, order, search, page_num, cursor, last_group
        )

    def statement(self, state: ListState, **kw: Any) -> Any:
        return (
            Query(self.model, search=state.search, annotations=self.annotations, **kw)
            .compile(self.ctx, base=self.base)
            .where(state.filters)
        )

    def eager_loaders(self) -> list[Any]:
        return list(loaders(self.model, [*self.db_paths, *self.load]))

    async def totals(
        self, state: ListState, aggregates: Mapping[str, Aggregate]
    ) -> Mapping[str, Any]:
        stmt = self.statement(state, aggregates={"total_rows": Count(), **aggregates})
        return cast("Mapping[str, Any]", (await self.ctx.db.execute(stmt)).mappings().one())

    async def group_totals(
        self, state: ListState, specs: Sequence[tuple[str, str, Aggregate]]
    ) -> dict[tuple[Any, ...], dict[str, Any]]:
        if not state.grouping:
            return {}
        agg_dict: dict[str, Aggregate] = {"_count": Count(), **{k: agg for k, _, agg in specs}}
        stmt = self.statement(
            state, group_by=[k.removeprefix("-") for k in state.grouping], aggregates=agg_dict
        )
        return {
            tuple(row[: len(state.grouping)]): {
                k: row[len(state.grouping) + i] for i, k in enumerate(agg_dict)
            }
            for row in await self.ctx.db.execute(stmt)
        }

    async def neighbors(self, state: ListState, raw_pk: str) -> tuple[Any, Any]:
        try:
            current_pk = int(raw_pk)
        except ValueError as exc:
            raise HTTPException(422, gettext_noop("Invalid item")) from exc
        order_cols = [order_clause(self.expr_for(k), desc=k.startswith("-")) for k in state.order]
        m = self.model
        sub = (
            self.statement(state, order_by=state.order)
            .order_by(None)
            .with_only_columns(
                m.id,
                func.lag(m.id).over(order_by=order_cols),
                func.lead(m.id).over(order_by=order_cols),
            )
            .subquery()
        )
        row = (await self.ctx.db.execute(select(sub).where(sub.c.id == current_pk))).first()
        return (row[1], row[2]) if row else (None, None)

    async def expand_group(self, state: ListState, raw_target_json: str) -> list[Any]:
        try:
            raw_target: Any = json.loads(raw_target_json)
        except ValueError as exc:
            raise FilterError(gettext_noop("Invalid group key.")) from exc
        if not isinstance(raw_target, list) or len(cast("list[Any]", raw_target)) > len(
            state.grouping
        ):
            raise FilterError(gettext_noop("Invalid group key."))
        stmt = self.statement(state, order_by=state.order)
        for gkey, gval in zip(state.grouping, cast("list[Any]", raw_target), strict=False):
            col_expr = self.expr_for(gkey)
            stmt = stmt.where(
                col_expr.is_(None) if gval is None else col_expr == coerce(col_expr, gval, self.ctx)
            )
        return list(await self.ctx.db.scalars(stmt.options(*self.eager_loaders())))

    async def page(
        self,
        state: ListState,
        *,
        size: int = 50,
        paginator_class: Any = None,
        extra_cols: Sequence[Any] = (),
    ) -> tuple[list[Any], bool, int]:
        stmt = self.statement(state, order_by=state.order)
        partitions: list[Any] = []
        for key in state.grouping:
            col_expr = self.expr_for(key)
            partitions.append(col_expr)
            stmt = stmt.add_columns(col_expr, func.count().over(partition_by=partitions))
        for ann_expr in self.annotations.values():
            stmt = stmt.add_columns(ann_expr)
        for extra in extra_cols:
            stmt = stmt.add_columns(extra)
        order_exprs = [self.expr_for(k) for k in state.order]
        order_dirs = [k.startswith("-") for k in state.order]
        if state.cursor:
            raw_c = decode_cursor(state.cursor, len(state.order))
            typed = [
                coerce(ce, v, self.ctx) if v is not None and hasattr(ce, "type") else v
                for ce, v in zip(order_exprs, raw_c, strict=True)
            ]
            page_stmt, offset_base = stmt.where(keyset_condition(order_exprs, order_dirs, typed)), 0
        else:
            offset_base = (state.page - 1) * size
            page_stmt = stmt.offset(offset_base)
        for ce in order_exprs:
            page_stmt = page_stmt.add_columns(ce)
        opts = self.eager_loaders()
        if paginator_class is not None:
            executed, has_more = await call(
                paginator_class(size).paginate,
                self.ctx,
                page_stmt.options(*opts),
                page=state.page,
                cursor=state.cursor or None,
            )
            return list(executed), bool(has_more), offset_base
        executed = list(await self.ctx.db.execute(page_stmt.options(*opts).limit(size + 1)))
        return executed[:size], len(executed) > size, offset_base

    def export_statement(self, state: ListState) -> Any:
        stmt = self.statement(state, order_by=state.order).options(*self.eager_loaders())
        for k, expr in self.annotations.items():
            stmt = stmt.add_columns(expr.label(k))
        return stmt


def decode_page_rows(
    plan: ListPlan,
    state: ListState,
    executed: Sequence[Any],
    *,
    has_more: bool,
    n_flags: int,
) -> tuple[
    list[tuple[Any, str, list[Any], list[Any], dict[str, Any], Sequence[Any]]],
    str | None,
    list[Any],
]:
    ann_keys = list(plan.annotations)
    n_g, n_a = len(state.grouping) * 2, len(ann_keys)
    parsed: list[tuple[Any, str, list[Any], list[Any], dict[str, Any], Sequence[Any]]] = []
    next_cursor: str | None = None
    last_group: list[Any] = []
    for row_tuple in executed:
        obj = row_tuple[0]
        g_slice = row_tuple[1 : 1 + n_g]
        keys, counts = list(g_slice[0::2]), list(g_slice[1::2])
        ann_vals = dict(zip(ann_keys, row_tuple[1 + n_g : 1 + n_g + n_a], strict=True))
        flags = row_tuple[1 + n_g + n_a : 1 + n_g + n_a + n_flags]
        cursor_vals = row_tuple[
            1 + n_g + n_a + n_flags : 1 + n_g + n_a + n_flags + len(state.order)
        ]
        parsed.append((obj, encode_pk(obj), keys, counts, ann_vals, flags))
        last_group = keys
        if has_more:
            next_cursor = encode_cursor(cursor_vals)
    return parsed, next_cursor, last_group
