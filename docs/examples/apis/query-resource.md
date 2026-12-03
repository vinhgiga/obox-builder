# Publish a REST resource

Configure query fields on the Resource so Grid and REST share them.

```python
from fastapi import FastAPI
from obox import ModelResource, Obox
from obox.contrib import admin

from .models import Product


class Products(ModelResource[Product]):
    model = Product
    search_fields = ["name"]
    ordering_fields = ["name", "price"]


admin.site.register(Products)
app = FastAPI()
Obox(app)
```

The collection is `/v0/admin/product` in this example. Append
`?q=lamp&ordering=-price` to search and sort. Use `limit`, `offset` and
`includeTotal=true` to page through the results. The complete
[query contract](../../reference/api.md#collection-parameters-and-response)
includes filters and grouping.
