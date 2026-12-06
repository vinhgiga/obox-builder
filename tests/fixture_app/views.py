from obox import GridView, ModelResource, ModelView, Schema, action, computed
from obox.core.context import Context
from pydantic import Field
from sqlalchemy import func, select

from .models import Article, Author, Notice, Tag, article_tags


class AuthorResource(ModelResource[Author]):
    relations = ["articles"]
    relation_label = "display_name"


class AuthorView(ModelView[Author]):
    resource = AuthorResource
    apis = ["list", "query", "create", "read"]


class ArticleResource(ModelResource[Article]):
    hidden = ["secret"]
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


class ArticleView(ModelView[Article]):
    resource = ArticleResource
    apis = ["list", "query", "read", "create", "update", "delete"]
    views = [ArticleGrid, "read", "create", "update", "delete"]

    @action.post(permission="sync")
    def sync_data(self, days_back: int, ctx: Context) -> dict[str, int]:
        return {"days_back": days_back, "is_user": int(ctx.user is not None)}


class TagView(ModelView[Tag]):
    apis = ["list", "query", "read", "create"]


class NoticeSchema(Schema):
    id: int
    title_text: str = Field(alias="displayTitle")


class NoticeResource(ModelResource[Notice]):
    schema = NoticeSchema


class NoticeView(ModelView[Notice]):
    resource = NoticeResource
    apis = ["list", "query", "read", "create", "update"]
    public_apis = ["query", "read", "create"]
    views = ["list", "read", "create", "update"]
    public_views = ["read"]
