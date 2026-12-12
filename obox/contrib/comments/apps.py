from typing import TYPE_CHECKING

from obox.apps.config import AppConfig
from obox.apps.routes import InstalledApp, ModelPage, Route
from obox.contrib.comments.models import CommentsBase
from obox.views import BaseView

if TYPE_CHECKING:
    from obox.apps.registry import Registry

FEED = "/v0/obox/comments"
COMMENT_ROUTES = [
    ("GET", "/comments", "comments"),
    ("POST", "/comments", "comment_create"),
    ("PATCH", "/comments/{comment_id}", "comment_edit"),
    ("DELETE", "/comments/{comment_id}", "comment_delete"),
    ("PUT", "/comments/{comment_id}/resolved", "comment_resolved"),
    ("DELETE", "/comments/{comment_id}/resolved", "comment_resolved"),
]


class _CommentFeed(BaseView):
    @classmethod
    def bind_routes(cls, registry: "Registry", app: InstalledApp) -> list[Route]:
        return [Route("GET", FEED, "api", "comment_feed", "", authenticated_only=True)]


class CommentsConfig(AppConfig):
    name = "comments"
    bundled = True
    depends_on = ["auth"]
    model_actions = ["comments"]
    migration_metadata = CommentsBase.metadata
    routes = [_CommentFeed]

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
            permission = "comments" if route_action == "comments" else "comment"
            routes.append(
                Route(
                    method,
                    f"{base}/{{item_id}}{suffix}",
                    surface,
                    route_action,
                    resource.identity.permission(permission),
                    page=page,
                )
            )
        return routes
