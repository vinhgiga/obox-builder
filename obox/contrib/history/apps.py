from obox.apps.config import AppConfig
from obox.contrib.history.models import history_table


class HistoryConfig(AppConfig):
    name = "obox.contrib.history"
    depends_on = ["obox.contrib.auth"]
    migration_metadata = history_table.metadata
    scripts = ["record-history.js"]
    styles = ["history.css"]
