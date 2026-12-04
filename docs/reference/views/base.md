# TemplateView

Import `TemplateView` from `obox.views.generic` and set `template_name` to a Jinja
template. Override `get(request)` to pass additional context. The request's
principal and async session are available as `self.ctx.principal` and
`self.ctx.session`.

```python
from fastapi import Request, Response

from obox.views.generic import TemplateView


class AboutView(TemplateView):
    template_name = "pages/about.html"

    async def get(self, request: Request) -> Response:
        return await self.render(request, title="About")
```

`render(request, **context)` provides `request`, `principal`, navigation, and
`csrf_token` to the template. Each request gets a view instance and a unit of
work. Use `request.path_params` for URL parameters and `request.url_for()` to
reverse a route.

Mount a standalone view with `app.include_router(AboutView.as_router("/about"))`.
Pass FastAPI authorization dependencies to `as_router()` for protected routes.
Use [ModelView](model-view.md) to mount generated CRUD pages.
