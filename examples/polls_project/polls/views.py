from obox import GridView, ModelResource, ModelView

from .models import Choice, Question
from .schemas import QuestionSchema, QuestionUpdateSchema


class QuestionResource(ModelResource[Question]):
    schema = QuestionSchema
    update_schema = QuestionUpdateSchema
    history = ["text", "pub_date"]
    relation_label = "text"


class QuestionGrid(GridView[Question]):
    fields = ["text", "pub_date", "choices"]
    sort = ["-pub_date"]
    summaries = {"id": "count"}


class QuestionView(ModelView[Question]):
    resource = QuestionResource
    views = [QuestionGrid, "read", "create", "update", "delete", "history"]
    apis = ["list", "query", "read", "create", "update", "delete", "history"]


class ChoiceView(ModelView[Choice]):
    views = ["list", "read", "create", "update", "delete"]
    apis = ["list", "query", "read", "create", "update", "delete"]
