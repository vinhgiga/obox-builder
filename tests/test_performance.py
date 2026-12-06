import json
import os
from time import perf_counter

import httpx
import pytest
from sqlalchemy import text

from tests.conftest import serve
from tests.test_foundation import HTML, login

pytestmark = pytest.mark.skipif(
    not os.getenv("OBOX_BENCHMARK"),
    reason="set OBOX_BENCHMARK=1 with a test PostgreSQL database",
)


async def test_postgres_grid_blocks(framework):
    if framework.engine.dialect.name != "postgresql":
        pytest.skip("benchmark requires PostgreSQL")
    async with framework.engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO fixture_app_author (display_name) VALUES ('Author')",
            )
        )
        await connection.execute(
            text(
                "INSERT INTO fixture_app_article "
                "(title, created_at, secret, score, keywords, author_id) "
                "SELECT 'Article ' || n, timestamp '2026-01-01', '', n, '[]'::json, 1 "
                "FROM generate_series(1, 100000) AS n",
            )
        )
        await connection.execute(text("ANALYZE fixture_app_article"))
    async with serve(framework) as url, httpx.AsyncClient(base_url=url) as client:
        await login(client)
        samples: list[float] = []
        for block in range(110):
            query = {"take": 100, "skip": block * 100, "orderBy": [{"id": "asc"}]}
            started = perf_counter()
            response = await client.post(
                f"{HTML}/article:query",
                data={
                    "q": json.dumps(query),
                    "partial": "rows",
                },
            )
            if block >= 10:
                samples.append((perf_counter() - started) * 1000)
            assert response.status_code == 200, response.text
            assert response.text.count('role="row"') == 100
    p95 = sorted(samples)[94]
    print(f"PostgreSQL grid 100-row blocks: p95 {p95:.1f} ms")  # noqa: T201
    assert p95 < 300
