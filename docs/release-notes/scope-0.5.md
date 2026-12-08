# Scope 0.5: Background jobs

Add `"obox.contrib.jobs"` to `Settings.apps` and apply its schema with
`uv run obox migrate jobs`. Run the worker from the project directory in a
separate process using the same settings and database as the application.
For SQLite, use a shared database file and start with the default concurrency
of one. PostgreSQL workers can run concurrently against the same queues.

## Declare and enqueue a task

Put importable sync or async functions in an installed app's `tasks.py`.
Their names default to `<module>.<function>`. Supply `name=` to keep names
stable when moving a task to another module.

```python
from obox.contrib.jobs import current_task, task


@task(max_retries=3)
async def build_report(report_id: int) -> dict:
    request = current_task()
    return {"report_id": report_id, "job_id": request.id}
```

Import the task in the application and call `await build_report.delay(session, report.id)`
using the same session as the business write. Flush new records first if you
need a database-assigned ID. The job becomes visible when the caller commits.
Rolling back the caller's transaction removes the job along with the original write.

Use `.apply_async(session, args=[report.id], ...)` or
`enqueue(session, "reports.tasks.build_report", args=[report.id], ...)` for
queue selection, priority from 0 to 255, timezone-aware `eta` and `expires`,
or a `dedup_key`. Higher priority runs first among eligible jobs. A matching
dedup key returns the existing job if the task, queue, arguments, priority and
expiry match. The original ETA stays in effect. Arguments and results must
serialize to JSON and fit within 1 MiB each.

## Run and manage jobs

```console
uv run obox jobs worker
uv run obox jobs worker --queue default --queue reports --concurrency 2
uv run obox jobs worker --once
uv run obox jobs enqueue reports.tasks.build_report --args "[12]"
uv run obox jobs status TASK_ID
uv run obox jobs retry TASK_ID
uv run obox jobs revoke TASK_ID
uv run obox jobs purge --days 30
```

Pass `--settings MODULE` before `jobs` to select the settings module. Task
commands import `<app>.tasks` from installed apps. Pass a repeatable
`--module MODULE` after `jobs` to load additional modules. Workers leave queued
jobs for task names they have not registered available to other workers until expiry.
When creating a `Worker` in Python, import the task modules first and pass the
app's `settings_module` if it differs from `OBOX_SETTINGS_MODULE`.

The worker runs one task per child process and defaults to a 300-second time
limit per attempt. Exceptions matching `autoretry_for` retry with backoff.
`max_retries` counts retries after the initial attempt. Revoking a running job
invalidates its lease and the worker stops the child on its next lease check.
Manual retry requeues a failed or revoked job under the same ID with a fresh
retry budget. A past expiry is cleared on manual retry.

A worker crash can cause an attempt to run again after its lease expires.
Use the stable ID from `current_task()` to deduplicate external side effects.
`TaskAttempt` and `Worker` in `obox.contrib.jobs.models` provide attempt history
and worker presence. The worker updates `heartbeat_at` every 10 seconds and
sets `stopped_at` on graceful shutdown. Purge deletes completed jobs and their
attempts after the retention period, which defaults to 30 days.
