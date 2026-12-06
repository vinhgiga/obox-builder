from obox import FormView, GridView, ModelResource, ModelView

from .models import Choice, Question


class QuestionResource(ModelResource[Question]):
    relations = ["choices"]
    relation_label = "text"


class QuestionGrid(GridView[Question]):
    fields = ["text", "pub_date", "choices"]
    sort = ["-pub_date"]
    summaries = {"id": "count"}


class QuestionCreate(FormView[Question]):
    inlines = {"choices": "text"}


class QuestionUpdate(QuestionCreate):
    action = "update"


class QuestionDelete(QuestionCreate):
    action = "delete"


class QuestionView(ModelView[Question]):
    resource = QuestionResource
    views = [QuestionGrid, "read", QuestionCreate, QuestionUpdate, QuestionDelete]
    apis = ["list", "query", "read", "create", "update", "delete"]


class ChoiceView(ModelView[Choice]):
    views = ["list", "read", "create", "update", "delete"]
    apis = ["list", "query", "read", "create", "update", "delete"]
