# Start a project

```sh
uv add obox-builder uvicorn
uv run obox startproject example
cd example
uv run obox migrate
```

Create the `app/products/` directory inside `example/`. It can be a Python
namespace package, or you can add empty `__init__.py` files to `app/` and
`app/products/`. Save this SQLAlchemy model as `app/products/models.py`.

```python
from sqlalchemy import Numeric, String
from sqlalchemy.orm import Mapped, mapped_column
from decimal import Decimal
from obox.db import Base


class Product(Base):
    __tablename__ = "product"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2))
```

Save the following in `app/products/apps.py` and add
`"app.products.apps.ProductsConfig"` to `INSTALLED_APPS`.

```python
from obox.apps import AppConfig


class ProductsConfig(AppConfig):
    name = "app.products"
```

In the generated `main.py`, import the model and add the registration after
`Obox(app)`.

```python
from app.products.models import Product

obox.register(Product)
```

The registration exposes these HTML routes.

| Path | Purpose |
| --- | --- |
| `/admin/product` | Browse products. |
| `/admin/product/new` | Add a product. |
| `/admin/product/{pk}` | Open the product's edit page. |
| `/admin/product/{pk}/edit` | Edit a product. |
| `/admin/product/{pk}/delete` | Confirm and submit deletion. |

The REST collection is `/v0/admin/product`. To use app-prefixed URLs, declare a
resource in `AppConfig.views` and `AppConfig.apis`. With the `products` app
label, those routes are `/products/product` and `/v0/products/product`.

Generate a model migration, review it, apply it and create an administrator.

```sh
uv run obox makemigrations products -m 'add product'
uv run obox migrate
uv run obox createsuperuser
uv run uvicorn main:app --reload
```

For unattended setup, supply `OBOX_SUPERUSER_PASSWORD` in the environment and
run `uv run obox createsuperuser --username admin --noinput`.

Sign in at `/auth/login` and open `/admin/product`. See [ModelResource registration](features/register-resource.md)
to add shared validation and [access control](../features/access-control.md) to assign model permissions.
