# Add a custom REST route

```python
from obox.api import ApiResponse, Context, ModelApi, action
from obox.contrib.jobs.services import enqueue

from .models import Product
from .resources import Products


class SyncResult(ApiResponse):
    job_id: str


class ProductApi(ModelApi[Product]):
    resource = Products

    @action("POST", "/sync", permission="products.product.sync", status_code=202)
    async def sync(self, ctx: Context) -> SyncResult:
        task = await enqueue(ctx.session, "products.sync")
        return SyncResult(job_id=task.id)
```

Enable the jobs app and register the `products.sync` task. Mount the custom
router with `app.include_router(ProductApi.as_router("/v0/admin/product"))`.
You can assign `products.product.sync` to roles. Keep it at a separate prefix
from any automatically registered resource routes.
