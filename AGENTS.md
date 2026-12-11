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
class ProductGrid(GridView[Product]):
    fields = ["name"]
```

Bad:

```python
class ProductGrid(GridView[Product]):
    fields = ("name",)
```

### Import layers

An Obox module may import its own layer and the layers above its row in this
table.

| Layer | Modules |
|---|---|
| 1. Core | `obox.core` and the Python standard library |
| 2. SQLAlchemy, Pydantic, and widgets | `obox.db`, `obox.schema`, `obox.widgets`, contrib models |
| 3. Model resources | `obox.resource`, `obox.query`, `obox.contrib.history.service` |
| 4. Model views | `obox.views` |
| 5. Apps | `obox.apps`, `obox.conf`, `obox.auth`, `obox.migrations`, `obox.cli`, contrib app configuration and auth services |
| 6. FastAPI | `obox.web`, `obox.testing`, contrib web modules |

Use concrete module paths for imports inside the framework. The top-level
`obox` exports are for application code. Run `just lint` to check this order
and imports under `TYPE_CHECKING`.
