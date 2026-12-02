# Start a project

```sh
uv init --bare
uv add obox-builder uvicorn
uv run obox startproject example
cd example
uv run obox migrate
uv run obox startapp products app/products
```

Add `"app.products.apps.ProductsConfig"`, printed by `startapp`, to
`INSTALLED_APPS` in `settings.py`. Save this SQLAlchemy model as
`app/products/models.py`.

```python
from decimal import Decimal

from obox import ModelResource
from obox.db import Base
from sqlalchemy import Numeric, String
from sqlalchemy.orm import Mapped, mapped_column


class Product(Base):
    __tablename__ = "product"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2))
```

In `app/products/apps.py`, declare and register a resource in `ready()`.

```python
from obox import ModelResource
from obox.apps import AppConfig
from .models import Product


class ProductResource(ModelResource[Product]):
    model = Product


class ProductsConfig(AppConfig):
    name = "app.products"

    def ready(self) -> None:
        self.register(ProductResource)
```

The registration exposes these HTML routes.

| Path | Purpose |
| --- | --- |
| `/products/product` | Browse products. |
| `/products/product/new` | Add a product. |
| `/products/product/{pk}` | Open the product's edit page. |
| `/products/product/{pk}/edit` | Edit a product. |
| `/products/product/{pk}/delete` | Confirm and submit deletion. |

The REST collection is `/v0/products/product`. Generated permissions use the
same app label and resource name, for example `products.product.list`.

Generate a model migration, review it, apply it and create an administrator.

```sh
uv run obox makemigrations products -m 'add product'
uv run obox migrate
uv run obox createsuperuser
uv run uvicorn main:app --reload
```

Apply generated migrations before running `makemigrations` again. It compares
models with the development database.

For unattended setup, supply `OBOX_SUPERUSER_PASSWORD` in the environment and
run `uv run obox createsuperuser --username admin --noinput`.

Sign in at `/auth/login` and open `/products/product`. See [ModelResource registration](features/register-resource.md)
to add shared validation and [access control](../features/access-control.md) to assign model permissions.
