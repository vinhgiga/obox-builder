from typing import TYPE_CHECKING

from obox.apps.config import AppConfig
from obox.apps.routes import InstalledApp, Route
from obox.contrib.analytics.registry import dashboard_routes
from obox.contrib.analytics.views import ANALYTICS_APP
from obox.contrib.auth.apps import AUTH_APP
from obox.views import AppPage

if TYPE_CHECKING:
    from obox.apps.registry import Registry


class AnalyticsConfig(AppConfig):
    name = ANALYTICS_APP
    bundled = True
    depends_on = [AUTH_APP]
    scripts = ["dashboard.js"]
    styles = ["dashboard.css"]

    def page_routes(
        self, registry: "Registry", app: InstalledApp, view: type[AppPage]
    ) -> list[Route]:
        return dashboard_routes(app, view, registry.pages, registry.routes)
