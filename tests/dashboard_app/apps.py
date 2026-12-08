from obox import AppConfig

from .views import RevenueDashboard


class DashboardConfig(AppConfig):
    name = "tests.dashboard_app"
    depends_on = ["obox.contrib.analytics"]
    pages = [RevenueDashboard]
