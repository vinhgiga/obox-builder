from obox import AppConfig

from .views import ApiOnlyView, EntryView, HtmlOnlyView, RemovalView


class CommentsTestConfig(AppConfig):
    name = "comments_app"
    depends_on = ["comments", "jobs"]
    routes = [EntryView, ApiOnlyView, HtmlOnlyView, RemovalView]
