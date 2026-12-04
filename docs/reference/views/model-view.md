# ModelView

Set `name` and `resource` and list the desired classes in `views`.
The group mounts at `/<app>/<name>`. Use lowercase identifiers for both names.

```python
from obox.apps import AppConfig
from obox.views.generic import DetailView, GridView, ModelView

from .resources import Products


class ProductGrid(GridView):
    field = ["name", "price"]
    sort = ["-price"]


class ProductPages(ModelView):
    name = "products"
    resource = Products
    views = [ProductGrid, DetailView]


class CatalogConfig(AppConfig):
    name = "catalog"
    views = [ProductPages]
```

The example exposes these paths.

| Path | Permission |
| --- | --- |
| `/catalog/products` | `catalog.products.list` |
| `/catalog/products/{pk}` | `catalog.products.read` |

Add `CreateView` for `/new`, `UpdateView` for `/{pk}/edit`, and `DeleteView` for
`/{pk}/delete` relative to the group.

Declare a [CRUD API](../api.md) alongside the view group to expose REST routes.
