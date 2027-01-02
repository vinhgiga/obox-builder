from __future__ import annotations

import base64
import enum
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from operator import attrgetter
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import String, and_, false, func, inspect, or_, select, true
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import selectinload
from sqlalchemy.sql import ColumnElement
from sqlalchemy.sql.expression import FunctionElement

from obox.infra.i18n import gettext_noop, normalize_nfc
from obox.infra.runtime import FilterError

from .codecs import field_type_for
from .model import unaccent_text

if TYPE_CHECKING:
    from .model import Model

_VI_FROM = "àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ"
_VI_TO = "aaaaaaaaaaaaaaaaaeeeeeeeeeeeiiiiiooooooooooooooooouuuuuuuuuuuyyyyyd"
_DISPLAY_COLUMNS = frozenset({"name", "display_name", "title"})
_CMP_OPS = {"equals": "eq", "lt": "lt", "gt": "gt", "lte": "le", "gte": "ge"}


def token(key: str, *args: Any) -> dict[str, Any]:
    return {"$": key, "args": list(args)}


def Today(offset_days: int = 0) -> dict[str, Any]:  # noqa: N802
    return token("today", offset_days)


def Now() -> dict[str, Any]:  # noqa: N802
    return token("now")


def Param(name: str) -> dict[str, Any]:  # noqa: N802
    return token("param", name)


@dataclass
class Ctx:
    field: str


def encode(value: Any) -> str:
    def default(obj: Any) -> Any:
        if isinstance(obj, Predicate):
            return obj.where
        if isinstance(obj, date):
            return obj.isoformat()
        raise ValueError("Non-public token")

    return json.dumps(value, default=default, separators=(",", ":"))


def _serialize_scalar(value: Any) -> Any:
    if isinstance(value, enum.Enum):
        return value.value
    return value.isoformat() if isinstance(value, (datetime, date)) else value


def encode_cursor(values: Sequence[Any]) -> str:
    raw = json.dumps([_serialize_scalar(v) for v in values], separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_cursor(cursor: str, expected_len: int) -> list[Any]:
    try:
        parsed = json.loads(base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise FilterError(gettext_noop("Invalid pagination cursor.")) from exc
    if not isinstance(parsed, list) or len(cast("list[Any]", parsed)) != expected_len:
        raise FilterError(gettext_noop("Invalid pagination cursor."))
    return list(cast("list[Any]", parsed))


def row_value(obj: Any, dotted: str) -> Any:
    for key in dotted.split("."):
        if obj is None:
            return ""
        obj = getattr(obj, key, None)
    return "" if obj is None else getattr(obj, "value", obj)


def field(m: type[Model], name: str) -> Any:
    c = inspect(m).columns.get(name)
    if c is None or c.info.get("hidden"):
        raise ValueError(f"Unknown field {m.__name__}.{name}")
    return getattr(m, name)


def check_reference(m: type[Model], key: str, prefix: str = "") -> None:
    allowed = getattr(m, "__public_fields__", None)
    if allowed is not None and key not in allowed:
        raise FilterError(gettext_noop("Invalid field reference '{field}'."), field=prefix + key)


def path(m: type[Model], name: str) -> tuple[list[Any], Any]:
    parts = name.split(".")
    rels: list[Any] = []
    for part in parts[:-1]:
        r = inspect(m).relationships.get(part)
        if r is None:
            raise ValueError(name)
        rels.append(getattr(m, part))
        m = r.mapper.class_
    if rels:
        check_reference(m, parts[-1])
    return rels, field(m, parts[-1])


def field_label(m: type[Model], key: str, overrides: Mapping[str, str] | None = None) -> str:
    if overrides and key in overrides:
        return str(overrides[key])
    rels, column = path(m, key)
    col_label = column.info.get("label")
    if rels and key.rsplit(".", 1)[-1] in _DISPLAY_COLUMNS:
        prop = rels[-1].property
        if len(prop.local_columns) == 1 and (
            fk_label := next(iter(prop.local_columns)).info.get("label")
        ):
            return str(fk_label)
        if col_label:
            return str(col_label)
        if target_label := getattr(prop.mapper.class_, "__label__", None):
            return str(target_label)
        return key
    return str(col_label) if col_label else key


def loaders(m: type[Model], fields: Sequence[str]) -> Any:
    for name in fields:
        rels, _ = path(m, name)
        loader = None
        for r in rels:
            loader = loader.selectinload(r) if loader else selectinload(r)
        if loader:
            yield loader


def _is_sqlite(ctx: Any, m: type[Model] | None = None) -> bool:
    if ctx is None:
        return True
    alias = ctx.database.aliases.get(m.__tablename__, "default") if m is not None else "default"
    engine = ctx.database.engines.get(alias) or ctx.database.engines["default"]
    return bool(engine.dialect.name == "sqlite")


class _Unaccent(FunctionElement[str]):
    type = String()
    inherit_cache = True


@compiles(_Unaccent, "sqlite")
def _compile_unaccent_sqlite(element: _Unaccent, compiler: Any, **kw: Any) -> str:
    return f"obox_unaccent({compiler.process(element.clauses, **kw)})"


@compiles(_Unaccent, "postgresql")
def _compile_unaccent_pg(element: _Unaccent, compiler: Any, **kw: Any) -> str:
    inner = compiler.process(element.clauses, **kw)
    return (
        f"translate(lower({inner}), "
        f"{compiler.render_literal_value(_VI_FROM, String())}, "
        f"{compiler.render_literal_value(_VI_TO, String())})"
    )


@compiles(_Unaccent)
def _compile_unaccent_default(element: _Unaccent, compiler: Any, **kw: Any) -> str:
    return f"lower({compiler.process(element.clauses, **kw)})"


def _unaccent_expr(col: Any, ctx: Any = None, m: type[Model] | None = None) -> Any:
    del ctx, m
    return _Unaccent(col)


def _eval_token(vd: dict[str, Any], ctx: Any) -> Any:
    key, args = vd.get("$"), vd.get("args", [])
    if key not in ("today", "now", "param"):
        raise ValueError("Invalid token")
    if ctx is None:
        return None
    if key == "now":
        return ctx.now()
    if not isinstance(args, list) or len(cast("list[Any]", args)) != 1:
        raise ValueError(key)
    arg = cast("list[Any]", args)[0]
    if key == "today":
        return ctx.today() + timedelta(days=int(arg))
    if not isinstance(arg, str):
        raise ValueError(key)
    return ctx.params.get(arg)


def coerce(c: Any, v: Any, ctx: Any = None) -> Any:
    if isinstance(v, Ctx):
        return attrgetter(v.field)(ctx) if ctx is not None else None
    if isinstance(v, dict):
        v = _eval_token(cast("dict[str, Any]", v), ctx)
    if v is None:
        return None
    if isinstance(v, list):
        raise ValueError("Expected scalar")
    if isinstance(v, str):
        v = normalize_nfc(v)
    typ = c.type.python_type
    if isinstance(v, typ) and typ is not datetime:
        return v
    return field_type_for(typ).load(v, ctx.locale if ctx is not None else None)


def _compare_scalar(
    c: Any,
    op: str,
    v: Any,
    ctx: Any,
    *,
    insensitive: bool,
    accent_insensitive: bool,
    model: type[Model] | None,
) -> list[Any]:
    is_day = (
        ctx is not None
        and c.type.python_type is datetime
        and (
            (isinstance(v, str) and len(v) == 10)
            or type(v) is date
            or (isinstance(v, dict) and cast("dict[str, Any]", v).get("$") == "today")
        )
    )
    if is_day and ctx is not None:
        day: Any = coerce(c, v, ctx)
        if isinstance(day, datetime):
            day = ctx.local(day).date()
        if op in ("eq", "le", "gt"):
            end = coerce(c, day + timedelta(days=1), ctx)
            out: list[Any] = [c >= coerce(c, day, ctx)] if op == "eq" else []
            out.append(c >= end if op == "gt" else c < end)
            return out
        val = coerce(c, day, ctx)
    else:
        val = coerce(c, v, ctx)
    if val is None and op != "eq":
        if ctx is not None:
            raise ValueError(op)
        return []
    if op == "eq" and isinstance(val, str) and accent_insensitive:
        return [_unaccent_expr(c, ctx, model) == (unaccent_text(val) or "")]
    if op == "eq" and isinstance(val, str) and insensitive:
        return [func.lower(c) == val.lower()]
    return [getattr(c, "__" + op + "__")(val)]


def _compare_string_op(
    c: Any, k: str, v: Any, ctx: Any, *, insensitive: bool, accent_insensitive: bool, model: Any
) -> Any:
    needle, method = normalize_nfc(str(v)), k.lower()
    if accent_insensitive:
        return getattr(_unaccent_expr(c, ctx, model), method)(
            unaccent_text(needle) or "", autoescape=True
        )
    if insensitive:
        return getattr(func.lower(c), method)(needle.lower(), autoescape=True)
    return getattr(c, method)(needle, autoescape=True)


def compare(
    c: Any, value: Any, ctx: Any, name: str = "", *, model: type[Model] | None = None
) -> ColumnElement[bool]:
    ops: dict[str, Any] = (
        cast("dict[str, Any]", value)
        if isinstance(value, dict) and "$" not in value
        else {"equals": value}
    )
    mode = ops.get("mode")
    accent_ins = bool(ops.get("accentInsensitive") or mode == "accent_insensitive")
    ins = mode == "insensitive" or accent_ins
    terms: list[Any] = []
    for k, v in ops.items():
        if k in ("mode", "accentInsensitive"):
            continue
        if k in ("empty", "filled"):
            if c.type.python_type is not str:
                raise ValueError(k)
            empty = or_(c.is_(None), c == "")
            terms.append(empty if k == "empty" else ~empty)
        elif k in ("in", "notIn"):
            if not isinstance(v, list):
                raise FilterError(
                    gettext_noop("'{operator}' for '{field}' requires an array."),
                    operator=k,
                    field=name,
                )
            test = c.in_([coerce(c, x, ctx) for x in cast("list[Any]", v)])
            terms.append(test if k == "in" else ~test)
        elif k == "not":
            terms.append(~compare(c, v, ctx, name, model=model))
        elif k in ("contains", "startsWith", "endsWith"):
            terms.append(
                _compare_string_op(
                    c, k, v, ctx, insensitive=ins, accent_insensitive=accent_ins, model=model
                )
            )
        elif op := _CMP_OPS.get(k):
            terms.extend(
                _compare_scalar(
                    c, op, v, ctx, insensitive=ins, accent_insensitive=accent_ins, model=model
                )
            )
        else:
            raise FilterError(
                gettext_noop("Invalid operator '{operator}' for '{field}'."),
                operator=k,
                field=name,
            )
    return and_(true(), *terms)


def _where_rel_many(
    r: Any, vd: dict[str, Any], name: str, sub: Callable[[Any], Any], scoped: Callable[[Any], Any]
) -> list[Any]:
    out: list[Any] = []
    for op, test in vd.items():
        expr = sub(test)
        if op == "some":
            out.append(r.any(scoped(expr)))
        elif op == "none":
            out.append(~r.any(scoped(expr)))
        elif op == "every":
            out.append(~r.any(scoped(expr.is_not(true()))))
        else:
            raise FilterError(
                gettext_noop("Invalid operator '{operator}' for '{field}'."),
                operator=op,
                field=name,
            )
    return out


def _where_rel_one(
    r: Any,
    vd: dict[str, Any],
    name: str,
    target_scope: Any,
    sub: Callable[[Any], Any],
    scoped: Callable[[Any], Any],
) -> list[Any]:
    if "is" not in vd and "isNot" not in vd:
        return [r.has(scoped(sub(vd)))]
    out: list[Any] = []
    for rel_op, rel_val in vd.items():
        if rel_op not in ("is", "isNot"):
            raise FilterError(
                gettext_noop("Invalid operator '{operator}' for '{field}'."),
                operator=rel_op,
                field=name,
            )
        negate = (rel_op == "is") == (rel_val is None)
        if rel_val is None:
            pred = r.has(target_scope) if target_scope is not None else r.has()
        else:
            pred = r.has(scoped(sub(rel_val)))
        out.append(~pred if negate else pred)
    return out


def _where_relation(
    m: type[Model],
    key: str,
    name: str,
    v: Any,
    ctx: Any,
    allowed: set[str] | None,
    depth: int,
) -> list[Any]:
    r = getattr(m, key)
    target, pre = r.property.mapper.class_, name + "."
    if allowed is not None and not (name in allowed or any(x.startswith(pre) for x in allowed)):
        raise FilterError(gettext_noop("Field '{field}' is not in filters."), field=name)
    if v is None:
        return [~r.has()]
    if not isinstance(v, dict):
        raise FilterError(gettext_noop("Expected an object for '{field}'."), field=name)
    vd = cast("dict[str, Any]", v)
    target_scope = ctx.scope(target) if ctx else None

    def scoped(expr: ColumnElement[bool]) -> ColumnElement[bool]:
        return and_(expr, target_scope) if target_scope is not None else expr

    def sub(obj: Any) -> ColumnElement[bool]:
        return where(target, obj, ctx, allowed, pre, depth + 1)

    if r.property.uselist:
        return _where_rel_many(r, vd, name, sub, scoped)
    return _where_rel_one(r, vd, name, target_scope, sub, scoped)


def _where_column(
    m: type[Model],
    key: str,
    name: str,
    v: Any,
    ctx: Any,
    allowed: set[str] | None,
    extra_columns: Mapping[str, Any] | None,
) -> ColumnElement[bool]:
    if allowed is not None and name not in allowed:
        raise FilterError(gettext_noop("Field '{field}' is not in filters."), field=name)
    if extra_columns and name in extra_columns:
        column = extra_columns[name]
    else:
        try:
            column = field(m, key)
        except ValueError as exc:
            raise FilterError(gettext_noop("Unknown filter field '{field}'."), field=name) from exc
    try:
        return compare(column, v, ctx, name, model=m)
    except FilterError:
        raise
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        if allowed is None:
            raise
        raise FilterError(gettext_noop("Invalid filter value for '{field}'."), field=name) from exc


def _where_logical(
    m: type[Model], key: str, v: Any, ctx: Any, allowed: set[str] | None, prefix: str, depth: int
) -> ColumnElement[bool]:
    if key == "NOT":
        if isinstance(v, list):
            return ~and_(
                true(),
                *(where(m, x, ctx, allowed, prefix, depth + 1) for x in cast("list[Any]", v)),
            )
        return ~where(m, v, ctx, allowed, prefix, depth + 1)
    if not isinstance(v, list):
        raise FilterError(gettext_noop("'{operator}' requires an array."), operator=key)
    tests = [where(m, x, ctx, allowed, prefix, depth + 1) for x in cast("list[Any]", v)]
    return and_(true(), *tests) if key == "AND" else or_(false(), *tests)


def where(
    m: type[Model],
    data: Any,
    ctx: Any = None,
    allowed: set[str] | None = None,
    prefix: str = "",
    depth: int = 0,
    extra_columns: Mapping[str, Any] | None = None,
) -> ColumnElement[bool]:
    if depth > 12:
        raise FilterError(gettext_noop("Filter nesting exceeds 12 levels."))
    if isinstance(data, Predicate):
        data = data.where
    if data is None:
        return true()
    if not isinstance(data, dict):
        raise FilterError(gettext_noop("Expected a JSON object for the filter."))
    terms: list[Any] = []
    rels = inspect(m).relationships
    for key, v in cast("dict[str, Any]", data).items():
        name = prefix + key
        if prefix and key not in ("AND", "OR", "NOT"):
            check_reference(m, key, prefix)
        if key in ("AND", "OR", "NOT"):
            terms.append(_where_logical(m, key, v, ctx, allowed, prefix, depth))
        elif "." in key:
            head, tail = key.split(".", 1)
            terms.append(where(m, {head: {tail: v}}, ctx, allowed, prefix, depth + 1))
        elif key in rels:
            terms.extend(_where_relation(m, key, name, v, ctx, allowed, depth))
        else:
            terms.append(_where_column(m, key, name, v, ctx, allowed, extra_columns))
    return and_(true(), *terms)


def order_clause(column: Any, *, desc: bool = False) -> Any:
    return column.desc().nulls_last() if desc else column.asc().nulls_last()


def keyset_condition(
    columns: Sequence[Any], directions: Sequence[bool], cursor_values: Sequence[Any]
) -> ColumnElement[bool]:
    branches: list[Any] = []
    prefix_ties: list[Any] = []
    for col, is_desc, val in zip(columns, directions, cursor_values, strict=True):
        if val is not None:
            strict = or_(col < val if is_desc else col > val, col.is_(None))
            branches.append(and_(*prefix_ties, strict) if prefix_ties else strict)
            prefix_ties.append(col == val)
        else:
            prefix_ties.append(col.is_(None))
    return or_(*branches) if branches else false()


@dataclass
class Predicate:
    where: dict[str, Any]

    def sql(self, m: type[Model], ctx: Any = None) -> ColumnElement[bool]:
        return where(m, self, ctx)

    def column(self, label: str) -> tuple[Predicate, str]:
        return (self, label)

    def guard_clause(self, m: type[Model], ctx: Any = None) -> ColumnElement[bool]:
        return self.sql(m, ctx)

    async def check(self, ctx: Any, m: type[Model], pk: int) -> bool:
        return bool(
            await ctx.db.scalar(
                ctx.q(m).where(m.id == pk, self.sql(m, ctx)).with_only_columns(m.id)
            )
        )

    def __and__(self, other: Predicate) -> Predicate:
        return Predicate({"AND": [self.where, other.where]})

    def __or__(self, other: Predicate) -> Predicate:
        return Predicate({"OR": [self.where, other.where]})

    def __invert__(self) -> Predicate:
        return Predicate({"NOT": self.where})


@dataclass
class Aggregate:
    name: str
    field: str | None
    where: object


def aggregate(name: str) -> Callable[..., Aggregate]:
    def build(field: str | None = None, where: Any = None) -> Aggregate:
        return Aggregate(name, field, where)

    return build


Count, Sum, Avg, Min, Max = map(aggregate, ["count", "sum", "avg", "min", "max"])


@dataclass
class Bucket:
    unit: str
    field: str


def Month(f: str) -> Bucket:  # noqa: N802
    return Bucket("month", f)


def Year(f: str) -> Bucket:  # noqa: N802
    return Bucket("year", f)


def Day(f: str) -> Bucket:  # noqa: N802
    return Bucket("day", f)


@dataclass
class Search:
    fields: Sequence[str]
    term: str
    accent_insensitive: bool = False


class Query:
    def __init__(
        self,
        model: type[Model],
        *,
        select: Sequence[str] = (),
        where: Any = None,
        order_by: Sequence[str] = (),
        search: Search | None = None,
        group_by: Sequence[str | Bucket] = (),
        aggregates: dict[str, Aggregate] | None = None,
        having: dict[str, Any] | None = None,
        annotations: Mapping[str, Any] | None = None,
    ) -> None:
        (
            self.model,
            self.fields,
            self.where,
            self.order,
            self.search,
            self.groups,
            self.aggs,
            self.having,
            self.annotations,
        ) = (
            model,
            select,
            where,
            order_by,
            search,
            group_by,
            aggregates or {},
            having or {},
            dict(annotations or {}),
        )

    def _bucket_expr(self, key: Bucket, c: Any, ctx: Any) -> Any:
        fmt = {"month": "YYYY-MM", "year": "YYYY", "day": "YYYY-MM-DD"}[key.unit]
        sqlite = _is_sqlite(ctx, self.model)
        if ctx and c.type.python_type is datetime:
            zone = (
                ctx.locale.timezone.key
                if hasattr(ctx.locale.timezone, "key")
                else ctx.settings.TIMEZONE
            )
            c = func.obox_local(c, zone) if sqlite else func.timezone(zone, c)
        return (
            func.strftime(fmt.replace("YYYY", "%Y").replace("MM", "%m").replace("DD", "%d"), c)
            if sqlite
            else func.to_char(c, fmt)
        )

    def compile(self, ctx: Any = None, *, base: Any = None) -> Any:
        m = self.model
        joins: dict[Any, None] = {}

        def column(key: str) -> Any:
            if key in self.annotations:
                return self.annotations[key]
            rels, c = path(m, key)
            for r in rels:
                joins[r] = None
            return c

        cols: dict[str, Any] = {}
        for key in self.groups or self.fields:
            cols[key.field if isinstance(key, Bucket) else key] = (
                self._bucket_expr(key, column(key.field), ctx)
                if isinstance(key, Bucket)
                else column(key)
            )
        for key, a in self.aggs.items():
            fn = getattr(func, a.name)
            expr = fn(column(a.field)) if a.field else fn()
            cols[key] = expr.filter(where(m, a.where, ctx)) if a.where else expr
        stmt = base if base is not None else ctx.q(m) if ctx else select(m)
        if cols:
            stmt = stmt.with_only_columns(
                *(c.label(k) for k, c in cols.items()), maintain_column_froms=True
            )
        stmt = stmt.where(where(m, self.where, ctx, extra_columns=self.annotations))
        if self.search:
            needle = normalize_nfc(self.search.term)
            target = (
                (unaccent_text(needle) or "") if self.search.accent_insensitive else needle.lower()
            )
            exprs = [
                _unaccent_expr(column(k), ctx, m)
                if self.search.accent_insensitive
                else func.lower(column(k))
                for k in self.search.fields
            ]
            stmt = stmt.where(or_(*(e.contains(target, autoescape=True) for e in exprs)))
        if self.groups:
            stmt = stmt.group_by(*list(cols.values())[: len(self.groups)])
        for k, v in self.having.items():
            stmt = stmt.having(compare(cols[k], v, ctx, k, model=m))
        for order in self.order:
            key = order.removeprefix("-")
            stmt = stmt.order_by(
                order_clause(cols[key] if key in cols else column(key), desc=order.startswith("-"))
            )
        for r in joins:
            stmt = stmt.outerjoin(r.and_(ctx.scope(r.property.mapper.class_)) if ctx else r)
        return stmt
