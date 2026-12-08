from obox import AppConfig


class CommentsTestConfig(AppConfig):
    name = "tests.comments_app"
    depends_on = ["obox.contrib.comments", "obox.contrib.jobs"]
