from __future__ import annotations

import base64
import enum
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from operator import attrgetter
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import String, and_, false, func, inspect, or_, select, true
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import selectinload
from sqlalchemy.sql import ColumnElement
from sqlalchemy.sql.expression import FunctionElement

from .db import unaccent_text
from .i18n import gettext_noop, normalize_nfc

if TYPE_CHECKING:
    from .core import Context
    from .db import Model

__all__ = [
    "Aggregate",
    "Avg",
    "Bucket",
    "Count",
    "Ctx",
    "Day",
    "FilterError",
    "Max",
    "Min",
    "Month",
    "Now",
    "Param",
    "Predicate",
    "Query",
    "Search",
    "Sum",
    "Today",
    "Year",
    "coerce",
    "compare",
    "compile_guard",
    "decode_cursor",
    "encode",
    "encode_cursor",
    "field",
    "field_label",
    "keyset_condition",
    "loaders",
    "order_clause",
    "path",
    "where",
]

_VI_FROM = "àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ"
_VI_TO = "aaaaaaaaaaaaaaaaaeeeeeeeeeeeiiiiiooooooooooooooooouuuuuuuuuuuyyyyyd"


class FilterError(ValueError):
    """Invalid filter expression — maps to HTTP 400 Bad Request (§16.5)."""

    def __init__(self, message: str, **values: str) -> None:
        super().__init__(message.format(**values))
        self.message = message
        self.values = values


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


def encode_cursor(values: Sequence[Any]) -> str:
    serialized = [_serialize_scalar(v) for v in values]
    raw = json.dumps(serialized, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_cursor(cursor: str, expected_len: int) -> list[Any]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii"))
        parsed = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise FilterError(gettext_noop("Invalid pagination cursor.")) from exc
    if not isinstance(parsed, list) or len(cast("list[Any]", parsed)) != expected_len:
        raise FilterError(gettext_noop("Invalid pagination cursor."))
    return list(cast("list[Any]", parsed))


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


_DISPLAY_COLUMNS = frozenset({"name", "display_name", "title"})


def field_label(m: type[Model], key: str, overrides: Mapping[str, str] | None = None) -> str:
    if overrides and key in overrides:
        return str(overrides[key])
    rels, column = path(m, key)
    col_label = column.info.get("label")
    if rels and key.rsplit(".", 1)[-1] in _DISPLAY_COLUMNS:
        prop = rels[-1].property
        if len(prop.local_columns) == 1:
            fk_label = next(iter(prop.local_columns)).info.get("label")
            if fk_label:
                return str(fk_label)
        if col_label:
            return str(col_label)
        target_label = getattr(prop.mapper.class_, "__label__", None)
        if target_label:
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


def _is_sqlite(ctx: Context | None, m: type[Model] | None = None) -> bool:
    if ctx is None:
        return True
    alias = ctx.database.aliases.get(m.__tablename__, "default") if m is not None else "default"
    engine = ctx.database.engines.get(alias) or ctx.database.engines["default"]
    return engine.dialect.name == "sqlite"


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


def _unaccent_expr(col: Any, ctx: Context | None = None, m: type[Model] | None = None) -> Any:
    del ctx, m
    return _Unaccent(col)


def coerce(c: Any, v: Any, ctx: Context | None = None) -> Any:
    if isinstance(v, Ctx):
        return attrgetter(v.field)(ctx) if ctx is not None else None
    if isinstance(v, dict):
        v = cast("dict[str, Any]", v)
        key = v.get("$")
        args = v.get("args", [])
        if key not in ("today", "now", "param"):
            raise ValueError("Invalid token")
        if ctx is None:
            return None
        if key in ("today", "param") and (
            not isinstance(args, list) or len(cast("list[Any]", args)) != 1
        ):
            raise ValueError(key)
        args = cast("list[Any]", args)
        if key == "today":
            return ctx.today() + timedelta(days=int(args[0]))
        if key == "now":
            return ctx.now()
        if not isinstance(args[0], str):
            raise ValueError(key)
        v = ctx.params.get(args[0])
    if v is None:
        return None
    if isinstance(v, list):
        raise ValueError("Expected scalar")
    if isinstance(v, str):
        v = normalize_nfc(v)
    typ = c.type.python_type
    if typ is datetime:
        if isinstance(v, datetime):
            stamp = v
        elif ctx is not None:
            return ctx.locale.parse_datetime(str(v))
        else:
            stamp = datetime.fromisoformat(str(v))
        if stamp.tzinfo is None and ctx:
            stamp = stamp.replace(tzinfo=ctx.locale.timezone)
        return stamp.astimezone(UTC) if stamp.tzinfo else stamp
    if isinstance(v, typ):
        return v
    if typ is date:
        if ctx is not None:
            return ctx.locale.parse_date(str(v))
        return typ.fromisoformat(str(v))
    if typ is bool:
        return str(v).lower() in ("true", "on", "1", "yes")
    return typ(v)


def compare(
    c: Any,
    value: Any,
    ctx: Context | None,
    name: str = "",
    *,
    model: type[Model] | None = None,
) -> ColumnElement[bool]:
    ops: dict[str, Any] = (
        cast("dict[str, Any]", value)
        if isinstance(value, dict) and "$" not in value
        else {"equals": value}
    )
    mode = ops.get("mode")
    accent_insensitive = bool(ops.get("accentInsensitive") or mode == "accent_insensitive")
    insensitive = mode == "insensitive" or accent_insensitive
    terms: list[Any] = []
    for k, v in ops.items():
        if k in ("mode", "accentInsensitive"):
            continue
        if k in ("empty", "filled"):
            if c.type.python_type is not str:
                raise ValueError(k)
            empty = or_(c.is_(None), c == "")
            terms.append(empty if k == "empty" else ~empty)
            continue
        if k in ("in", "notIn"):
            if not isinstance(v, list):
                raise FilterError(
                    gettext_noop("'{operator}' for '{field}' requires an array."),
                    operator=k,
                    field=name,
                )
            test = c.in_([coerce(c, x, ctx) for x in cast("list[Any]", v)])
            terms.append(test if k == "in" else ~test)
            continue
        if k == "not":
            terms.append(~compare(c, v, ctx, name, model=model))
            continue
        if k in ("contains", "startsWith", "endsWith"):
            needle = normalize_nfc(str(v))
            method = k.lower()
            if accent_insensitive:
                target_col = _unaccent_expr(c, ctx, model)
                needle = unaccent_text(needle) or ""
                terms.append(getattr(target_col, method)(needle, autoescape=True))
            elif insensitive:
                terms.append(getattr(func.lower(c), method)(needle.lower(), autoescape=True))
            else:
                terms.append(getattr(c, method)(needle, autoescape=True))
            continue
        op = {"equals": "eq", "lt": "lt", "gt": "gt", "lte": "le", "gte": "ge"}.get(k)
        if not op:
            raise FilterError(
                gettext_noop("Invalid operator '{operator}' for '{field}'."),
                operator=k,
                field=name,
            )
        if (
            ctx
            and c.type.python_type is datetime
            and (
                (isinstance(v, str) and len(v) == 10)
                or type(v) is date
                or (isinstance(v, dict) and cast("dict[str,Any]", v).get("$") == "today")
            )
        ):
            day: Any = coerce(c, v, ctx)
            if isinstance(day, datetime):
                day = ctx.local(day).date()
            if op in ("eq", "le", "gt"):
                end = coerce(c, day + timedelta(days=1), ctx)
                if op == "eq":
                    terms.append(c >= coerce(c, day, ctx))
                terms.append(c >= end if op == "gt" else c < end)
                continue
            val = coerce(c, day, ctx)
        else:
            val = coerce(c, v, ctx)
        if val is None and op != "eq":
            if ctx is not None:
                raise ValueError(k)
            continue
        if op == "eq" and isinstance(val, str) and accent_insensitive:
            terms.append(_unaccent_expr(c, ctx, model) == (unaccent_text(val) or ""))
        elif op == "eq" and isinstance(val, str) and insensitive:
            terms.append(func.lower(c) == val.lower())
        else:
            terms.append(getattr(c, "__" + op + "__")(val))
    return and_(true(), *terms)


def where(
    m: type[Model],
    data: Any,
    ctx: Context | None = None,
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
    for key, v in cast("dict[str, Any]", data).items():

        def sub(obj: Any, model: type[Model] = m, pre: str = prefix) -> ColumnElement[bool]:
            return where(model, obj, ctx, allowed, pre, depth + 1)

        name = prefix + key
        if prefix and key not in ("AND", "OR", "NOT"):
            check_reference(m, key, prefix)
        if key in ("AND", "OR"):
            if not isinstance(v, list):
                raise FilterError(gettext_noop("'{operator}' requires an array."), operator=key)
            tests = [sub(x) for x in cast("list[Any]", v)]
            terms.append(and_(true(), *tests) if key == "AND" else or_(false(), *tests))
        elif key == "NOT":
            if isinstance(v, list):
                tests = [sub(x) for x in cast("list[Any]", v)]
                terms.append(~and_(true(), *tests))
            else:
                terms.append(~sub(v))
        elif "." in key:
            head, tail = key.split(".", 1)
            terms.append(sub({head: {tail: v}}))
        elif key in inspect(m).relationships:
            r = getattr(m, key)
            target = r.property.mapper.class_
            pre = name + "."
            if allowed is not None and not (
                name in allowed or any(x.startswith(pre) for x in allowed)
            ):
                raise FilterError(gettext_noop("Field '{field}' is not in filters."), field=name)
            if v is None:
                terms.append(~r.has())
                continue
            if not isinstance(v, dict):
                raise FilterError(gettext_noop("Expected an object for '{field}'."), field=name)
            v = cast("dict[str, Any]", v)
            if r.property.uselist:
                for op, test in v.items():
                    expr = sub(test, target, pre)
                    if op == "some":
                        terms.append(r.any(expr))
                    elif op == "none":
                        terms.append(~r.any(expr))
                    elif op == "every":
                        terms.append(~r.any(expr.is_not(true())))
                    else:
                        raise FilterError(
                            gettext_noop("Invalid operator '{operator}' for '{field}'."),
                            operator=op,
                            field=name,
                        )
            else:
                if "is" in v or "isNot" in v:
                    for rel_op, rel_val in v.items():
                        if rel_op == "is":
                            if rel_val is None:
                                terms.append(~r.has())
                            else:
                                test = sub(rel_val, target, pre)
                                if ctx and r.property.info.get("guarded"):
                                    test = and_(test, ctx.scope(target))
                                terms.append(r.has(test))
                        elif rel_op == "isNot":
                            if rel_val is None:
                                terms.append(r.has())
                            else:
                                test = sub(rel_val, target, pre)
                                if ctx and r.property.info.get("guarded"):
                                    test = and_(test, ctx.scope(target))
                                terms.append(~r.has(test))
                        else:
                            raise FilterError(
                                gettext_noop("Invalid operator '{operator}' for '{field}'."),
                                operator=rel_op,
                                field=name,
                            )
                else:
                    test = sub(v, target, pre)
                    if ctx and r.property.info.get("guarded"):
                        test = and_(test, ctx.scope(target))
                    terms.append(r.has(test))
        else:
            if allowed is not None and name not in allowed:
                raise FilterError(gettext_noop("Field '{field}' is not in filters."), field=name)
            if extra_columns and name in extra_columns:
                column = extra_columns[name]
            else:
                try:
                    column = field(m, key)
                except ValueError as exc:
                    raise FilterError(
                        gettext_noop("Unknown filter field '{field}'."), field=name
                    ) from exc
            try:
                terms.append(compare(column, v, ctx, name, model=m))
            except FilterError:
                raise
            except (ValueError, TypeError, OverflowError, RecursionError) as exc:
                if allowed is None:
                    raise
                raise FilterError(
                    gettext_noop("Invalid filter value for '{field}'."), field=name
                ) from exc
    return and_(true(), *terms)


def order_clause(column: Any, *, desc: bool = False) -> Any:
    """Explicit deterministic NULL ordering across PostgreSQL and SQLite (§17)."""
    return column.desc().nulls_last() if desc else column.asc().nulls_last()


def keyset_condition(
    columns: Sequence[Any],
    directions: Sequence[bool],
    cursor_values: Sequence[Any],
) -> ColumnElement[bool]:
    """Build NULL-safe multi-column keyset pagination predicate with NULLS LAST (§17).

    Each `(col, desc)` sorts non-NULLs first (in ASC or DESC order), followed by NULLs last.
    Therefore a row strictly follows cursor value `v` on column `c` when:
      - `v is not None` and `(c > v if asc else c < v)` OR `c IS NULL`
      - `v is None` -> never strictly after (only ties via `c IS NULL` into subsequent columns)
    And ties on column `c` when:
      - `v is not None` and `c == v`
      - `v is None` and `c IS NULL`
    """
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

    def sql(self, m: type[Model], ctx: Context | None = None) -> ColumnElement[bool]:
        return where(m, self, ctx)

    def column(self, label: str) -> tuple[Predicate, str]:
        return (self, label)

    def guard_clause(self, m: type[Model], ctx: Context | None = None) -> ColumnElement[bool]:
        return self.sql(m, ctx)

    async def check(self, ctx: Context, m: type[Model], pk: int) -> bool:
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


def _serialize_scalar(value: Any) -> Any:
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def _normalize_actual(value: Any) -> Any:
    if value == "":
        return None
    return _serialize_scalar(value)


def _resolve_ops(column: Any, value: Any, ctx: Context) -> dict[str, Any]:
    raw: dict[str, Any] = (
        cast("dict[str, Any]", value)
        if isinstance(value, dict) and "$" not in value
        else {"equals": value}
    )
    resolved: dict[str, Any] = {}
    for k, v in raw.items():
        if k in ("mode", "empty", "filled", "accentInsensitive"):
            resolved[k] = v
        elif k == "not":
            resolved[k] = _resolve_ops(column, v, ctx)
        elif k in ("in", "notIn"):
            resolved[k] = [_serialize_scalar(coerce(column, x, ctx)) for x in cast("list[Any]", v)]
        elif k in ("contains", "startsWith", "endsWith"):
            resolved[k] = normalize_nfc(str(v))
        else:
            resolved[k] = _serialize_scalar(coerce(column, v, ctx))
    return resolved


def _eval_ops(actual: Any, ops: dict[str, Any]) -> bool:
    val = _normalize_actual(actual)
    insensitive = ops.get("mode") == "insensitive"
    for k, target in ops.items():
        if k in ("mode", "accentInsensitive"):
            continue
        if k == "empty":
            if val is not None and val != "":
                return False
        elif k == "filled":
            if val is None or val == "":
                return False
        elif k == "not":
            if _eval_ops(val, cast("dict[str, Any]", target)):
                return False
        elif k == "equals":
            if (val is None) != (target is None):
                return False
            if val is not None and str(val) != str(target):
                return False
        elif k in ("in", "notIn"):
            items = [None if x is None else str(x) for x in cast("list[Any]", target)]
            matched = (None if val is None else str(val)) in items
            if (k == "in" and not matched) or (k == "notIn" and matched):
                return False
        elif k in ("contains", "startsWith", "endsWith"):
            if val is None:
                return False
            left = str(val).lower() if insensitive else str(val)
            right = str(target).lower() if insensitive else str(target)
            if (
                (k == "contains" and right not in left)
                or (k == "startsWith" and not left.startswith(right))
                or (k == "endsWith" and not left.endswith(right))
            ):
                return False
        elif k in ("lt", "lte", "gt", "gte"):
            if val is None or target is None:
                return False
            try:
                lhs: Any = float(val) if isinstance(target, (int, float)) else str(val)
                rhs: Any = float(target) if isinstance(target, (int, float)) else str(target)
            except ValueError:
                return False
            if (
                (k == "lt" and not (lhs < rhs))
                or (k == "lte" and not (lhs <= rhs))
                or (k == "gt" and not (lhs > rhs))
                or (k == "gte" and not (lhs >= rhs))
            ):
                return False
    return True


async def compile_guard(
    ctx: Context,
    model: type[Model],
    obj: Any,
    predicate: Predicate,
    editable_fields: set[str],
    inline_fields: Mapping[str, set[str]],
) -> tuple[Any, bool]:
    """Compile a Predicate into a JSON-serializable client form rule and its initial result."""

    async def compile_node(
        m: type[Model],
        current_obj: Any,
        node: dict[str, Any],
        editable: set[str],
        inlines: Mapping[str, set[str]],
        *,
        is_root: bool,
    ) -> tuple[Any, bool]:
        if not node:
            return True, True
        clauses: list[Any] = []
        ok = True
        mapper = inspect(m)
        for key, v in node.items():
            if key in ("AND", "OR"):
                sub_rules: list[Any] = []
                sub_oks: list[bool] = []
                for part in cast("list[dict[str, Any]]", v):
                    r, r_ok = await compile_node(
                        m, current_obj, part, editable, inlines, is_root=is_root
                    )
                    sub_oks.append(r_ok)
                    if key == "AND":
                        if r is False:
                            return False, False
                        if r is not True:
                            sub_rules.append(r)
                    else:
                        if r is True:
                            sub_rules = [True]
                            break
                        if r is not False:
                            sub_rules.append(r)
                branch_ok = all(sub_oks) if key == "AND" else any(sub_oks)
                ok = ok and branch_ok
                if key == "OR" and sub_rules == [True]:
                    continue
                if not sub_rules:
                    if key == "OR":
                        return False, False
                    continue
                clauses.append(sub_rules[0] if len(sub_rules) == 1 else {key: sub_rules})
            elif key == "NOT":
                r, r_ok = await compile_node(
                    m,
                    current_obj,
                    cast("dict[str, Any]", v),
                    editable,
                    inlines,
                    is_root=is_root,
                )
                ok = ok and (not r_ok)
                if isinstance(r, bool):
                    if r:
                        return False, False
                    continue
                clauses.append({"NOT": r})
            elif "." in key:
                head, tail = key.split(".", 1)
                r, r_ok = await compile_node(
                    m, current_obj, {head: {tail: v}}, editable, inlines, is_root=is_root
                )
                ok = ok and r_ok
                if r is False:
                    return False, False
                if r is not True:
                    clauses.append(r)
            elif key in mapper.relationships:
                rel = mapper.relationships[key]
                if rel.uselist and key in inlines:
                    child_m = rel.mapper.class_
                    child_editable = inlines[key]
                    children = (
                        list(getattr(current_obj, key) or ()) if current_obj is not None else []
                    )
                    rel_rule: dict[str, Any] = {}
                    for op, sub in cast("dict[str, dict[str, Any]]", v).items():
                        template_rule, _ = await compile_node(
                            child_m, None, sub, child_editable, {}, is_root=False
                        )
                        child_oks = [
                            (
                                await compile_node(
                                    child_m, child, sub, child_editable, {}, is_root=False
                                )
                            )[1]
                            for child in children
                        ]
                        if op == "some":
                            op_ok = any(child_oks)
                        elif op == "none":
                            op_ok = not any(child_oks)
                        elif op == "every":
                            op_ok = all(child_oks)
                        else:
                            op_ok = False
                        ok = ok and op_ok
                        rel_rule[op] = template_rule
                    clauses.append({key: rel_rule})
                else:
                    if is_root and current_obj is not None and getattr(current_obj, "id", None):
                        rel_ok = await Predicate({key: v}).check(ctx, m, current_obj.id)
                    else:
                        rel_ok = False
                    ok = ok and rel_ok
                    if not rel_ok:
                        return False, False
            else:
                column = field(m, key)
                ops = _resolve_ops(column, v, ctx)
                actual = getattr(current_obj, key, None) if current_obj is not None else None
                if (
                    is_root
                    and current_obj is not None
                    and not getattr(current_obj, "id", None)
                    and actual is None
                    and key in editable
                ):
                    actual = ctx.params.get("initial." + key)
                field_ok = _eval_ops(actual, ops)
                ok = ok and field_ok
                if key in editable:
                    clauses.append({key: ops})
                elif not field_ok:
                    return False, False
        if not clauses:
            return True, ok
        if len(clauses) == 1:
            return clauses[0], ok
        return {"AND": clauses}, ok

    return await compile_node(
        model, obj, predicate.where, editable_fields, inline_fields, is_root=True
    )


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

    def compile(self, ctx: Context | None = None, *, base: Any = None) -> Any:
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
            if isinstance(key, Bucket):
                c = column(key.field)
                fmt = {"month": "YYYY-MM", "year": "YYYY", "day": "YYYY-MM-DD"}[key.unit]
                sqlite = _is_sqlite(ctx, m)
                if ctx and c.type.python_type is datetime:
                    zone = (
                        ctx.locale.timezone.key
                        if hasattr(ctx.locale.timezone, "key")
                        else ctx.settings.TIMEZONE
                    )
                    c = func.obox_local(c, zone) if sqlite else func.timezone(zone, c)
                cols[key.field] = (
                    func.strftime(
                        fmt.replace("YYYY", "%Y").replace("MM", "%m").replace("DD", "%d"), c
                    )
                    if sqlite
                    else func.to_char(c, fmt)
                )
            else:
                cols[key] = column(key)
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
            if self.search.accent_insensitive:
                unacc = unaccent_text(needle) or ""
                stmt = stmt.where(
                    or_(
                        *(
                            _unaccent_expr(column(k), ctx, m).contains(unacc, autoescape=True)
                            for k in self.search.fields
                        )
                    )
                )
            else:
                stmt = stmt.where(
                    or_(
                        *(
                            func.lower(column(k)).contains(needle.lower(), autoescape=True)
                            for k in self.search.fields
                        )
                    )
                )
        if self.groups:
            stmt = stmt.group_by(*list(cols.values())[: len(self.groups)])
        for k, v in self.having.items():
            stmt = stmt.having(compare(cols[k], v, ctx, k, model=m))
        for order in self.order:
            key = order.removeprefix("-")
            c = cols[key] if key in cols else column(key)
            stmt = stmt.order_by(order_clause(c, desc=order.startswith("-")))
        for r in joins:
            stmt = stmt.outerjoin(
                r.and_(ctx.scope(r.property.mapper.class_))
                if ctx and r.property.info.get("guarded")
                else r
            )
        return stmt
