"""Canonical case-insensitive matching for collection queries."""

from typing import Any, cast
from unicodedata import normalize

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.functions import GenericFunction


def folded(value: str | None) -> str | None:
    return None if value is None else normalize("NFC", normalize("NFD", value).casefold())


class CaseFold(GenericFunction[str]):
    name = "obox_casefold"
    type = sa.String()
    inherit_cache = True


@compiles(CaseFold)
def _lower(element: CaseFold, compiler: Any, **kwargs: Any) -> str:
    return f"lower({compiler.process(element.clauses, **kwargs)})"


@compiles(CaseFold, "postgresql")
def _postgres(element: CaseFold, compiler: Any, **kwargs: Any) -> str:
    if (compiler.dialect.server_version_info or ()) < (18,):
        return _lower(element, compiler, **kwargs)
    clause = compiler.process(element.clauses, **kwargs)
    return f"normalize(casefold(normalize({clause}, NFD) COLLATE pg_catalog.pg_unicode_fast), NFC)"


@compiles(CaseFold, "sqlite")
def _sqlite(element: CaseFold, compiler: Any, **kwargs: Any) -> str:
    return cast(str, compiler.visit_function(element, **kwargs))


def casefold_like(column: Any, value: str, *, startswith: bool = False) -> Any:
    escaped = value.replace("/", "//").replace("%", "/%").replace("_", "/_")
    folded_value = CaseFold(sa.literal(escaped))
    field = CaseFold(column)
    if startswith:
        return field.startswith(folded_value, escape="/")
    return field.contains(folded_value, escape="/")


async def enable_casefold(session: AsyncSession) -> None:
    if session.get_bind().dialect.name != "sqlite":
        return
    connection = await session.connection()

    def register(sync_connection: sa.Connection) -> None:
        if not sync_connection.info.get("obox_casefold"):
            dbapi = cast(Any, sync_connection.connection.dbapi_connection)
            dbapi.create_function("obox_casefold", 1, folded, deterministic=True)
            sync_connection.info["obox_casefold"] = True

    await connection.run_sync(register)
