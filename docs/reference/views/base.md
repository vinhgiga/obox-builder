# Base views

Import the base classes from `obox.views.generic`:

```python
from obox.views.generic import TemplateView, View
```

## `View`

`View` is the base for the built-in HTML views. Define a handler method for each
HTTP method the view accepts.

| Attribute or method | Description |
| --- | --- |
| `http_method_names` | Candidate handlers: `get`, `post`, `put`, `patch`, `delete`, `head`, and `options`. A method is allowed only when the view provides that handler. |
| `dependencies` | FastAPI dependencies applied to routes created with `as_route()`. Defaults to an empty sequence. |
| `csrf_protect` | Whether dispatch checks CSRF for unsafe requests. Defaults to `True`. |
| `check()` | Validate effective configuration when the view endpoint is created. Override and call `super().check()` when composing checks. |
| `reverse(name, **params)` | Resolve a named FastAPI route, including the ASGI root path. |

`as_view(**initkwargs)` returns a FastAPI endpoint. Initialization keywords must
name existing class attributes and cannot replace HTTP handler names. Each
request gets a view instance with its own request, URL parameters, and session.
Obox uses `get` for `HEAD` if the view has no `head` handler.

`as_route(router, path, *, name, initkwargs=None, dependencies=())` adds the
endpoint to an `APIRouter`. HTML routes are excluded from OpenAPI and use the
HTML error handler. Attach authorization dependencies when a standalone route
needs them.

### Context

`View` supplies `extra_context` and `get_context_data(**kwargs)`. The
base context contains `view` and `principal`, followed by the supplied keyword
values and `extra_context`. Override the method to add data; pass it through the
inheritance chain with `super()` when extending a view.

### Template rendering

| Attribute or method | Description |
| --- | --- |
| `template_name` | Template to render. Required unless `get_template_names()` is overridden. |
| `get_template_names()` | Return the candidate template names. |
| `render_to_response(context, **response_kwargs)` | Select a candidate template and render it with the request and context. |

Obox builds a Jinja2 environment from `TEMPLATE_DIRS`, installed app template
directories, and bundled templates. The render context includes `request`
and the masked `csrf_token` for HTML forms.

## `TemplateView`

`TemplateView.get()` renders the selected template using `get_context_data()`.

```python
class AboutView(TemplateView):
    template_name = "pages/about.html"
    extra_context = {"title": "About"}
```
