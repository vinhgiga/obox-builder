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
