# Coding standards

## Public re-exports

Import re-exported names directly and list them in `__all__`. Do not use a
redundant alias such as `Name as Name`.

Good:

```python
from obox.db.base import Base

__all__ = ["Base"]
```

Bad:

```python
from obox.db.base import Base as Base

__all__ = ["Base"]
```

Bad:

```python
from obox.db.base import Base as Base
```

## Configuration collections

Prefer lists for top-level configuration collections. Use tuples where an API
requires them or where they express structure, such as each `(title, options)`
fieldset pair or fields that should share a row. Inside a fieldset, `fields` is
a list unless a tuple groups fields on one row.

Good:

```python
class ProductGrid(GridView[Product]):
    fields = ["name"]


class ProductResource(ModelResource[Product]):
    search_fields = ["name"]
    ordering_fields = ["name", "price"]


class ProductCreate(CreateView[Product]):
    fieldsets = [
        ("Details", {"fields": ["name", "price"]}),
    ]
```

Bad:

```python
class ProductGrid(GridView[Product]):
    fields = ("name",)


class ProductResource(ModelResource[Product]):
    search_fields = ("name",)
    ordering_fields = ("name", "price")


class ProductCreate(CreateView[Product]):
    fieldsets = (("Details", {"fields": ("name", "price")}),)
```
