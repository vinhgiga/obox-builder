from obox import AppConfig

from .views import DocumentView


class FilesTestConfig(AppConfig):
    name = "files_app"
    depends_on = ["files"]
    routes = [DocumentView]
