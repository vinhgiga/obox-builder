"""Entry point for one task execution in a child process."""

import asyncio
import inspect
import json
import os
import sys
import threading
import traceback
from datetime import datetime
from importlib import import_module
from pathlib import Path
from typing import Any

from obox.apps.registry import Registry
from obox.conf import settings
from obox.contrib.jobs.registry import TaskRequest, encode_json, get_task, task_request


async def execute(data: dict[str, Any]) -> dict[str, Any]:
    retryable = False
    try:
        if module := os.environ.get("OBOX_SETTINGS_MODULE"):
            Registry(settings.get(module))
        import_module(data["module"])
        definition = get_task(data["name"])
        token = task_request.set(
            TaskRequest(
                id=data["id"],
                name=data["name"],
                retries=data["retries"],
                hostname=data["worker"],
                expires=datetime.fromisoformat(data["expires"]) if data["expires"] else None,
                priority=data["priority"],
            )
        )
        try:
            value = definition(*data["args"], **data["kwargs"])
            if inspect.isawaitable(value):
                value = await value
            return {"status": "SUCCESS", "result": json.loads(encode_json(value))}
        except Exception as exc:
            retryable = isinstance(exc, definition.autoretry_for)
            raise
        finally:
            task_request.reset(token)
    except Exception as exc:  # noqa: BLE001 - application callbacks can raise arbitrary exceptions.
        frames = traceback.extract_tb(exc.__traceback__)
        lines = [f"  {frame.filename}:{frame.lineno} in {frame.name}" for frame in frames]
        trace = "\n".join([*lines, type(exc).__name__])[-16_384:]
        return {"status": "FAILURE", "traceback": trace, "retryable": retryable}


def main() -> None:
    input_path, output_path = map(Path, sys.argv[1:])

    def watch_parent() -> None:
        # Read the raw descriptor so the daemon holds no buffered I/O lock at exit.
        os.read(sys.stdin.fileno(), 1)
        os._exit(70)

    threading.Thread(target=watch_parent, daemon=True).start()
    data = json.loads(input_path.read_text(encoding="utf-8"))
    input_path.unlink()
    result = asyncio.run(execute(data))
    output_path.write_text(
        json.dumps(result, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    # Each process runs one task. Application threads may still be alive.
    os._exit(0)


if __name__ == "__main__":
    main()
