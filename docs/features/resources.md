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

Register `ProductResource` to publish both HTML and REST CRUD.

```python
from obox.contrib import admin

admin.site.register(ProductResource)
```

Use `ModelView` to attach custom HTML views to a resource. Register the view
class to apply its views, resource, and optional route name together.

```python
from obox.views.generic import GridView, ModelView

from .models import Product
from .resources import ProductResource


class ProductGrid(GridView[Product]):
    fields = ["id", "name", "price"]
    page_size = 25


class ProductPages(ModelView[Product]):
    resource = ProductResource
    saved_views = [ProductGrid]
```

Use `admin.site.register(ProductPages)` to select custom views directly.
`GridView` accepts `fields`, `page_size`, `view` and `template_name`. Edit
views accept `fieldsets` and `form_class`. To customize REST routes, mount a
`ModelApi` router separately.

Declare `routes = [ProductPages]` on the app's `AppConfig` for app-prefixed
routes and permissions such as `catalog.product.list`.

See the [registration example](../examples/features/register-resource.md),
[list customization](../examples/views/list-and-filters.md) and
[Python reference](../reference/python-api.md).
