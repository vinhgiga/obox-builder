from obox import GridView, ModelResource, ModelView

from .models import Choice, Question
from .schemas import QuestionSchema


class QuestionResource(ModelResource[Question]):
    read_schema = QuestionSchema
    relation_label = "text"


class QuestionGrid(GridView[Question]):
    fields = ["text", "pub_date", "choices"]
    sort = ["-pub_date"]
    summaries = {"id": "count"}


class QuestionView(ModelView[Question]):
    resource = QuestionResource
    views = [QuestionGrid, "read", "create", "update", "delete"]
    apis = ["list", "query", "read", "create", "update", "delete"]


class ChoiceView(ModelView[Choice]):
    views = ["list", "read", "create", "update", "delete"]
    apis = ["list", "query", "read", "create", "update", "delete"]
