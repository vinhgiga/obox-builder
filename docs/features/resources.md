# Resources and views

Declare a `ModelResource` for shared field selection, validation, record visibility
and write policy.

```python
from decimal import Decimal

from obox import ModelResource
from pydantic import BaseModel

from .models import Product


class ProductInput(BaseModel):
    id: int
    name: str
    price: Decimal


class ProductResource(ModelResource[Product]):
    model = Product
    fields = ["id", "name", "price"]
    schema = ProductInput
    search_fields = ["name"]
    ordering = ["name"]
```

Use `ModelView` to select HTML views for the resource. Declare it in the app's
`views` list.

```python
from obox.apps import AppConfig
from obox.views.generic import DetailView, GridView, ModelView

from .resources import ProductResource


class ProductGrid(GridView):
    field = ["id", "name", "price"]
    page_size = 25


class ProductPages(ModelView):
    name = "product"
    resource = ProductResource
    views = [ProductGrid, DetailView]


class CatalogConfig(AppConfig):
    name = "catalog"
    views = [ProductPages]
```

`GridView` accepts `field`, `page_size`, query seeds, and `summaries`. Set
`form_class` to customize edit forms. Declare a `ModelApi` in `CatalogConfig.apis`
to expose selected REST operations alongside these views.

See the [registration example](../examples/features/register-resource.md),
[list customization](../examples/views/list-and-filters.md) and
[Python reference](../reference/python-api.md).
