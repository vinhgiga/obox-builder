from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from inspect import isawaitable, iscoroutinefunction
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool


@dataclass(frozen=True, slots=True)
class UserIdentity:
    id: int
    username: str
    superuser: bool


@dataclass(frozen=True, slots=True)
class Context:
    request: Request
    session: AsyncSession
    user: UserIdentity | None
    permissions: frozenset[str]
    csrf_token: str = ""

    def allows(self, permission: str) -> bool:
        return self.user is not None and (self.user.superuser or permission in self.permissions)


async def invoke(callback: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    if iscoroutinefunction(callback):
        return await callback(*args, **kwargs)
    value = await run_in_threadpool(callback, *args, **kwargs)
    return await value if isawaitable(value) else value
