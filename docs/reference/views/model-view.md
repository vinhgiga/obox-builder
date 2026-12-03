# `ModelView`

`ModelView` groups HTML routes under an app and resource name. Set the required
`name` and list the view classes in `views`. Add `ModelResource.as_view()` to
fill in the default HTML routes and supply the shared resource to the views.
Register REST routes separately through [`ModelApi`](../api.md).

```python
from obox.apps import AppConfig
from obox.views.generic import GridView, ModelView, ViewConfig

from .models import Product
from .resources import Products


class ProductGrid(GridView[Product]):
    title = "All products"
    fields = ["name", "price"]


class ProductsByPrice(GridView[Product]):
    name = "by_price"
    title = "By price"
    fields = ["name", "price"]
    view = ViewConfig(sort=["-price"])


class ProductPages(ModelView):
    name = "products"
    views = [ProductGrid, ProductsByPrice, Products.as_view()]


class CatalogConfig(AppConfig):
    name = "catalog"
    routes = [ProductPages]
```

`ProductGrid` handles `/catalog/products`. The selector links to the sorted grid
at `/catalog/products/-/views/by_price`.
Each grid keeps its own fields and query defaults. Use `name` on a saved view
to choose its URL segment and `title` to set the visible label. Configure
`Products.ordering_fields` to allow the `price` sort used in this example.

## Attributes

| Attribute | Default | Description |
| --- | --- | --- |
| `name` | required | URL segment following the app namespace. |
| `views` | empty | View classes and an optional `ModelResource.as_view()` declaration. |

The first grid handles the collection URL. A `DetailView`, `CreateView`,
`UpdateView`, `DeleteView`, or `HistoryView` takes the corresponding route.
Further grids and custom forms use `/-/views/<name>`.

Collection views require the resource's `list` permission. Forms require its
`create` permission. `CreateView` writes through the resource. A configured
`FormView` can handle a custom submission. For direct registration, use
`admin.site.register(ProductPages)`.
