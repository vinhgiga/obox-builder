# ModelView

Set `name` and list the view classes in `routes`. The group uses one
`ModelResource` and mounts at `/<app>/<name>`. Use a lowercase identifier for
the app and group names.

```python
from fastapi import APIRouter

from obox.apps import AppConfig
from obox.views.generic import GridView, ModelView

from .resources import Products


class ProductGrid(GridView):
    field = ["name", "price"]
    sort = ["-price"]


actions = APIRouter()


@actions.get("/status", name="status")
async def status() -> dict[str, str]:
    return {"state": "ready"}


class ProductPages(ModelView):
    name = "products"
    routes = [ProductGrid, Products.as_view(actions=["list", "read"]), actions]


class CatalogConfig(AppConfig):
    name = "catalog"
    routes = [ProductPages]
```

`Products.as_view()` generates all five CRUD routes. Pass `actions` to select a
subset. A view class listed alongside the declaration replaces the default
for its action. The example above exposes these paths.

| Path | Permission |
| --- | --- |
| `/catalog/products` | `catalog.products.list` |
| `/catalog/products/{pk}` | `catalog.products.read` |
| `/catalog/products/status` | `catalog.products.status` |

The other default actions are `create` at `/new`, `update` at `/{pk}/edit`, and
`delete` at `/{pk}/delete` relative to the group. Native FastAPI routes keep
their endpoint signatures and dependencies. Obox derives the permission from
the route name. Use a qualified name such as `catalog.products.status` when
reversing custom routes with identical action names in different groups.

Register a [ModelApi](../api.md) alongside the view group to expose REST routes.
