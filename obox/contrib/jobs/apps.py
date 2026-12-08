from obox.apps.config import AppConfig
from obox.contrib.jobs.models import JobsBase

JOBS_APP = "obox.contrib.jobs"


class JobsConfig(AppConfig):
    name = JOBS_APP
    migration_metadata = JobsBase.metadata
