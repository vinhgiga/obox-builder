from obox import Context, ModelResource, ModelView
from obox.contrib.comments import Comment

from tests.jobs_tasks import echo

from .models import Entry


class EntryResource(ModelResource[Entry]):
    comments = True
    history = ["title"]

    def scope(self):
        if self.ctx.user and self.ctx.user.username == "outsider":
            return Entry.title == "Exclusive"
        return ()

    async def on_comment(self, ctx: Context, comment: Comment) -> None:
        await echo.delay(ctx.session, comment.id)
        if comment.text.startswith("rollback:"):
            raise ValueError("Stop the test comment transaction")


class EntryView(ModelView[Entry]):
    resource = EntryResource
    views = ["read", "history", "comments"]
    apis = ["comments", "delete"]


class ApiOnlyView(ModelView[Entry]):
    resource = EntryResource
    apis = ["comments"]


class HtmlOnlyView(ModelView[Entry]):
    resource = EntryResource
    views = ["comments"]


class RemovalView(ModelView[Entry]):
    apis = ["delete"]
