import asyncio
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from obox.conf import settings
from obox.db.engine import close_engines, default_session_factory
from sqlalchemy import text


@pytest.mark.parametrize(
    "options", [{}, {"autocommit": False}] if sys.version_info >= (3, 12) else [{}]
)
def test_sqlite_foreign_keys_are_enabled_on_every_runtime_connection(
    tmp_path: Path, options: dict[str, bool]
) -> None:
    async def scenario() -> None:
        with patch.object(settings, "_wrapped", None):
            settings.configure(
                DATABASES={"default": {"NAME": tmp_path / "db.sqlite3", "OPTIONS": options}}
            )
            try:
                factory = default_session_factory()
                async with factory() as first, factory() as second:
                    assert (await first.execute(text("PRAGMA foreign_keys"))).scalar_one() == 1
                    assert (await second.execute(text("PRAGMA foreign_keys"))).scalar_one() == 1
            finally:
                await close_engines()

    asyncio.run(scenario())
