from obox.apps.config import AppConfig
from obox.apps.registry import ANALYTICS_APP, AUTH_APP


class AnalyticsConfig(AppConfig):
    name = ANALYTICS_APP
    depends_on = [AUTH_APP]
    scripts = ["dashboard.js"]
    styles = ["dashboard.css"]
