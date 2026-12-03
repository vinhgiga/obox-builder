# `ModelView`

`ModelView` binds one shared `ModelResource` to its HTML routes. Register the
`ModelView` subclass to apply its resource, route name, and custom view classes.
Registration also creates the resource's default REST routes.

The shared HTML and REST suffix defaults to the model class name in
`snake_case`, so `Product` uses `/product`.

```python
from obox.apps import AppConfig
from obox.views.generic import CreateView, GridView, ListView, ModelView, ViewConfig

from .models import Product
from .resources import Products


class ProductGrid(GridView[Product]):
    title = "All products"
    fields = ["name", "price"]


class ProductsByPrice(GridView[Product]):
    name = "by_price"
    title = "By price"
    fields = ["name", "price"]
    view = ViewConfig(sort=("-price",))


class ProductPages(ModelView[Product]):
    resource = Products
    name = "products"
    saved_views = [ProductGrid, ProductsByPrice, ListView, CreateView]


class CatalogConfig(AppConfig):
    name = "catalog"
    routes = [ProductPages]
```

`ProductGrid` handles `/catalog/products`. The selector links to the sorted grid
at `/catalog/products/-/views/by_price`, the list, and the creation form.
Each grid keeps its own fields and query defaults. Use `name` on a saved view
to choose its URL segment and `title` to set the visible label. Configure
`Products.ordering_fields` to allow the `price` sort used in this example.

## Attributes

| Attribute | Default | Description |
| --- | --- | --- |
| `resource` | required | `ModelResource` class whose query and write policy is shared by these routes. |
| `name` | `None` | URL suffix used for the registered model routes. |
| `saved_views` | empty | Ordered grid, list, or form view classes. The first collection view handles the resource URL. A built-in grid fills that role when none is declared. |
| `detail_view` | `None` | `DetailView` subclass for the record page. |
| `create_view` | `None` | `CreateView` subclass for the create page. |
| `update_view` | `None` | `UpdateView` subclass for the edit page. |
| `delete_view` | `None` | `DeleteView` subclass for the delete page. |
| `history_view` | `None` | Subclass of `obox.contrib.activity.views.HistoryView` for tracked records. |

Collection views require the resource's `list` permission. Forms require its
`create` permission. `CreateView` writes through the resource. A configured
`FormView` can handle a custom submission. For direct registration, use
`admin.site.register(ProductPages)`.
