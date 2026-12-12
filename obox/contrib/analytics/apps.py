from obox.apps.config import AppConfig
from obox.contrib.analytics.views import ANALYTICS_APP
from obox.contrib.auth.apps import AUTH_APP


class AnalyticsConfig(AppConfig):
    name = ANALYTICS_APP
    bundled = True
    depends_on = [AUTH_APP]
