import asyncio
import json
import signal
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from subprocess import run
from uuid import uuid4

import pytest
from obox.apps.registry import Registry
from obox.cli.jobs import run_until_signal
from obox.conf import Settings
from obox.contrib.jobs import Worker, enqueue, retry, revoke
from obox.contrib.jobs.models import Task, TaskAttempt, utcnow
from obox.contrib.jobs.models import Worker as WorkerRecord
from obox.contrib.jobs.services import purge
from obox.contrib.jobs.worker import LeaseLost, claim, finish
from obox.db.engine import make_engine
from obox.migrations import Migrations
from sqlalchemy import inspect, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from tests.conftest import POSTGRES
from tests.jobs_tasks import echo, flaky, slow, write_after_delay


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgresql",
            marks=pytest.mark.skipif(not POSTGRES, reason="set OBOX_TEST_DATABASE_URL"),
        ),
    ]
)
async def jobs_db(tmp_path, request):
    url = POSTGRES if request.param == "postgresql" else f"sqlite:///{tmp_path / 'jobs.sqlite3'}"
    registry = Registry(Settings(apps=["obox.contrib.jobs"], database_url=url, _env_file=None))
    engine = make_engine(url)
    migrations = Migrations(registry, engine)
    try:
        await migrations.upgrade("jobs", "head")
        await migrations.check()
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await migrations.downgrade("jobs", "base")
        async with engine.connect() as connection:
            tables = await connection.run_sync(lambda conn: inspect(conn).get_table_names())
        assert {"obox_task", "obox_task_attempt", "obox_worker"}.isdisjoint(tables)
        await engine.dispose()


async def test_enqueue_transaction_and_dedup(jobs_db):
    async with jobs_db() as db:
        with pytest.raises(ValueError, match="timezone-aware"):
            await echo.apply_async(db, args=[1], eta=datetime(2026, 12, 8))  # noqa: DTZ001
        with pytest.raises(ValueError, match="1 MiB"):
            await echo.delay(db, "a" * 1_048_576)
        row = await echo.delay(db, "rollback")
        async with jobs_db() as reader:
            assert await reader.get(Task, row.id) is None
        await db.rollback()
    async with jobs_db() as reader:
        assert await reader.scalar(select(Task.id)) is None

    local_eta = datetime(2026, 12, 8, tzinfo=timezone(timedelta(hours=7)))

    async def submit():
        async with jobs_db.begin() as db:
            return await enqueue(
                db, echo.name, args=[{"b": 1, "a": 2}], eta=local_eta, dedup_key="once"
            )

    first, second = await asyncio.gather(submit(), submit())
    assert first.id == second.id
    assert second.eta == local_eta.astimezone(UTC)
    async with jobs_db.begin() as db:
        same = await echo.apply_async(db, args=[{"a": 2, "b": 1}], dedup_key="once")
        assert same.id == first.id
        with pytest.raises(ValueError, match="dedup_key already"):
            await echo.apply_async(db, args=["different"], dedup_key="once")


async def test_claim_order_expiry_and_competition(jobs_db):
    now = utcnow()
    async with jobs_db.begin() as db:
        low = await echo.apply_async(db, args=["low"], eta=now, priority=1)
        high = await echo.apply_async(db, args=["high"], eta=now, priority=9)
        future = await echo.apply_async(
            db, args=["later"], eta=now + timedelta(days=1), priority=99
        )
        single = await echo.apply_async(db, args=["single"], queue="single")
        unknown = Task(id=str(uuid4()), name="missing.task", priority=100)
        expired = Task(id=str(uuid4()), name="missing.task", expires=now)
        db.add_all([unknown, expired])
    assert (await claim(jobs_db, ["default"], "one", 60)).id == high.id
    assert (await claim(jobs_db, ["default"], "one", 60)).id == low.id
    assert await claim(jobs_db, ["default"], "one", 60) is None
    one, two = await asyncio.gather(
        claim(jobs_db, ["single"], "one", 60), claim(jobs_db, ["single"], "two", 60)
    )
    assert [row.id for row in (one, two) if row is not None] == [single.id]
    async with jobs_db() as db:
        assert (await db.get(Task, unknown.id)).status == "PENDING"
        assert (await db.get(Task, future.id)).status == "PENDING"
        assert (await db.get(Task, expired.id)).status == "REVOKED"


async def expire_lease(jobs_db, task_id):
    async with jobs_db.begin() as db:
        await db.execute(
            update(Task)
            .where(Task.id == task_id)
            .values(locked_until=utcnow() - timedelta(seconds=1))
        )


async def test_lease_recovery_revoke_and_purge(jobs_db):
    async with jobs_db.begin() as db:
        recoverable = await echo.delay(db, "recoverable")
        exhausted = await slow.apply_async(db, queue="exhausted")
        expired = await echo.apply_async(db, args=["expired"], expires=utcnow())
    stale = await claim(jobs_db, ["default"], "one", 60)
    assert stale.id == recoverable.id
    assert (await claim(jobs_db, ["exhausted"], "one", 60)).id == exhausted.id
    await expire_lease(jobs_db, recoverable.id)
    await expire_lease(jobs_db, exhausted.id)
    assert await claim(jobs_db, ["exhausted"], "two", 60) is None
    replacement = await claim(jobs_db, ["default"], "two", 60)
    assert replacement.id == stale.id
    assert replacement.retries == 1
    with pytest.raises(LeaseLost):
        await finish(jobs_db, stale, {"status": "SUCCESS", "result": "stale"})
    async with jobs_db.begin() as db:
        assert await revoke(db, replacement.id)
        assert not await revoke(db, replacement.id)
        assert await retry(db, expired.id)
    with pytest.raises(LeaseLost):
        await finish(jobs_db, replacement, {"status": "SUCCESS", "result": "revoked"})
    async with jobs_db.begin() as db:
        attempts = await db.scalars(
            select(TaskAttempt.status)
            .where(TaskAttempt.task_id == stale.id)
            .order_by(TaskAttempt.retries)
        )
        assert attempts.all() == ["ABANDONED", "REVOKED"]
        assert (await db.get(Task, exhausted.id)).status == "FAILURE"
        assert (await db.get(Task, expired.id)).expires is None
        assert await purge(db, utcnow()) == 2
        assert await db.scalar(select(TaskAttempt.id)) is None
        assert (await db.get(Task, expired.id)).status == "RETRY"


async def test_process_timeout_and_auto_retry(jobs_db):
    async with jobs_db.begin() as db:
        retrying = await flaky.apply_async(db, priority=1)
        timed_out = await slow.delay(db)
    worker = Worker(jobs_db)
    assert await worker.run_once()
    async with jobs_db.begin() as db:
        pending = await db.get(Task, retrying.id)
        assert pending.status == "RETRY"
        assert pending.retries == 1
        assert "LookupError" in pending.traceback
        assert "must stay out" not in pending.traceback
        pending.eta = utcnow()
    assert await worker.run_once()
    assert await worker.run_once()
    async with jobs_db() as db:
        succeeded = await db.get(Task, retrying.id)
        failed = await db.get(Task, timed_out.id)
        assert succeeded.status == "SUCCESS"
        assert succeeded.result == {
            "id": succeeded.id,
            "retries": 1,
        }
        assert failed.status == "FAILURE"
        assert failed.traceback == "TimeoutError"


async def test_revoke_stops_child_and_signal_drains_worker(jobs_db, tmp_path, monkeypatch):
    path = tmp_path / "started"
    async with jobs_db.begin() as db:
        row = await write_after_delay.delay(db, str(path))
    worker = Worker(jobs_db, lease_seconds=3, poll_interval=0.05)
    monkeypatch.setattr("obox.contrib.jobs.worker.PRESENCE_INTERVAL", 0.05)
    running = asyncio.create_task(run_until_signal(worker))
    try:
        async with asyncio.timeout(15):
            while not path.exists():
                if running.done():
                    await running
                    pytest.fail("Worker exited before starting the task")
                await asyncio.sleep(0.05)
            async with jobs_db.begin() as db:
                assert await revoke(db, row.id)
                presence = await db.get(WorkerRecord, worker.hostname)
                assert presence.heartbeat_at > presence.started_at
            signal.raise_signal(signal.SIGINT)
            await running
    finally:
        if not running.done():
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
    async with jobs_db() as db:
        assert (await db.get(WorkerRecord, worker.hostname)).stopped_at is not None
        assert (await db.get(Task, row.id)).status == "REVOKED"


def test_jobs_cli(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OBOX_SETTINGS_MODULE", "missing_default_settings")
    app = tmp_path / "demo"
    app.mkdir()
    (app / "__init__.py").touch()
    (app / "apps.py").write_text(
        "from obox.apps import AppConfig\nclass DemoConfig(AppConfig):\n    name = 'demo'\n",
        encoding="utf-8",
    )
    (app / "tasks.py").write_text(
        "from obox.conf import settings\n"
        "from obox.contrib.jobs import task\n"
        "@task\n"
        "async def identify():\n"
        "    return settings.default_locale\n",
        encoding="utf-8",
    )
    (tmp_path / "extra.py").write_text(
        "from obox.contrib.jobs import task\n"
        "@task(queue='extra')\n"
        "def add(x, *, y):\n"
        "    return x + y\n",
        encoding="utf-8",
    )
    (tmp_path / "worker_settings.py").write_text(
        "from obox.conf import Settings as BaseSettings\n"
        "class Settings(BaseSettings):\n"
        "    apps: list[str] = ['obox.contrib.jobs', 'demo']\n"
        "    default_locale: str = 'vi'\n",
        encoding="utf-8",
    )

    def cli(*arguments, expected=0):
        command = [
            sys.executable,
            "-c",
            "from obox.cli import cli; cli()",
            "--settings",
            "worker_settings",
            *arguments,
        ]
        result = run(command, cwd=tmp_path, capture_output=True, text=True, timeout=30, check=False)  # noqa: S603
        assert result.returncode == expected, result.stdout + result.stderr
        return result.stdout.strip()

    cli("migrate", "jobs")
    auto = cli("jobs", "enqueue", "demo.tasks.identify")
    cli("jobs", "worker", "--once")
    assert json.loads(cli("jobs", "status", auto))["result"] == "vi"
    extra = cli(
        "jobs", "--module", "extra", "enqueue", "extra.add", "--args", "[2]", "--kwargs", '{"y": 3}'
    )
    cli("jobs", "worker", "--queue", "extra", "--once")
    assert json.loads(cli("jobs", "status", extra))["status"] == "PENDING"
    assert cli("jobs", "revoke", extra) == "True"
    assert cli("jobs", "--module", "extra", "retry", extra) == "True"
    cli("jobs", "--module", "extra", "worker", "--queue", "extra", "--once")
    assert json.loads(cli("jobs", "status", extra))["result"] == 5
    assert cli("jobs", "purge", "--days", "0") == "2"
    cli("jobs", "status", extra, expected=1)
