# Route a view with components

Declare the page template and title on its view. The route binds the view to a
path and carries its permission and menu behavior.

```python
from obox.apps import AppConfig
from obox.routes import Route
from obox.views.generic import TemplateView


class RevenueView(TemplateView):
    template_name = "sales/revenue.html"
    title = "Revenue"


class SalesConfig(AppConfig):
    name = "app.sales"
    ui_prefix = "/workspace/sales"
    routes = [
        Route(
            path="/revenue",
            permission="sales.view_sale",
            view=RevenueView,
        ),
    ]
```

Templates decide which components appear and where they sit:

```jinja
{% extends base_template %}
{% block content %}
  <div class="row row-cards">
    <div class="col-md-6">
      {{ component("app.sales.components.RevenueByRegion") }}
    </div>
    <div class="col-md-6">
      {{ component("app.sales.components.RevenueByDistributor") }}
    </div>
  </div>
{% endblock %}
```

`component()` accepts an import path and literal `key`, `title`, and `filters`
options. The app owns each binding and its data routes. A component's source
policy and `components.access` permission protect its data independently from
the route permission. Components appear in the JSON API only when listed in
`AppConfig.components`.
