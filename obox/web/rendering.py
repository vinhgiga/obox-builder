"""Run synchronous template loading and rendering outside the event loop."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from fastapi.templating import Jinja2Templates
from jinja2 import Environment
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response


async def template_response(templates: Jinja2Templates, **kwargs: Any) -> Response:
    return cast(Response, await run_in_threadpool(templates.TemplateResponse, **kwargs))


async def render_template(env: Environment, name: str, context: Mapping[str, Any]) -> str:
    def render() -> str:
        return env.get_template(name).render(context)

    return await run_in_threadpool(render)
