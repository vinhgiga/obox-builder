# Obox v0.1

Less code is better. Obox provides concise patterns for server-rendered CRUD and
REST APIs using FastAPI, asynchronous SQLAlchemy, Pydantic and Jinja2. Install
`obox-builder`; import `obox`. The target version is **0.1.0**.

Register a SQLAlchemy model once to publish authorized HTML and REST CRUD.

```sh
uv init --bare
uv add obox-builder uvicorn
uv run obox startproject example
cd example
uv run obox migrate
uv run obox startapp products app/products
```

```python
from obox import ModelResource
from app.products.models import Product


class ProductResource(ModelResource[Product]):
    model = Product


obox.register(ProductResource)
```

The generated `main.py` already creates `app` and `obox`. Define `Product` in
the scaffolded app, add its `AppConfig` to `INSTALLED_APPS`, and follow the
quickstart to generate the model migration and create an administrator. This
resource is available at `/admin/product` and `/v0/admin/product`.

Use `AppConfig.register()` for app-prefixed routes. Declare a `ModelResource`
to share field selection, validation and access rules between both surfaces.
Register a `ModelView` subclass to customize HTML with `GridView`, `DetailView`,
`CreateView`, `UpdateView` and `DeleteView` subclasses. Customize HTML form
controls with `Form.field_options` and render them in Jinja templates. Mount a
custom `ModelApi` router directly on FastAPI.

Native FastAPI routes declare a permission with `Depends(permission_required(...))`.
Administrators assign permissions through roles. Keep the ASGI lifespan enabled
so Obox validates route registration before serving requests.

See the [quickstart](docs/examples/quickstart.md), [registration examples](docs/examples/features/register-resource.md)
and [Python API](docs/reference/python-api.md).

For development:

```sh
uv sync --all-extras --group docs
pnpm install --frozen-lockfile
uv run mypy obox
uv run ruff check obox tests
uv run pyright
uv run lint-imports
uv run --group test-analytics pytest
pnpm lint
uv run --group docs zensical build --clean
```

PostgreSQL integration tests use `OBOX_TEST_DATABASE_URL`; the demo database is
never a test database.
The `test-analytics` group enables the optional pandas and Polars pivot cases.
