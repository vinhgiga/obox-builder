from typing import Protocol, cast

from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


class Cursor(Protocol):
    def execute(self, statement: str) -> object: ...
    def close(self) -> None: ...


class Connection(Protocol):
    def cursor(self) -> Cursor: ...


def make_engine(database_url: str) -> AsyncEngine:
    url = make_url(database_url)
    match url.drivername:
        case "sqlite":
            url = url.set(drivername="sqlite+aiosqlite")
        case "postgres" | "postgresql":
            url = url.set(drivername="postgresql+asyncpg")
        case "sqlite+aiosqlite" | "postgresql+asyncpg":
            pass
        case _:
            raise ValueError("Obox supports SQLite with aiosqlite and PostgreSQL with asyncpg")
    engine = create_async_engine(url)
    if url.get_backend_name() == "sqlite":

        def enable_foreign_keys(raw_connection: object, _record: object) -> None:
            cursor = cast(Connection, raw_connection).cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        event.listen(engine.sync_engine, "connect", enable_foreign_keys)
    return engine
