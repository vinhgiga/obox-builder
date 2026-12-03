# Add a custom REST route

```python
from obox.api import ApiResponse, BaseApi, Context, ModelApi, action
from obox.apps import AppConfig
from obox.contrib.jobs.services import enqueue

from .resources import Products


class SyncResult(ApiResponse):
    job_id: str


class ProductSync(BaseApi):
    @action("POST", "/sync", permission="products.product.sync", status_code=202)
    async def sync(self, ctx: Context) -> SyncResult:
        task = await enqueue(ctx.session, "products.sync")
        return SyncResult(job_id=task.id)


class ProductApi(ModelApi):
    name = "product"
    apis = [ProductSync, Products.as_api()]


class ProductsConfig(AppConfig):
    name = "products"
    routes = [ProductApi]
```

Enable the jobs app and register the `products.sync` task. Add `ProductsConfig`
to `INSTALLED_APPS` to expose `POST /v0/products/product/sync`. You can
assign `products.product.sync` to roles.
