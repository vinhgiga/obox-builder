from obox import AppConfig

from .views import SendEmailForm


class FixtureConfig(AppConfig):
    name = "tests.fixture_app"
    forms = [("send_email", SendEmailForm)]
