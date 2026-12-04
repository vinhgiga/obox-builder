# Python API

Use the [class-based view reference](views/index.md), [Model REST API](api.md),
[forms reference](forms.md), and [settings reference](settings.md) for behavior,
configuration, and extension hooks. This page summarizes the import paths and
registration signatures.

| Import | Purpose |
| --- | --- |
| `from obox import Obox, ModelResource, permission_required, setup` | FastAPI adapter, shared CRUD, route authorization and app loading |
| `from obox.apps import AppConfig` | Installed app configuration and declarative registration |
| `from obox.contrib import admin` | Direct model registration through `admin.site` |
| `from obox.routes import Route` | HTML route declarations that bind views and permissions |
| `from obox.components import Component` | Reusable component declarations |
| `from obox.views.generic import ModelView, GridView, DetailView, CreateView, UpdateView, DeleteView, FormView, TemplateView` | Generated and standalone HTML views |
| `from obox.api import ModelApi, ApiRequest, ApiResponse, Context, PUBLIC, api_context` | REST routes, authorization and schemas |
| `from obox import forms` | Typed HTML forms and field controls |
| `from obox.db import atomic` | Async transaction boundary |

`admin.site.register(target)` and `AppConfig.routes` accept mapped SQLAlchemy
models and `ModelResource`, `ModelView`, and `ModelApi` subclasses. A model or
resource publishes both HTML and REST routes. Its registered name comes from
the resource's `name` or the model's `__obox_name__`, with the model's
`snake_case` name as a fallback.

`ModelResource` accepts a mapped `model`, optional shared Pydantic `schema`,
`fields`, `readonly_fields`, `ordering`, `page_size`, `lookup_field` and
`load_options`. Set `search_fields`, `ordering_fields`, `filter_fields` or
`group_fields` to constrain collection queries on both adapters. Override
`get_queryset()` for scoped reads and `can()` and `get_writable_fields()` for
write policy. `prepare_write()` can supply trusted values after validation.

`ModelView` uses a required `name` and a sequence of `routes`. Register it in an
app to expose HTML at `/<app>/<name>`. Use `ModelResource.as_view()` for the
default CRUD routes or pass `actions` to select a subset. Use `GridView.field`
for visible columns and `form_class` on create and update views for custom forms.

Register `ModelApi` with `name` and `resource` to expose REST at
`/v0/<app>/<name>`. Set `operations` to select generated endpoints and `router`
to mount native FastAPI actions.

`AppConfig.routes` accepts `Route` declarations that bind paths to `TemplateView` subclasses. Set the view's
`template_name` on the class. Routes may set `permission` and `menu`. Templates declare components at their use site with
`{{ component("package.module.Class") }}`. The supported literal options are
`key`, `title`, and `filters`.

`Obox(app)` protects FastAPI's generated `/docs`, `/redoc`, and `/openapi.json`
routes with `site.view_api_docs`. Set `docs_permission` to use another named
permission. The scaffold enables docs while `DEBUG` is on.

Use `Depends(permission_required("app.action_model", html=True))` on HTML
routes and omit `html=True` for REST routes. The dependency checks the named
permission and handles CSRF on unsafe cookie-authenticated requests.
