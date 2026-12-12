from typing import TYPE_CHECKING

from obox.apps.config import AppConfig
from obox.apps.routes import InstalledApp, Route
from obox.contrib.files.fields import ACCESS, CREATE_UPLOAD_PATH, UPLOAD_PATH
from obox.contrib.files.models import FilesBase
from obox.views import BaseView

if TYPE_CHECKING:
    from obox.apps.registry import Registry

FILE_ROUTES = {
    creating: {
        action: Route(method, path + suffix, "api", action, ACCESS)
        for method, suffix, action in [
            ("POST", "", "file_create"),
            ("GET", "/{file_id}/state", "file_state"),
            ("PATCH", "/{file_id}", "file_append"),
            ("PUT", "/{file_id}", "file_rename"),
            ("GET", "/{file_id}", "file_download"),
        ]
    }
    for creating, path in [(False, UPLOAD_PATH), (True, CREATE_UPLOAD_PATH)]
}


class _FileRoutes(BaseView):
    @classmethod
    def bind_routes(cls, registry: "Registry", app: InstalledApp) -> list[Route]:
        return [route for routes in FILE_ROUTES.values() for route in routes.values()]


class FilesConfig(AppConfig):
    name = "files"
    bundled = True
    depends_on = ["auth"]
    migration_metadata = FilesBase.metadata
    routes = [_FileRoutes]
