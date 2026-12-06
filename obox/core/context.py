from asyncio import to_thread
from collections.abc import Callable
from dataclasses import dataclass
from inspect import isawaitable, iscoroutinefunction
from typing import Any


@dataclass(frozen=True, slots=True)
class UserIdentity:
    id: int
    username: str
    superuser: bool


async def invoke(callback: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    if iscoroutinefunction(callback):
        return await callback(*args, **kwargs)
    value = await to_thread(callback, *args, **kwargs)
    return await value if isawaitable(value) else value
