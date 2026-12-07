from datetime import UTC, date, datetime
from decimal import Decimal
from operator import eq, ge, gt, le, lt, ne
from typing import Any, cast

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import and_, case, exists, false, func, literal, not_, or_, select, true
from sqlalchemy import cast as sql_cast
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.sql.sqltypes import JSON, DateTime

from obox.schema.registry import field_type_for

from .state import invalid, is_array, is_object

BASE_OPERATORS = {"equals", "not", "in", "notIn"}
ORDERED_OPERATORS = {"lt", "lte", "gt", "gte"}
TEXT_OPERATORS = {"contains", "startsWith", "endsWith"}
ARRAY_OPERATORS = {"has", "hasSome", "hasEvery", "isEmpty"}
ORDERED_TYPES = {int, float, Decimal, date, datetime}
COMPARISONS = {"equals": eq, "not": ne, "lt": lt, "lte": le, "gt": gt, "gte": ge}


def database_value(value: Any, sql_type: Any) -> Any:
    if not isinstance(value, datetime) or not isinstance(sql_type, DateTime):
        return value
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC) if sql_type.timezone else value
    utc_value = value.astimezone(UTC)
    return utc_value if sql_type.timezone else utc_value.replace(tzinfo=None)


def value_as(value: object, kind: Any, path: str, *, strict: bool = False) -> Any:
    if value is None or kind is Any:
        return value
    if kind in ORDERED_TYPES and isinstance(value, bool):
        raise invalid("Incorrect value type", path)
    try:
        return TypeAdapter(kind).validate_python(
            value,
            strict=strict and kind not in {date, datetime, Decimal},
        )
    except ValidationError as error:
        raise invalid("Incorrect value type", path) from error


def array_operator(dialect: str, expr: Any, op: str, value: Any, path: str) -> Any:
    sql_type: Any = expr.type
    if not isinstance(sql_type, (ARRAY, JSON)):
        raise invalid(f"{op} requires an array field", path)
    if op == "isEmpty":
        if type(value) is not bool:
            raise invalid("Expected a boolean", path)
        size = (
            func.cardinality(expr)
            if isinstance(sql_type, ARRAY)
            else (
                case(
                    (
                        func.jsonb_typeof(sql_cast(expr, JSONB)) == "array",
                        func.jsonb_array_length(sql_cast(expr, JSONB)),
                    )
                )
                if dialect == "postgresql"
                else func.json_array_length(expr)
            )
        )
        condition = size == 0 if value else size > 0
        return (
            and_(func.json_type(expr) == "array", condition) if dialect == "sqlite" else condition
        )

    values = [value] if op == "has" else value
    if not is_array(values):
        raise invalid("Expected an array", path)
    if any(is_array(item) or is_object(item) for item in values):
        raise invalid("Expected scalar array elements", path)
    if isinstance(sql_type, ARRAY):
        item_type: Any = cast(Any, sql_type).item_type
        values = [value_as(item, item_type.python_type, path) for item in values]
        return expr.overlap(values) if op == "hasSome" else expr.contains(values)
    if dialect == "postgresql":
        column = sql_cast(expr, JSONB)
        return (
            or_(false(), *(column.contains([item]) for item in values))
            if op == "hasSome"
            else column.contains(values)
        )
    items = func.json_each(expr).table_valued("value")
    clauses = [
        exists(
            select(1)
            .select_from(items)
            .where(
                items.c.value.is_(None) if item is None else items.c.value == literal(item),
            )
        )
        for item in values
    ]
    combined = or_(false(), *clauses) if op == "hasSome" else and_(true(), *clauses)
    return and_(func.json_type(expr) == "array", combined)


def predicate(expr: Any, kind: Any, raw: Any, path: str, dialect: str) -> Any:
    ops = raw if is_object(raw) else {"equals": raw}
    mode = ops.get("mode", "default")
    if not ops or mode not in ("default", "insensitive"):
        raise invalid("Invalid filter or text mode", path)
    if "mode" in ops and (
        kind is not str or not (ops.keys() & (TEXT_OPERATORS | {"equals", "not"}))
    ):
        raise invalid("mode requires a text comparison", f"{path}.mode")
    expressions: list[Any] = []
    field_type = field_type_for(expr.type)
    for op, value in ops.items():
        where = f"{path}.{op}"
        if op == "mode":
            continue
        if field_type is not None and op in field_type.operators:
            try:
                expressions.append(field_type.operators[op](expr, value, dialect))
            except ValueError as error:
                raise invalid(str(error), where) from error
            continue
        if field_type is not None and field_type.filter_only:
            raise invalid(f"Unsupported operator {op!r}", where)
        if op in ARRAY_OPERATORS:
            expressions.append(array_operator(dialect, expr, op, value, where))
            continue
        if op not in BASE_OPERATORS and not (
            (op in ORDERED_OPERATORS and kind in ORDERED_TYPES | {str})
            or (op in TEXT_OPERATORS and kind is str)
        ):
            raise invalid(f"Unsupported operator {op!r}", where)
        column = func.lower(expr) if mode == "insensitive" else expr
        if op in {"in", "notIn"}:
            if not is_array(value) or len(value) > 1000:
                raise invalid("Expected an array with at most 1000 items", where)
            non_null = [
                database_value(value_as(item, kind, where, strict=True), expr.type)
                for item in value
                if item is not None
            ]
            test = (
                or_(column.in_(non_null), column.is_(None))
                if None in value
                else column.in_(non_null)
            )
            expressions.append(not_(test) if op == "notIn" else test)
            continue
        item = database_value(value_as(value, kind, where, strict=True), expr.type)
        if item is None:
            if op not in {"equals", "not"}:
                raise invalid("This operator does not accept null", where)
            expressions.append(column.is_(None) if op == "equals" else column.is_not(None))
            continue
        if mode == "insensitive" and isinstance(item, str):
            item = func.lower(item)
        if op in TEXT_OPERATORS:
            assert isinstance(mode, str)
            assert isinstance(value, str)
            if dialect == "sqlite" and mode == "default":
                match = func.instr(expr, value)
                matches = {
                    "contains": match > 0,
                    "startsWith": match == 1,
                    "endsWith": true() if value == "" else func.substr(expr, -len(value)) == value,
                }
                expressions.append(matches[op])
            else:
                expressions.append(text_match(expr, str(value), op, mode))
        else:
            expressions.append(COMPARISONS[op](column, item))
    return and_(true(), *expressions)


def text_match(column: Any, text: str, strategy: str, mode: str) -> Any:
    escaped = text.replace("/", "//").replace("%", "/%").replace("_", "/_")
    pattern = (
        ("%" if strategy != "startsWith" else "")
        + escaped
        + ("%" if strategy != "endsWith" else "")
    )
    return (
        func.lower(column).like(func.lower(pattern), escape="/")
        if mode == "insensitive"
        else column.like(pattern, escape="/")
    )
