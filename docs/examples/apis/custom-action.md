# Add a custom REST route

```python
from typing import Annotated

from fastapi import Depends
from obox.api import ApiResponse, Context, CrudApi, action, api_context
from obox.apps import AppConfig
from obox.contrib.jobs.services import enqueue


class SyncResult(ApiResponse):
    job_id: str


class ProductApi(CrudApi):
    name = "product"

    @action.post("/sync", permission="sync", status_code=202)
    async def sync(self, ctx: Annotated[Context, Depends(api_context())]) -> SyncResult:
        task = await enqueue(ctx.session, "products.sync")
        return SyncResult(job_id=str(task.id))


class ProductsConfig(AppConfig):
    name = "products"
    apis = [ProductApi]
```

Enable the jobs app and register the `products.sync` task. Add `ProductsConfig`
to `INSTALLED_APPS` to expose `POST /v0/products/product/sync`. You can
assign `products.product.sync` to roles.
