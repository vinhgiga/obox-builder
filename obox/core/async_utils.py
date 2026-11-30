"""Run synchronous extension hooks without blocking async callers."""

import asyncio
from inspect import isawaitable, iscoroutinefunction
from typing import Any


async def invoke(method: Any, *args: Any, **kwargs: Any) -> Any:
    if iscoroutinefunction(method):
        return await method(*args, **kwargs)
    result = await asyncio.to_thread(method, *args, **kwargs)
    return await result if isawaitable(result) else result
