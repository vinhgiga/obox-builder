from typing import TYPE_CHECKING

from obox.apps.config import AppConfig
from obox.apps.routes import ModelPage, Route
from obox.conf import Settings
from obox.contrib.comments.models import CommentsBase

if TYPE_CHECKING:
    from obox.apps.registry import Registry

INBOX = "/obox/notifications"
INBOX_ROUTE = "obox-notifications"
FEED = "/v0/obox/comments"
COMMENT_ROUTES = [
    ("GET", "/comments", "comments"),
    ("GET", "/comments/mentions", "comment_mentions"),
    ("POST", "/comments", "comment_create"),
    ("PATCH", "/comments/{comment_id}", "comment_edit"),
    ("DELETE", "/comments/{comment_id}", "comment_delete"),
    ("PUT", "/comments/{comment_id}/reactions/{emoji}", "comment_reaction"),
    ("DELETE", "/comments/{comment_id}/reactions/{emoji}", "comment_reaction"),
    ("PUT", "/comments/{comment_id}/resolved", "comment_resolved"),
    ("DELETE", "/comments/{comment_id}/resolved", "comment_resolved"),
    ("PUT", "/following", "comment_follow"),
]


class CommentsConfig(AppConfig):
    name = "obox.contrib.comments"
    bundled = True
    depends_on = ["obox.contrib.auth"]
    features = ["comments"]
    model_actions = ["comments"]
    migration_metadata = CommentsBase.metadata
    scripts = ["comments.js"]
    styles = ["comments.css"]

    def model_routes(
        self,
        registry: "Registry",
        page: ModelPage,
        action: str,
        base: str,
        surface: str,
        public: bool,
    ) -> list[Route]:
        resource = page.resource
        if public:
            raise ValueError(f"{resource.key}: comments cannot be public")
        if not resource.config.comments:
            raise ValueError(f"{resource.key}: comments route requires comments = True")
        if registry.files_enabled and any(
            resource.aliases.get(name) == "comments" for name in resource.attachments
        ):
            raise ValueError(
                f"{resource.key}: attachment alias 'comments' is reserved for comments"
            )

        routes: list[Route] = []
        for method, suffix, route_action in COMMENT_ROUTES:
            permission = "comments" if route_action in {"comments", "comment_follow"} else "comment"
            routes.append(
                Route(
                    method,
                    f"{base}/{{item_id}}{suffix}",
                    surface,
                    route_action,
                    f"{resource.key}.{permission}",
                    page=page,
                )
            )
        return routes

    def routes(self, settings: Settings) -> list[Route]:
        return [
            Route("GET", FEED, "api", "comment_feed", "", authenticated_only=True),
            Route(
                "GET",
                INBOX,
                "html",
                "notification_list",
                "",
                authenticated_only=True,
                name=INBOX_ROUTE,
            ),
            Route(
                "GET",
                f"{INBOX}/count",
                "html",
                "notification_count",
                "",
                authenticated_only=True,
                name="obox-notification-count",
            ),
            Route(
                "POST",
                f"{INBOX}/read-all",
                "html",
                "notification_read_all",
                "",
                authenticated_only=True,
                name="obox-notifications-read-all",
            ),
            Route(
                "POST",
                f"{INBOX}/{{notification_id}}/read",
                "html",
                "notification_read",
                "",
                authenticated_only=True,
                name="obox-notification-read",
            ),
        ]
