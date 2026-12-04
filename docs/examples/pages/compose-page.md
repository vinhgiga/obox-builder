# Route a view with components

Declare the page template and title on its view. The route binds the view to a
path and carries its permission and menu behavior.

```python
from obox.apps import AppConfig
from obox.components.views import ComponentView
from obox.routes import Route

from .components import RevenueByDistributor, RevenueByRegion


class RevenueView(ComponentView):
    template_name = "sales/revenue.html"
    title = "Revenue"
    component_names = ["revenueByRegion", "revenueByDistributor"]


class SalesConfig(AppConfig):
    name = "sales"
    components = [RevenueByRegion, RevenueByDistributor]
    views = [
        Route(
            path="/revenue",
            permission="sales.view_sale",
            view=RevenueView,
        ),
    ]
```

Templates place the components by their configured names.

```jinja
{% extends base_template %}
{% block content %}
  <div class="row row-cards">
    <div class="col-md-6">
      {{ components.revenueByRegion }}
    </div>
    <div class="col-md-6">
      {{ components.revenueByDistributor }}
    </div>
  </div>
{% endblock %}
```

The app owns each binding and its data routes. A component's source policy and
`components.access` permission protect its data independently of the page's
route permission.
