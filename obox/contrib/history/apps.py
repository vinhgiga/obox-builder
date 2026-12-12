from typing import TYPE_CHECKING

from obox.apps.config import AppConfig
from obox.apps.routes import ModelPage, Route
from obox.contrib.history.models import history_table

if TYPE_CHECKING:
    from obox.apps.registry import Registry


class HistoryConfig(AppConfig):
    name = "history"
    bundled = True
    depends_on = ["auth"]
    model_actions = ["history"]
    migration_metadata = history_table.metadata
    scripts = ["record-history.js"]
    styles = ["history.css"]

    def model_routes(
        self,
        registry: "Registry",
        page: ModelPage,
        action: str,
        base: str,
        surface: str,
        public: bool,
    ) -> list[Route]:
        key = page.resource.key
        if public:
            raise ValueError(f"{key}: history cannot be public")
        if not page.resource.history:
            raise ValueError(f"{key}: history route requires history columns")
        return [
            Route(
                "GET",
                f"{base}/{{item_id}}/history",
                surface,
                action,
                page.resource.identity.permission("history"),
                page=page,
            )
        ]
