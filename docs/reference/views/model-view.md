# `ModelView`

`ModelView` binds one shared `ModelResource` to its HTML routes. Register the
`ModelView` subclass to apply its resource, URL slug, and custom view classes.
Registration also creates the resource's default REST routes.

The shared HTML and REST suffix defaults to the model class name in
`snake_case`, so `Product` uses `/product`.

```python
from obox.apps import AppConfig
from obox.views.generic import GridView, ModelView

from .models import Product
from .resources import Products


class ProductGrid(GridView[Product]):
    fields = ["name", "price"]


class ProductPages(ModelView[Product]):
    resource = Products
    slug = "products"
    list_view = ProductGrid


class CatalogConfig(AppConfig):
    name = "catalog"

    def ready(self) -> None:
        self.register(ProductPages)
```

Here, `slug = "products"` explicitly chooses `/catalog/products` and
`/v0/catalog/products`. Remove it to use `/catalog/product` and
`/v0/catalog/product` for the default `Product` route.

## Attributes

| Attribute | Default | Description |
| --- | --- | --- |
| `resource` | required | `ModelResource` class whose query and write policy is shared by these routes. |
| `slug` | `None` | URL suffix used for the registered model routes. |
| `list_view` | `None` | Primary collection view. Defaults to the built-in `GridView`. |
| `detail_view` | `None` | `DetailView` subclass for the record page. |
| `create_view` | `None` | `CreateView` subclass for the create page. |
| `update_view` | `None` | `UpdateView` subclass for the edit page. |
| `delete_view` | `None` | `DeleteView` subclass for the delete page. |
| `history_view` | `None` | Subclass of `obox.contrib.activity.views.HistoryView` for tracked records. |

The Grid is at `/<prefix>`. The runtime applies the configured app and UI
prefixes. For direct registration, use `obox.register(ProductPages)`. Register
the `ModelResource` directly when the default HTML views are sufficient.
