from typing import Literal

from obox import (
    Autocomplete,
    Context,
    CreateView,
    FormView,
    GridView,
    ModelResource,
    ModelView,
    Schema,
    Select,
    UpdateView,
    action,
    computed,
)
from pydantic import Field
from sqlalchemy import func, select

from .models import Article, Author, Kit, Notice, Tag, article_tags


class AuthorResource(ModelResource):
    model = Author
    relations = ["articles"]
    relation_label = "display_name"


class AuthorView(ModelView):
    resource = AuthorResource
    apis = ["list", "create", "read"]


class ArticleResource(ModelResource):
    model = Article
    hidden = ["secret"]
    history = ["title", "score", "keywords", "author_id"]
    relations = ["tags"]
    filter = ["id", "created_at", "author.display_name", "score", "keywords", "tags"]
    sort = ["id", "created_at", "author.display_name", "score"]
    search = ["title", "author.display_name"]
    fulltext = {"title": "simple"}
    group = ["score", "created_at", "author.display_name"]

    def scope(self):
        return Article.score >= 0


class ArticleGrid(GridView):
    fields = ["title", "created_at", "score", "tags", "tag_count"]
    summaries = {"score": "sum"}


class SyncOptions(Schema):
    days_back: int = Field(alias="daysBack")


class SyncPreview(Schema):
    options: SyncOptions


class ArticleView(ModelView):
    resource = ArticleResource
    tag_count = computed(
        select(func.count())
        .select_from(article_tags)
        .where(
            article_tags.c.article_id == Article.id,
        )
        .scalar_subquery()
    )
    apis = ["list", "read", "create", "update", "delete", "history", "sync_data", "preview_sync"]
    views = [ArticleGrid, "detail", "create", "update", "delete", "history"]

    @action(permission="sync")
    def sync_data(self, days_back: int, ctx: Context) -> dict[str, int]:
        return {"days_back": days_back, "is_user": int(ctx.user is not None)}

    @action(permission="preview")
    def preview_sync(self, payload: SyncPreview) -> SyncOptions:
        return payload.options


class TagView(ModelView[Tag]):
    apis = ["list", "read", "create"]


class NoticeSchema(Schema):
    id: int
    title_text: str = Field(alias="displayTitle")


class NoticeResource(ModelResource):
    model = Notice
    history = ["title_text"]


class NoticeView(ModelView):
    resource = NoticeResource
    read_schema = create_schema = update_schema = NoticeSchema
    apis = ["list", "read", "create", "update", "delete", "history"]
    public_apis = ["list", "read", "create"]
    views = ["grid", "detail", "create", "update"]
    public_views = ["detail"]


class KitResource(ModelResource):
    model = Kit

    def scope(self):
        return Kit.code != "KIT-H"


KIT_STATUS_OPTIONS = {"OK": "Good", "NG": "Faulty", "STOPPED": "Stopped"}


async def custom_kit_categories(ctx: Context) -> list[str]:
    return ["Async category"]


class KitCreateForm(CreateView):
    fields = ["category", "location", "code", "status"]
    widgets = {
        "category": Autocomplete(),
        "status": Select(KIT_STATUS_OPTIONS),
    }


class KitUpdateForm(UpdateView):
    fields = KitCreateForm.fields
    widgets = {
        "category": Autocomplete(custom_kit_categories),
        "status": Select(KIT_STATUS_OPTIONS),
    }


class KitView(ModelView):
    resource = KitResource
    views = ["grid", "detail", KitCreateForm, KitUpdateForm, "delete"]


type CcRecipients = list[Literal["engineering", "qa"]]


class EmailInput(Schema):
    to: list[Literal["support", "sales"]] = Field(min_length=1)
    cc: CcRecipients | None = None
    subject: str = Field(default="Status update", min_length=3)


class SendEmailForm(FormView):
    name = "send_email"
    schema = EmailInput
    template_name = "fixture_app/send_email.html"
    success_url = "/obox/apps/fixture-app"

    def get_context(self, ctx: Context) -> dict[str, object]:
        return {
            "recipients": [("support", "Support"), ("sales", "Sales")],
            "cc_nodes": [
                {
                    "value": "product",
                    "label": "Product teams",
                    "children": [
                        {"value": "engineering", "label": "Engineering"},
                        {"value": "qa", "label": "QA"},
                    ],
                }
            ],
        }

    async def handle(self, ctx: Context, data: EmailInput) -> None:
        ctx.request.app.state.sent_email = data
