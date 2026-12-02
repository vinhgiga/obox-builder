# Register a resource

Register a `ModelResource` to expose its default HTML and REST CRUD routes.
The registration accepts a resource class or a `ModelView` class that binds a
resource to custom HTML views.

## REST detail response

The default REST prefix is `/v0`. A directly registered resource uses its
model's class name in `snake_case` under `/v0/admin`. For example, map
Chinook's `album` table:

```python
from obox import ModelResource
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Album(Base):
    __tablename__ = "album"

    album_id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str]
    artist_id: Mapped[int]


class AlbumResource(ModelResource[Album]):
    model = Album


obox.register(AlbumResource)
```

`GET /v0/admin/album/1` returns one detail record with camelCase JSON keys:

```json
{
  "albumId": 1,
  "title": "For Those About To Rock We Salute You",
  "artistId": 1
}
```

Use a shared Pydantic schema when both surfaces need the same validation.

```python
from decimal import Decimal

from obox import ModelResource
from pydantic import BaseModel, field_validator

from .models import Product


class ProductInput(BaseModel):
    name: str
    price: Decimal

    @field_validator("price")
    @classmethod
    def positive_price(cls, value: Decimal) -> Decimal:
        if value <= 0:
            raise ValueError("Enter a positive price.")
        return value


class ProductResource(ModelResource[Product]):
    model = Product
    fields = ["id", "name", "price"]
    write_schema = ProductInput
    search_fields = ["name"]
    ordering_fields = ["name", "price"]
    ordering = ["name"]
```

Register it at the root with `obox.register(ProductResource)`, or in
`AppConfig.ready()` for app-prefixed URLs.

```python
from obox.apps import AppConfig


class ProductsConfig(AppConfig):
    name = "app.products"
    label = "catalog"

    def ready(self) -> None:
        self.register(ProductResource)
```

The app-prefixed collections are `/catalog/product` and
`/v0/catalog/product`. Both use the model class name in `snake_case` by
default. A resource registration exposes both surfaces.

Customize the generated HTML by registering a `ModelView` subclass. It owns
the resource association, URL slug, and custom view classes.

```python
from obox.views.generic import CreateView, GridView, ModelView


class ProductGrid(GridView[Product]):
    fields = ["name", "price"]


class ProductCreate(CreateView[Product]):
    fieldsets = [("Details", {"fields": ["name", "price"]})]


class ProductPages(ModelView[Product]):
    resource = ProductResource
    slug = "products"
    list_view = ProductGrid
    create_view = ProductCreate


class ProductsConfig(AppConfig):
    name = "app.products"
    label = "catalog"

    def ready(self) -> None:
        self.register(ProductPages)
```

For direct registration, call `obox.register(ProductPages)`. To customize REST
routes, mount a `ModelApi` subclass separately. See the [custom REST route
example](../apis/custom-action.md).

Set `fields` to a fixed projection for sensitive models. Override
`get_queryset(self)` to limit record visibility using `self.principal` before
lookup and pagination, `can(action, obj, actor)` for write rules and
`get_writable_fields(action, obj, actor)` to narrow writable fields.
`prepare_write(values, obj, actor)` runs after validation and can supply
trusted server values such as an owner ID.
