from typing import Literal

from obox import (
    Autocomplete,
    Context,
    FormView,
    GridView,
    ModelResource,
    ModelView,
    Schema,
    Select,
    action,
    computed,
)
from pydantic import Field
from sqlalchemy import func, select

from .models import Article, Author, Kit, Notice, Tag, article_tags


class AuthorResource(ModelResource[Author]):
    relations = ["articles"]
    relation_label = "display_name"


class AuthorView(ModelView[Author]):
    resource = AuthorResource
    apis = ["list", "query", "create", "read"]


class ArticleResource(ModelResource[Article]):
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


class ArticleGrid(GridView[Article]):
    fields = ["title", "created_at", "score", "tags", "tag_count"]
    summaries = {"score": "sum"}
    tag_count = computed(
        select(func.count())
        .select_from(article_tags)
        .where(
            article_tags.c.article_id == Article.id,
        )
        .scalar_subquery()
    )


class SyncOptions(Schema):
    days_back: int = Field(alias="daysBack")


class SyncPreview(Schema):
    options: SyncOptions


class ArticleView(ModelView[Article]):
    resource = ArticleResource
    apis = ["list", "query", "read", "create", "update", "delete", "history"]
    views = [ArticleGrid, "read", "create", "update", "delete", "history"]

    @action.post(permission="sync")
    def sync_data(self, days_back: int, ctx: Context) -> dict[str, int]:
        return {"days_back": days_back, "is_user": int(ctx.user is not None)}

    @action.post(permission="preview")
    def preview_sync(self, payload: SyncPreview) -> SyncOptions:
        return payload.options


class TagView(ModelView[Tag]):
    apis = ["list", "query", "read", "create"]


class NoticeSchema(Schema):
    id: int
    title_text: str = Field(alias="displayTitle")


class NoticeResource(ModelResource[Notice]):
    schema = NoticeSchema
    history = ["title_text"]


class NoticeView(ModelView[Notice]):
    resource = NoticeResource
    apis = ["list", "query", "read", "create", "update", "delete", "history"]
    public_apis = ["query", "read", "create"]
    views = ["list", "read", "create", "update"]
    public_views = ["read"]


class KitResource(ModelResource[Kit]):
    def scope(self):
        return Kit.code != "KIT-H"


KIT_STATUS_OPTIONS = {"OK": "Good", "NG": "Faulty", "STOPPED": "Stopped"}


async def custom_kit_categories(ctx: Context) -> list[str]:
    return ["Async category"]


class KitCreateForm(FormView[Kit]):
    fields = ["category", "location", "code", "status"]
    widgets = {
        "category": Autocomplete(),
        "status": Select(KIT_STATUS_OPTIONS),
    }


class KitUpdateForm(KitCreateForm):
    action = "update"
    widgets = {
        "category": Autocomplete(custom_kit_categories),
        "status": Select(KIT_STATUS_OPTIONS),
    }


class KitView(ModelView[Kit]):
    resource = KitResource
    views = ["list", "read", KitCreateForm, KitUpdateForm, "delete"]


type CcRecipients = list[Literal["engineering", "qa"]]


class EmailInput(Schema):
    to: list[Literal["support", "sales"]] = Field(min_length=1)
    cc: CcRecipients | None = None
    subject: str = Field(default="Status update", min_length=3)


class SendEmailForm(FormView[EmailInput]):
    schema = EmailInput
    template = "fixture_app/send_email.html"
    success_url = "/_obox/apps/fixture_app"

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
