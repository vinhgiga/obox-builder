# Best practices

- Less code is better
- Do not modify docs or README files unless explicitly requested by the user.

## Coding standards

### Public re-exports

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

### Configuration collections

Prefer lists for top-level configuration collections. Use tuples where an API
requires them or where they express structure, such as each `(title, options)`
fieldset pair or fields that should share a row.

Good:

```python
class ProductGrid(GridView):
    fields = ["name"]
```

Bad:

```python
class ProductGrid(GridView):
    fields = ("name",)
```
