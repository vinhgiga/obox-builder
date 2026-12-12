from obox import AppConfig

from .views import ChoiceView, QuestionView


class PollsConfig(AppConfig):
    name = "polls"
    routes = [QuestionView, ChoiceView]
