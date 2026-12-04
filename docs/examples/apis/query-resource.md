# Publish a REST resource

Configure query fields on the Resource so Grid and REST share them.

```python
from obox import ModelResource
from obox.api import ModelApi
from obox.apps import AppConfig

from .models import Product


class Products(ModelResource[Product]):
    model = Product
    search_fields = ["name"]
    ordering_fields = ["name", "price"]


class ProductApi(ModelApi):
    name = "product"
    resource = Products
    operations = ["list"]


class ProductsConfig(AppConfig):
    name = "products"
    apis = [ProductApi]
```

Install `ProductsConfig` to expose the collection at `/v0/products/product`. Append
`?q=lamp&ordering=-price` to search and sort. Use `limit`, `offset` and
`includeTotal=true` to page through the results. The complete
[query contract](../../reference/api.md#collection-parameters-and-response)
includes filters and grouping.
