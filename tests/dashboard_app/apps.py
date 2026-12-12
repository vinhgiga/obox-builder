from obox import AppConfig

from .views import MonthlyDashboard, OrderView, ReturnRequestView, RevenueDashboard


class DashboardConfig(AppConfig):
    name = "dashboard_app"
    depends_on = ["analytics"]
    routes = [OrderView, ReturnRequestView, RevenueDashboard, MonthlyDashboard]
