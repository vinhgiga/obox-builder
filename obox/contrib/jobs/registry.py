from __future__ import annotations

import inspect
import json
import math
import re
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast, overload

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from obox.contrib.jobs.models import Task

NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.:-]{0,154}")
JSON_LIMIT = 1_048_576


def encode_json(value: Any) -> str:
    encoded = json.dumps(value, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > JSON_LIMIT:
        raise ValueError("Task data exceeds 1 MiB")
    return encoded


@dataclass(frozen=True, slots=True)
class TaskRequest:
    id: str
    name: str
    retries: int
    hostname: str
    expires: datetime | None = None
    priority: int = 0


task_request: ContextVar[TaskRequest] = ContextVar("obox.jobs.request")


def current_task() -> TaskRequest:
    """Return the current attempt's metadata, including the task's stable ID."""
    return task_request.get()


@dataclass(frozen=True, slots=True)
class TaskDefinition:
    func: Callable[..., Any]
    name: str
    queue: str
    max_retries: int
    expires: datetime | None
    priority: int | None
    time_limit: float
    autoretry_for: tuple[type[Exception], ...]

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.func(*args, **kwargs)

    async def delay(self, db: AsyncSession, *args: Any, **kwargs: Any) -> Task:
        return await self.apply_async(db, args=args, kwargs=kwargs)

    async def apply_async(
        self,
        db: AsyncSession,
        *,
        args: Sequence[Any] = (),
        kwargs: dict[str, Any] | None = None,
        eta: datetime | None = None,
        expires: datetime | None = None,
        priority: int | None = None,
        queue: str | None = None,
        dedup_key: str | None = None,
    ) -> Task:
        from obox.contrib.jobs.services import enqueue

        return await enqueue(
            db,
            self,
            args=args,
            kwargs=kwargs,
            eta=eta,
            expires=expires,
            priority=priority,
            queue=queue,
            dedup_key=dedup_key,
        )


_tasks: dict[str, TaskDefinition] = {}


@overload
def task(function: Callable[..., Any], /) -> TaskDefinition: ...


@overload
def task(
    *,
    name: str | None = None,
    queue: str = "default",
    max_retries: int = 3,
    expires: datetime | None = None,
    priority: int | None = None,
    time_limit: float = 300.0,
    autoretry_for: tuple[type[Exception], ...] = (Exception,),
) -> Callable[[Callable[..., Any]], TaskDefinition]: ...


def task(
    function: Callable[..., Any] | None = None,
    /,
    *,
    name: str | None = None,
    queue: str = "default",
    max_retries: int = 3,
    expires: datetime | None = None,
    priority: int | None = None,
    time_limit: float = 300.0,
    autoretry_for: tuple[type[Exception], ...] = (Exception,),
) -> TaskDefinition | Callable[[Callable[..., Any]], TaskDefinition]:
    """Register an importable sync or async function. Max retries excludes its first attempt."""
    if type(max_retries) is not int or max_retries < 0:
        raise ValueError("max_retries must be a nonnegative integer")
    if not math.isfinite(time_limit) or time_limit <= 0:
        raise ValueError("time_limit must be finite and positive")
    if not all(
        isinstance(exc, type) and issubclass(exc, Exception)
        for exc in cast(tuple[object, ...], autoretry_for)
    ):
        raise ValueError("autoretry_for must contain Exception classes")

    def register(func: Callable[..., Any]) -> TaskDefinition:
        if (
            not inspect.isfunction(func)
            or inspect.isgeneratorfunction(func)
            or inspect.isasyncgenfunction(func)
            or func.__qualname__ != func.__name__
            or func.__module__ == "__main__"
        ):
            raise ValueError("Tasks must be importable module-level functions")
        key = f"{func.__module__}.{func.__name__}" if name is None else name
        if not NAME.fullmatch(key):
            raise ValueError("Task names must contain 1 to 155 safe characters")
        if (existing := _tasks.get(key)) is not None and existing.func is not func:
            raise ValueError(f"Duplicate task name {key!r}")
        definition = TaskDefinition(
            func, key, queue, max_retries, expires, priority, time_limit, tuple(autoretry_for)
        )
        _tasks[key] = definition
        return definition

    return register(function) if function is not None else register


def get_task(name: str) -> TaskDefinition:
    try:
        return _tasks[name]
    except KeyError:
        raise ValueError(f"Unknown task {name!r}. Import its task module first.") from None


def task_names() -> tuple[str, ...]:
    return tuple(_tasks)
