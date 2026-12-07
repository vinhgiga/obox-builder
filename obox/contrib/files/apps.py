from obox.apps.config import AppConfig
from obox.apps.registry import Route
from obox.conf import Settings
from obox.contrib.files.fields import ACCESS, UPLOAD_PATH
from obox.contrib.files.models import FilesBase


class FilesConfig(AppConfig):
    name = "obox.contrib.files"
    depends_on = ["obox.contrib.auth"]
    migration_metadata = FilesBase.metadata
    scripts = ["files.js"]

    def routes(self, settings: Settings) -> list[Route]:
        return [
            Route(method, UPLOAD_PATH + suffix, "api", action, ACCESS)
            for method, suffix, action in [
                ("POST", "", "file_create"),
                ("GET", "/{file_id}/state", "file_state"),
                ("PATCH", "/{file_id}", "file_append"),
                ("PUT", "/{file_id}", "file_rename"),
                ("GET", "/{file_id}", "file_download"),
            ]
        ]
