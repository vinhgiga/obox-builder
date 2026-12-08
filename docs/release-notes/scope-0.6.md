# Obox 0.6 dashboard scope

An authenticated dashboard can show KPI cards, regular and stacked bar charts,
donut charts, and pivot tables from multiple registered model resources. Each
panel has one source and inherits the dashboard's source by default. The order
and return request panels below use separate resources and grids.

## Application API

Install `obox.contrib.analytics` alongside `obox.contrib.auth` in `Settings.apps`.
For this example, use `apps = ["obox.contrib.auth", "obox.contrib.analytics", "sales"]`.

Declare the resources, model views and dashboard in `sales/views.py`. The
example assumes `Order` and `ReturnRequest` models with the fields shown.

```python
from obox import ModelResource, ModelView
from obox.contrib.analytics import Bar, Count, Dashboard, Donut, Number, Pivot, Sum

from .models import Order, ReturnRequest


class OrderResource(ModelResource[Order]):
    group = ["distributor", "region", "revenue"]
    filter = ["distributor", "region"]


class ReturnRequestResource(ModelResource[ReturnRequest]):
    group = ["reason"]
    filter = ["reason"]


class OrderView(ModelView[Order]):
    resource = OrderResource
    views = ["list"]


class ReturnRequestView(ModelView[ReturnRequest]):
    resource = ReturnRequestResource
    views = ["list"]


class RevenueDashboard(Dashboard):
    name = "revenue"
    title = "Tổng quan doanh thu"
    source = OrderView
    layout = [
        ("revenue", "north", "central", "south"),
        ("by_distributor", "by_region"),
        "pivot",
        ("return_count", "return_reasons"),
    ]

    revenue = Number(Sum("revenue"), title="Tổng doanh thu", currency="USD")
    north = Number(Sum("revenue"), title="Miền Bắc", where={"region": "north"}, currency="USD")
    central = Number(Sum("revenue"), title="Miền Trung", where={"region": "central"}, currency="USD")
    south = Number(Sum("revenue"), title="Miền Nam", where={"region": "south"}, currency="USD")
    by_distributor = Bar(x="distributor", y=Sum("revenue"), series="region", stacked=True)
    by_region = Bar(x="region", y=Sum("revenue"), order="-y")
    pivot = Pivot(rows="distributor", columns="region", value=Sum("revenue"))
    return_count = Number(Count(), title="Phiếu trả hàng", source=ReturnRequestView)
    return_reasons = Donut(by="reason", value=Count(), source=ReturnRequestView)
```

Register the dashboard in `sales/apps.py`.

```python
from obox import AppConfig

from .views import RevenueDashboard


class SalesConfig(AppConfig):
    name = "sales"
    depends_on = ["obox.contrib.analytics"]
    pages = [RevenueDashboard]
```

- A panel can reference a registered `ModelView` from its app or a direct app dependency.
- Each string in `layout` spans a row. A tuple puts panels side by side, and rows stack on small screens.
- `Count()` counts scoped records and `Sum(field)` sums a numeric field. Declarations use Python field names. `where` applies fixed equality conditions. Dimensions are direct text, integer or boolean columns.
- `Bar` sorts by group by default. `order="-y"` sorts by value or by the combined value of each bar when a series is configured. `Pivot` accepts one row field, an optional column field and one metric. Set `totals=False` to hide totals.
- Startup and `obox check` validate the layout, sources, fields and allowlists.

## Requests and permissions

`GET /sales/revenue` serves the shell and placeholders without querying the source data. The browser loads the panel fragments from `GET /sales/revenue/_panel/{panel}`, with at most four in flight per page. A failed panel offers a local retry. The aggregate runs in SQL under a ten-second timeout, using the same compiler and resource scope as other resource queries.

Grant `sales.revenue.view` to allow the page and its aggregate fragments. Each graphic element or pivot cell links to the source grid if the viewer also holds that source's `list` permission and the source exposes an HTML grid. The grid applies its own permission, scope, fixed panel conditions and selected group. A stacked segment and a pivot cell can carry two group conditions. The grid retains the conditions through searches, sorts and pagination until the viewer clears the dashboard filter. Set `drill=False` to disable links on an individual chart or pivot.

Charts animate when their data arrives and respect reduced-motion preferences. Their data tables provide keyboard access. Bars support up to 100 grouped values, donuts up to 12, and pivots up to 50 rows by 20 columns. Panels over these limits prompt the viewer to narrow the data. Pivot totals include the full result within those bounds, and missing cells stay distinct from zero.

Interactive shared filters, cross-resource aggregation inside a single panel, additional chart types, multi-level and multi-metric pivots, relation or date-bucket grouping, dashboard APIs, export, caching and a visual editor are deferred.
