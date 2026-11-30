import asyncio
import json
import shutil
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from obox.contrib.jobs import worker
from obox.contrib.jobs.models import Task


def test_task_result_files_run_off_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        loop_thread = threading.get_ident()
        threads: list[int] = []
        paths: list[Path] = []
        write_input = worker._write_input
        read_result = worker._read_result
        make_directory = tempfile.mkdtemp
        remove_directory = shutil.rmtree

        def tracked_write(path: Path, data: dict[str, Any]) -> None:
            threads.append(threading.get_ident())
            write_input(path, data)

        def tracked_read(path: Path) -> dict[str, Any] | None:
            threads.append(threading.get_ident())
            return read_result(path)

        def tracked_mkdir(*args: Any, **kwargs: Any) -> str:
            threads.append(threading.get_ident())
            return cast(str, make_directory(*args, **kwargs))

        def tracked_rmtree(*args: Any, **kwargs: Any) -> None:
            threads.append(threading.get_ident())
            remove_directory(*args, **kwargs)

        monkeypatch.setattr(worker, "_write_input", tracked_write)
        monkeypatch.setattr(worker, "_read_result", tracked_read)
        monkeypatch.setattr(tempfile, "mkdtemp", tracked_mkdir)
        monkeypatch.setattr(shutil, "rmtree", tracked_rmtree)

        class Child:
            returncode = 0

            async def wait(self) -> int:
                return 0

            def kill(self) -> None:
                self.returncode = -9

        async def spawn(*args: Any, **kwargs: Any) -> Child:
            input_path, output_path = map(Path, args[-2:])
            assert json.loads(input_path.read_text(encoding="utf-8"))["task_id"] == "job-1"
            output_path.write_text(
                json.dumps({"status": "SUCCESS", "result": {"ok": True}}), encoding="utf-8"
            )
            paths.append(output_path)
            return Child()

        def task_function() -> None:
            pass

        monkeypatch.setattr(worker, "get_task", lambda _: SimpleNamespace(func=task_function))
        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        task = SimpleNamespace(
            id="job-1",
            name="tests.task",
            args=[],
            kwargs={},
            retries=0,
            worker="worker-1",
            expires=None,
            priority=0,
        )

        assert await worker._execute(cast(Task, task)) == {
            "status": "SUCCESS",
            "result": {"ok": True},
        }
        assert threads
        assert all(thread != loop_thread for thread in threads)
        assert paths
        assert not paths[0].parent.exists()

    asyncio.run(scenario())
