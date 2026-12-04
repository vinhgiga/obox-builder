# Add an analytics chart

Define a chart using a mapped model, then reference it where it should appear in
the route's template.

```python
from obox.apps import AppConfig
from obox.components.views import ComponentView
from obox.contrib.analytics import Bar, Sum
from obox.routes import Route

from app.sales.models import Sale


class RevenueByRegion(Bar):
    name = "revenueByRegion"
    source = Sale
    fields = ["region", "revenue"]
    title = "Revenue by region"
    x = "region"
    y = Sum("revenue")
    order = "-y"


class RevenueView(ComponentView):
    template_name = "sales/revenue.html"
    title = "Revenue"
    component_names = ["revenueByRegion"]


class SalesConfig(AppConfig):
    name = "sales"
    components = [RevenueByRegion]
    views = [
        Route(
            path="/revenue",
            permission="sales.view_sale",
            view=RevenueView,
        ),
    ]
```

```jinja
{% extends base_template %}
{% block content %}
  {{ components.revenueByRegion }}
{% endblock %}
```

The source model's authorization policy controls aggregate and field access.
The data endpoint requires `sales.components.access` in addition to any
permission and source policy declared by the component.
