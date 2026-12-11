from obox import GridView, ModelResource, ModelView
from obox.contrib.analytics import Bar, Count, Dashboard, Donut, Months, Number, Pivot, Sum

from .models import Order, ReturnRequest


class OrderResource(ModelResource[Order]):
    group = ["distributor", "sales_region", "revenue", "scheduled_on"]
    filter = ["distributor", "sales_region", "paid"]

    def scope(self):
        return Order.visible.is_(True)


class OrderGrid(GridView[Order]):
    fields = ["reference", "distributor", "sales_region", "revenue"]
    group = ["sales_region"]


class OrderView(ModelView[Order]):
    resource = OrderResource
    views = [OrderGrid]


class ReturnRequestResource(ModelResource[ReturnRequest]):
    group = ["reason"]
    filter = ["reason"]

    def scope(self):
        return ReturnRequest.archived.is_(False)


class ReturnRequestView(ModelView[ReturnRequest]):
    resource = ReturnRequestResource
    views = ["list"]


class RevenueDashboard(Dashboard):
    title = "Revenue overview"
    source = OrderView
    layout = [("revenue", "by_distributor"), ("by_region", "return_reasons"), "pivot", "returns"]

    revenue = Number(Sum("revenue"), where={"paid": True}, currency="USD")
    by_distributor = Bar(
        x="distributor", y=Sum("revenue"), series="sales_region", stacked=True, where={"paid": True}
    )
    by_region = Bar(x="sales_region", y=Sum("revenue"), order="-y", where={"paid": True})
    pivot = Pivot(
        rows="distributor", columns="sales_region", value=Sum("revenue"), where={"paid": True}
    )
    returns = Number(Count(), source=ReturnRequestView)
    return_reasons = Donut(by="reason", value=Count(), source=ReturnRequestView)


class MonthlyDashboard(Dashboard):
    source = OrderView
    layout = ["orders"]
    orders = Bar(x=Months("scheduled_on", 3), y=Count(), where=lambda: Order.paid.is_(True))
