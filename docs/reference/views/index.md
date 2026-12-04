# HTML views

Obox renders Jinja templates through FastAPI. Configure a view class and
register it in an installed app or mount its router directly.

| Class | Purpose |
| --- | --- |
| `TemplateView` | Render a named template. |
| `GridView` | Render a paginated collection. |
| `DetailView` | Display one record. |
| `FormView` | Render a form and handle a validated submission. |
| `CreateView`, `UpdateView` | Write a record through its resource. |
| `DeleteView` | Confirm a deletion and delete the record. |
| `IndexView` | Render the list of installed apps available to the user. |
| `ModelView` | Mount CRUD screens and native FastAPI actions under a resource name. |

See [template views](base.md), [grid and detail](display.md),
[editing views](editing.md), and [model routes](model-view.md).

For a standalone page, mount the view with FastAPI. Add a permission dependency
for protected pages. The router registers GET and HEAD, plus POST if the view
supplies a POST handler. HTML writes require CSRF protection.

```python
from fastapi import Depends
from obox import permission_required

app.include_router(
    AboutView.as_router(
        "/about", dependencies=[Depends(permission_required("catalog.pages.about", html=True))]
    )
)
```
