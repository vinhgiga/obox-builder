from obox.apps.config import AppConfig
from obox.apps.registry import Route
from obox.conf import Settings
from obox.contrib.comments.models import CommentsBase

INBOX = "/_obox/notifications"
FEED = "/v0/_obox/comments"


class CommentsConfig(AppConfig):
    name = "obox.contrib.comments"
    depends_on = ["obox.contrib.auth"]
    migration_metadata = CommentsBase.metadata
    scripts = ["comments.js"]
    styles = ["comments.css"]

    def routes(self, settings: Settings) -> list[Route]:
        return [
            Route("GET", FEED, "api", "comment_feed", "", authenticated_only=True),
            Route("GET", INBOX, "html", "notification_list", "", authenticated_only=True),
            Route(
                "GET", f"{INBOX}/count", "html", "notification_count", "", authenticated_only=True
            ),
            Route(
                "POST",
                f"{INBOX}/read-all",
                "html",
                "notification_read_all",
                "",
                authenticated_only=True,
            ),
            Route(
                "POST",
                f"{INBOX}/{{notification_id}}/read",
                "html",
                "notification_read",
                "",
                authenticated_only=True,
            ),
        ]
