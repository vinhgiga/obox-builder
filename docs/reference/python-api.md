# Python API

Use the [class-based view reference](views/index.md), [Model REST API](api.md),
[forms reference](forms.md), and [settings reference](settings.md) for behavior,
configuration, and extension hooks. This page summarizes the import paths and
registration signatures.

| Import | Purpose |
| --- | --- |
| `from obox import Obox, ModelResource, permission_required, setup` | FastAPI adapter, shared CRUD, route authorization and app loading |
| `from obox.apps import AppConfig` | Installed app configuration and declarative registration |
| `from obox.routes import Route` | HTML route declarations that bind views and permissions |
| `from obox.components import Component` | Reusable component declarations |
| `from obox.views.generic import ModelView, GridView, DetailView, CreateView, UpdateView, DeleteView, FormView, TemplateView` | Generated and standalone HTML views |
| `from obox.api import CrudApi, ModelApi, action, ApiRequest, ApiResponse, Context, PUBLIC, api_context` | REST routes, authorization and schemas |
| `from obox import forms` | Typed HTML forms and field controls |
| `from obox.db import atomic` | Async transaction boundary |

`AppConfig.views` accepts `ModelView` classes and `Route` declarations.
`AppConfig.apis` accepts `CrudApi` and `ModelApi` classes. Each declaration uses
the app's `name` as its namespace.

`ModelResource` accepts a mapped `model`, optional shared Pydantic `schema`,
`fields`, `readonly_fields`, `ordering`, `page_size`, `lookup_field` and
`load_options`. Set `search_fields`, `ordering_fields`, `filter_fields` or
`group_fields` to constrain collection queries on both adapters. Override
`get_queryset()` for scoped reads and `can()` and `get_writable_fields()` for
write policy. `prepare_write()` can supply trusted values after validation.

Set `ModelView.name` and `resource` and list the view classes in `views`.
This exposes HTML at `/<app>/<name>`. Use `GridView.field` for visible columns
and `form_class` for custom create and update forms.

Use `CrudApi` for decorated actions and `ModelApi` with a `resource` and explicit
`operations` for CRUD. Both mount under `/v0/<app>/<name>` by default.

Use `Route` in `AppConfig.views` to bind a path to a `TemplateView` subclass.
Set `template_name` on the view, and set `permission` and `menu` on the route as needed.
Declare reusable components in `AppConfig.components`.

Instantiate `Obox(app)`, register host routes, then call `obox.check()` before
serving requests. Discovery loads `INSTALLED_APPS` and any configs passed to
`obox.add_app()` before discovery. The host's FastAPI lifespan awaits
`obox.startup()` before yielding and `obox.shutdown()` in its cleanup.
Configure docs and OpenAPI on the FastAPI app.

Use `Depends(permission_required("app.action_model", html=True))` on HTML
routes and omit `html=True` for REST routes. The dependency checks the named
permission and handles CSRF on unsafe cookie-authenticated requests.
