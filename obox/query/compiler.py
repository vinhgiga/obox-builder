from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import Integer, and_, case, false, func, not_, or_, select, true
from sqlalchemy import cast as sql_cast
from sqlalchemy.orm import undefer
from sqlalchemy.sql import Select
from sqlalchemy.sql.sqltypes import Date, DateTime

from obox.resource.meta import Resource

from .fields import Fields
from .operators import predicate, text_match, value_as
from .state import (
    METRICS,
    Json,
    QueryState,
    complex_query,
    disallowed,
    invalid,
    is_array,
    is_object,
)

LOGIC = {"AND", "OR", "NOT"}
NUMERIC = {int, float, Decimal}
DIMS = {"day", "week", "month", "quarter", "year"}


@dataclass(frozen=True, slots=True)
class Sort:
    expr: Any
    direction: str
    nulls: str = "last"

    def sql(self) -> Any:
        order = self.expr.asc() if self.direction == "asc" else self.expr.desc()
        return order.nulls_first() if self.nulls == "first" else order.nulls_last()

    def after(self, value: Any) -> Any:
        if value is None:
            return self.expr.is_not(None) if self.nulls == "first" else false()
        comparison = self.expr > value if self.direction == "asc" else self.expr < value
        return or_(self.expr.is_(None), comparison) if self.nulls == "last" else comparison


def kind_of(expression: Any) -> Any:
    try:
        return expression.type.python_type
    except NotImplementedError:
        return Any


def sort_value(expression: Any, raw: Any, path: str) -> Sort:
    direction = raw.get("sort") if is_object(raw) else raw
    nulls = raw.get("nulls", "last") if is_object(raw) else "last"
    if (
        direction not in ("asc", "desc")
        or nulls not in ("first", "last")
        or (is_object(raw) and raw.keys() - {"sort", "nulls"})
    ):
        raise invalid("Invalid sort direction or null placement", path)
    return Sort(expression, direction, nulls)


def order_terms(value: Json, path: str, prefix: str = "") -> list[tuple[str, Any, str]]:
    if not value:
        raise invalid("Expected a sort rule", path)
    if path.count(".") > 10:
        raise complex_query(path)
    result: list[tuple[str, Any, str]] = []
    for key, rule in value.items():
        name = f"{prefix}{key}"
        location = f"{path}.{key}"
        if is_object(rule) and "sort" not in rule:
            result.extend(order_terms(rule, location, f"{name}."))
        else:
            result.append((name, rule, location))
    return result


class Compiler:
    def __init__(self, fields: Fields, resource: Resource, dialect: str, *, depth: int = 5):
        self.fields = fields
        self.resource = resource
        self.dialect = dialect
        self.max_depth = depth
        self.conditions = 0

    def count(self, path: str) -> None:
        self.conditions += 1
        if self.conditions > 50:
            raise complex_query(path)

    async def where(self, resource: Resource, raw: Any, path: str = "where", depth: int = 0) -> Any:
        if depth > self.max_depth:
            raise complex_query(path)
        if not is_object(raw):
            raise invalid("Expected a filter object", path)
        clauses: list[Any] = []
        for key, value in raw.items():
            location = f"{path}.{key}"
            if key in LOGIC:
                operands = value if is_array(value) else [value]
                if not operands:
                    raise invalid("Expected at least one condition", location)
                children = [
                    await self.where(resource, operand, f"{location}.{i}", depth + 1)
                    for i, operand in enumerate(operands)
                ]
                if key == "OR":
                    clauses.append(or_(false(), *children))
                else:
                    clauses.extend(
                        [not_(child) for child in children] if key == "NOT" else children
                    )
                continue
            name = self.fields.name(resource, key)
            relation = resource.relations.get(name)
            if relation and relation.relation:
                if name not in resource.allowed["filter"] and not any(
                    field.startswith(f"{name}.") for field in resource.allowed["filter"]
                ):
                    raise disallowed(key, location)
                self.count(location)
                clauses.append(await self.relation_where(resource, name, value, location, depth))
                continue
            expr = await self.fields.expression(resource, key, "filter", location)
            for _ in range(len(value) if is_object(value) else 1):
                self.count(location)
            kind = resource.columns[name].python_type if name in resource.columns else kind_of(expr)
            clauses.append(predicate(expr, kind, value, location, self.dialect))
        return and_(true(), *clauses)

    async def relation_where(
        self, resource: Resource, name: str, raw: Any, path: str, depth: int
    ) -> Any:
        spec = resource.relations[name]
        assert spec.relation is not None
        target = self.fields.target(resource, name, path)
        operations = {"some", "every", "none"} if spec.relation.uselist else {"is", "isNot"}
        if not is_object(raw) or not raw or raw.keys() - operations:
            raise invalid(f"Expected relation operator from {sorted(operations)}", path)
        scope = await target.scope(self.fields.ctx)
        clauses: list[Any] = []
        for op, operand in raw.items():
            matcher = spec.attribute.any if spec.relation.uselist else spec.attribute.has
            if operand is None and not spec.relation.uselist:
                exists_match = matcher(and_(true(), *scope))
                clauses.append(not_(exists_match) if op == "is" else exists_match)
                continue
            location = f"{path}.{op}"
            if name in resource.allowed["filter"]:
                condition = await self.where(target, operand, location, depth + 1)
            elif is_object(operand):
                matches: list[Any] = []
                for key, value in operand.items():
                    field = self.fields.name(target, key)
                    if (
                        f"{name}.{field}" not in resource.allowed["filter"]
                        or field not in target.columns
                    ):
                        raise disallowed(key, f"{location}.{key}")
                    for _ in range(len(value) if is_object(value) else 1):
                        self.count(location)
                    spec_field = target.columns[field]
                    matches.append(
                        predicate(
                            spec_field.attribute,
                            spec_field.python_type,
                            value,
                            f"{location}.{key}",
                            self.dialect,
                        )
                    )
                condition = and_(true(), *matches)
            else:
                raise invalid("Expected a filter object", location)
            if op == "every":
                clauses.append(not_(matcher(and_(true(), *scope, not_(condition.is_(true()))))))
            else:
                found = matcher(and_(true(), *scope, condition))
                clauses.append(not_(found) if op in {"none", "isNot"} else found)
        return and_(true(), *clauses)

    async def search(self, raw: Json) -> Any:
        text = raw.get("query")
        keys = raw.get("fields")
        mode = raw.get("mode", "default")
        match = raw.get("match", "contains")
        if raw.keys() - {"query", "fields", "mode", "match"}:
            raise invalid("Unknown search option", "search")
        if not isinstance(text, str) or not text:
            raise invalid("Expected non-empty search text", "search.query")
        if (
            not is_array(keys)
            or not 1 <= len(keys) <= 10
            or not all(isinstance(key, str) for key in keys)
        ):
            raise invalid("Expected 1-10 searchable fields", "search.fields")
        if mode not in ("default", "insensitive") or match not in (
            "contains",
            "startsWith",
            "fulltext",
        ):
            raise invalid("Invalid search mode or strategy", "search")
        clauses: list[Any] = []
        for i, key in enumerate(keys):
            assert isinstance(key, str)
            path = f"search.fields.{i}"
            expr = await self.fields.expression(self.resource, key, "search", path)
            if kind_of(expr) is not str:
                raise disallowed(key, path)
            if match == "fulltext":
                configuration = self.resource.config.fulltext.get(
                    self.fields.name(self.resource, key)
                )
                if self.dialect != "postgresql" or not configuration:
                    raise invalid("Full-text search requires a configured PostgreSQL index", path)
                clauses.append(
                    func.to_tsvector(configuration, expr).op("@@")(
                        func.plainto_tsquery(configuration, text),
                    )
                )
            elif self.dialect == "sqlite" and mode == "default":
                clauses.append(
                    func.instr(expr, text) == 1
                    if match == "startsWith"
                    else func.instr(expr, text) > 0
                )
            else:
                clauses.append(text_match(expr, text, match, mode))
        return or_(false(), *clauses)

    async def conditions_for(self, query: QueryState) -> list[Any]:
        limits = list(await self.resource.scope(self.fields.ctx))
        if query.where:
            limits.append(await self.where(self.resource, query.where))
        if query.search is not None:
            limits.append(await self.search(query.search))
        return limits

    async def sorts(self, query: QueryState) -> list[Sort]:
        sorts: list[Sort] = []
        has_pk = False
        for index, rule in enumerate(query.order_by):
            for name, value, path in order_terms(rule, f"orderBy.{index}"):
                expr = await self.fields.expression(self.resource, name, "sort", path)
                has_pk |= self.fields.name(self.resource, name) == self.resource.pk.name
                sorts.append(sort_value(expr, value, path))
        if not sorts and "created_at" in self.resource.allowed["sort"]:
            sorts.append(Sort(self.resource.columns["created_at"].attribute, "desc"))
        if not has_pk:
            sorts.append(Sort(self.resource.pk.attribute, "desc"))
        return sorts

    async def cursor(self, query: QueryState, sorts: list[Sort], conditions: list[Any]) -> Any:
        if query.cursor is None:
            return true()
        key, raw = next(iter(query.cursor.items()))
        name = self.fields.name(self.resource, key)
        column = self.resource.columns.get(name)
        if (
            column is None
            or column.column is None
            or name not in self.resource.aliases
            or not (column.column.unique or column.column.primary_key)
        ):
            raise invalid("Cursor must target a unique readable field", f"cursor.{key}")
        if raw is None:
            raise invalid("Cursor cannot be null", f"cursor.{key}")
        value = value_as(raw, column.python_type, f"cursor.{key}")
        anchor = (
            await self.fields.ctx.session.execute(
                select(*(sort.expr for sort in sorts))
                .select_from(self.resource.model)
                .where(*conditions, column.attribute == value)
            )
        ).first()
        if anchor is None:
            raise invalid("Cursor record does not exist in the result", "cursor")
        prefix: list[Any] = []
        alternatives: list[Any] = []
        for sort, item in zip(sorts, anchor, strict=True):
            alternatives.append(and_(true(), *prefix, sort.after(item)))
            prefix.append(sort.expr.is_(None) if item is None else sort.expr == item)
        return or_(*alternatives, and_(true(), *prefix))

    def bucket(self, expr: Any, interval: str) -> Any:
        if self.dialect == "postgresql":
            source = (
                func.timezone("UTC", expr)
                if isinstance(expr.type, DateTime) and expr.type.timezone
                else expr
            )
            return sql_cast(func.date_trunc(interval, source), Date)
        if interval == "quarter":
            month = sql_cast(func.strftime("%m", expr), Integer)
            start = case((month <= 3, "01"), (month <= 6, "04"), (month <= 9, "07"), else_="10")
            return func.strftime("%Y-", expr).concat(start).concat("-01")
        modifiers = {
            "day": (),
            "week": ("-6 days", "weekday 1"),
            "month": ("start of month",),
            "year": ("start of year",),
        }[interval]
        return func.date(expr, *modifiers)

    async def group(
        self, query: QueryState, conditions: list[Any], *, extra_row: bool = False
    ) -> tuple[Select[Any], list[str]]:
        dimensions: dict[str, Any] = {}
        for i, field in enumerate(query.by or []):
            path = f"by.{i}"
            if is_object(field) and (
                field.keys() != {"field", "interval"}
                or field["interval"] not in tuple(DIMS)
                or not isinstance(field["field"], str)
            ):
                raise invalid("Expected a date grouping with field and interval", path)
            name = cast(str, field["field"] if is_object(field) else field)
            expr = await self.fields.expression(self.resource, name, "group", path)
            if name in dimensions:
                raise invalid("Duplicate group field", path)
            if is_object(field):
                if kind_of(expr) not in {date, datetime}:
                    raise invalid("Date bucketing requires a date field", path)
                expr = self.bucket(expr, field["interval"])
            dimensions[name] = expr

        aggregates: dict[str, Any] = {}

        async def metric(operator: str, name: str, path: str) -> Any:
            key = f"{operator}.{name}"
            if key in aggregates:
                return aggregates[key]
            if key == "_count._all":
                return func.count()
            expr = await self.fields.expression(self.resource, name, "group", path)
            kind = kind_of(expr)
            if (operator in {"_sum", "_avg"} and kind not in NUMERIC) or (
                operator in {"_min", "_max"} and kind not in NUMERIC | {str, date, datetime}
            ):
                raise invalid(f"{operator} is incompatible with this field", path)
            return getattr(func, operator[1:])(expr)

        for op, targets in query.metrics.items():
            for name, include in targets.items():
                if include:
                    aggregates[f"{op}.{name}"] = await metric(op, name, f"{op}.{name}")

        async def having(raw: Any, path: str, depth: int = 0) -> Any:
            if depth > self.max_depth:
                raise complex_query(path)
            if not is_object(raw):
                raise invalid("Expected a filter object", path)
            clauses: list[Any] = []
            for name, rule in raw.items():
                where = f"{path}.{name}"
                self.count(where)
                if name in LOGIC:
                    operands = rule if is_array(rule) else [rule]
                    children = [
                        await having(item, f"{where}.{i}", depth + 1)
                        for i, item in enumerate(operands)
                    ]
                    if name == "OR":
                        clauses.append(or_(false(), *children))
                    else:
                        clauses.extend(
                            [not_(child) for child in children] if name == "NOT" else children
                        )
                    continue
                aggregate_rules: set[str] = rule.keys() & set(METRICS) if is_object(rule) else set()
                if aggregate_rules:
                    if rule.keys() - aggregate_rules:
                        raise invalid("Cannot mix aggregates and field conditions", where)
                    for op in aggregate_rules:
                        expr = await metric(op, name, f"{where}.{op}")
                        clauses.append(
                            predicate(expr, kind_of(expr), rule[op], f"{where}.{op}", self.dialect)
                        )
                elif name in dimensions:
                    expr = dimensions[name]
                    clauses.append(predicate(expr, kind_of(expr), rule, where, self.dialect))
                else:
                    raise invalid("HAVING requires a grouped field or aggregate", where)
            return and_(true(), *clauses)

        outputs = {**dimensions, **aggregates}
        stmt = select(*outputs.values()).select_from(self.resource.model).where(*conditions)
        if dimensions:
            stmt = stmt.group_by(*dimensions.values())
        if query.having:
            stmt = stmt.having(await having(query.having, "having"))
        sorts: list[Sort] = []
        sorted_dims: set[str] = set()
        for index, rule in enumerate(query.order_by):
            for name, value, path in order_terms(rule, f"orderBy.{index}"):
                if name in dimensions:
                    expr = dimensions[name]
                    sorted_dims.add(name)
                else:
                    op, _, attr = name.partition(".")
                    if op not in METRICS or not attr:
                        raise invalid("Sort groups by dimensions or aggregates", path)
                    expr = await metric(op, attr, path)
                sorts.append(sort_value(expr, value, path))
        sorts.extend(
            Sort(expr, "asc") for name, expr in dimensions.items() if name not in sorted_dims
        )
        ordering = [rule.sql() for rule in sorts]
        if extra_row and dimensions:
            # Count records in earlier groups before applying the group page offset.
            offset = func.sum(func.count()).over(order_by=ordering, rows=(None, -1))
            stmt = stmt.add_columns(func.coalesce(offset, 0))
        stmt = stmt.order_by(*ordering).offset(query.skip).limit(query.take + int(extra_row))
        return stmt, list(outputs)

    async def listing(
        self,
        query: QueryState,
        conditions: list[Any],
        *,
        extra_row: bool = False,
    ) -> tuple[Select[Any], list[str]]:
        sorts = await self.sorts(query)
        expressions = self.resource.computed
        exprs = [expr.label(name) for name, expr in expressions.items()]
        cursor = await self.cursor(query, sorts, conditions)
        return (
            select(self.resource.model, *exprs)
            .options(undefer("*"))
            .where(*conditions, cursor)
            .order_by(*(sort.sql() for sort in sorts))
            .offset(query.skip)
            .limit(query.take + int(extra_row)),
            list(expressions),
        )
