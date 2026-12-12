from obox.apps.config import AppConfig
from obox.contrib.jobs.models import JobsBase

JOBS_APP = "jobs"


class JobsConfig(AppConfig):
    name = JOBS_APP
    bundled = True
    migration_metadata = JobsBase.metadata
