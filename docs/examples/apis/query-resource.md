# Publish a REST resource

Configure query fields on the Resource so Grid and REST share them.

```python
from fastapi import FastAPI
from obox import ModelResource, Obox
from obox.api import ModelApi

from .models import Product


class Products(ModelResource[Product]):
    model = Product
    search_fields = ["name"]
    ordering_fields = ["name", "price"]


class ProductApi(ModelApi[Product]):
    resource = Products
    actions = ["list", "retrieve"]


app = FastAPI()
Obox(app)
app.include_router(ProductApi.as_router("/v0/admin/product"))
```

The collection is `/v0/admin/product` in this example. Append
`?q=lamp&ordering=-price` to search and sort. Use `limit`, `offset` and
`includeTotal=true` to page through the results. The complete
[query contract](../../reference/api.md#collection-parameters-and-response)
includes filters and grouping.
