from obox import AppConfig


class FilesTestConfig(AppConfig):
    name = "tests.files_app"
    depends_on = ["obox.contrib.files"]
