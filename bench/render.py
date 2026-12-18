"""Compare ten eager count cards with a single template and the same ten COUNTs."""

import asyncio
import statistics
import tempfile
import time
from pathlib import Path

from obox import Page, Settings, create_app
from obox.auth import Role
from obox.components import page
from obox.core import Context
from obox.query import Count, Query
from obox.ui import Number, graph
from obox.views import derive
from starlette.requests import Request


async def benchmark():
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(
            Settings(
                SECRET_KEY="bench",
                DATABASES={"default": f"sqlite+aiosqlite:///{Path(tmp) / 'bench.db'}"},
            )
        )
        reg = app.state.registry
        async with reg.database.engines["default"].begin() as conn:
            await conn.run_sync(Role.metadata.create_all)
        req = Request(
            {
                "type": "http",
                "app": app,
                "session": {"csrf": "bench"},
                "headers": [],
                "query_string": b"",
            }
        )
        spec = derive("auth", "role", "list")
        async with reg.database.session() as db:
            ctx = Context(reg, db, req)
            ctx.tabs = {}
            ctx.spec = spec
            ctx.grants = {"*"}
            ctx.user.id = 1
            ctx.user.display_name = "bench"
            template = reg.env.from_string(
                """{% extends "base.html" %}{% block content %}{% for n in counts %}
                <div class="component"><h3>{{ loop.index }}</h3>
                <a class="display-5">{{ n }}</a></div>{% endfor %}{% endblock %}"""
            )

            async def mono():
                counts = [
                    await db.scalar(
                        Query(Role, aggregates={"n": Count()}, where={"id": {"gte": i}}).compile(
                            ctx
                        )
                    )
                    for i in range(10)
                ]
                return template.render(counts=counts, ctx=ctx, url_for=ctx.url, csrf="bench")

            def cards(lazy):
                view = type(
                    "Cards",
                    (Page,),
                    {
                        f"count{i}": Number(
                            data=Role, title=str(i), lazy=lazy, where={"id": {"gte": i}}
                        )
                        for i in range(10)
                    },
                )
                reg.nodes[view] = graph(view)

                async def render():
                    ctx.memo.clear()
                    spec.view = view
                    return await page(ctx)

                return render

            runs = {"mono": mono, "eager": cards(False), "lazy": cards(True)}
            results = {k: [] for k in runs}
            for _ in range(41):
                for k, fn in runs.items():
                    start = time.perf_counter()
                    await fn()
                    results[k].append(1000 * (time.perf_counter() - start))
            med = {k: statistics.median(v[1:]) for k, v in results.items()}
            print(med, "ms", f"eager overhead: {med['eager'] / med['mono'] - 1:.1%}")
        await reg.database.dispose()


if __name__ == "__main__":
    asyncio.run(benchmark())
