from obox import Context, ModelResource, ModelView
from obox.contrib.comments import Comment

from tests.jobs_tasks import echo

from .models import Entry


class EntryResource(ModelResource):
    model = Entry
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


class EntryView(ModelView):
    resource = EntryResource
    views = ["detail", "history", "comments"]
    apis = ["comments", "delete"]


class ApiOnlyView(ModelView):
    name = "api_only"
    resource = EntryResource
    apis = ["comments"]


class HtmlOnlyView(ModelView):
    name = "html_only"
    resource = EntryResource
    views = ["comments"]


class RemovalView(ModelView[Entry]):
    name = "removal"
    apis = ["delete"]
