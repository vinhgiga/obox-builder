# Register a resource

Declare a shared `ModelResource` and select the HTML views and REST operations to expose.

## REST detail response

The default REST prefix is `/v0`. This example publishes a detail operation for
Chinook's `album` table.

```python
from obox import ModelResource
from obox.api import ModelApi
from obox.apps import AppConfig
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


class AlbumApi(ModelApi):
    name = "album"
    resource = AlbumResource
    operations = ["retrieve"]


class AlbumsConfig(AppConfig):
    name = "admin"
    apis = [AlbumApi]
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
    id: int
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
    schema = ProductInput
    search_fields = ["name"]
    ordering_fields = ["name", "price"]
    ordering = ["name"]
```

Declare the HTML classes in `ModelView.views` and REST operations in
`ModelApi.operations`. Register both in the app config.

```python
from obox.api import ModelApi
from obox.apps import AppConfig
from obox.views.generic import GridView, ModelView


class ProductGrid(GridView):
    field = ["name", "price"]


class ProductPages(ModelView):
    name = "products"
    resource = ProductResource
    views = [ProductGrid]


class ProductApi(ModelApi):
    name = "products"
    resource = ProductResource
    operations = ["list", "retrieve"]


class ProductsConfig(AppConfig):
    name = "catalog"
    views = [ProductPages]
    apis = [ProductApi]
```

The HTML collection is `/catalog/products` and the REST collection is
`/v0/catalog/products`. See the [custom REST route example](../apis/custom-action.md)
for actions beyond CRUD.

Set `fields` to a fixed projection for sensitive models. Override
`get_queryset(self)` to limit record visibility using `self.principal` before
lookup and pagination, `can(action, obj, actor)` for write rules and
`get_writable_fields(action, obj, actor)` to narrow writable fields.
`prepare_write(values, obj, actor)` runs after validation and can supply
trusted server values such as an owner ID.
