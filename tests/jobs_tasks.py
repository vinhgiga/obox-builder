import time
from pathlib import Path

from obox.contrib.jobs import current_task, task


@task
def echo(value):
    return value


@task(max_retries=1, autoretry_for=(LookupError,))
async def flaky():
    request = current_task()
    if request.retries == 0:
        raise LookupError("a value that must stay out of the traceback")
    return {"id": request.id, "retries": request.retries}


@task(max_retries=0, time_limit=1.5)
def slow():
    time.sleep(60)


@task
def write_after_delay(path):
    Path(path).touch()
    time.sleep(60)
    return "finished"
