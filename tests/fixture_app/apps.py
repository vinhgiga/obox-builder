from obox import AppConfig

from .views import ArticleView, AuthorView, KitView, NoticeView, SendEmailForm, TagView


class FixtureConfig(AppConfig):
    name = "fixture_app"
    routes = [AuthorView, ArticleView, TagView, NoticeView, KitView, SendEmailForm]
