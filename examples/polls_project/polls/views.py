from obox import GridView, ModelResource, ModelView

from .models import Choice, Question
from .schemas import QuestionSchema, QuestionUpdateSchema


class QuestionResource(ModelResource):
    model = Question
    history = ["text", "pub_date"]
    relation_label = "text"


class QuestionGrid(GridView):
    fields = ["text", "pub_date", "choices"]
    sort = ["-pub_date"]
    summaries = {"id": "count"}


class QuestionView(ModelView):
    resource = QuestionResource
    read_schema = create_schema = QuestionSchema
    update_schema = QuestionUpdateSchema
    views = [QuestionGrid, "detail", "create", "update", "delete", "history"]
    apis = ["list", "read", "create", "update", "delete", "history"]


class ChoiceView(ModelView[Choice]):
    views = ["grid", "detail", "create", "update", "delete"]
    apis = ["list", "read", "create", "update", "delete"]
