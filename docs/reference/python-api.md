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
| `from obox.views.generic import ModelView, GridView, ViewConfig, DetailView, CreateView, UpdateView, DeleteView, FormView, TemplateView` | Generated and standalone HTML views |
| `from obox.api import ModelApi, ApiRequest, ApiResponse, Context, PUBLIC, route, api_context` | Native FastAPI REST adapter, authorization and schemas |
| `from obox import forms` | Typed HTML forms and field controls |
| `from obox.db import atomic` | Async transaction boundary |

`Obox.register(target, *, slug=None)` accepts a `ModelResource` subclass or a
`ModelView` subclass. A `ModelView` declares its resource, optional `slug`, and
custom HTML views. Both default adapters are registered together; `slug`
overrides the shared suffix. `AppConfig.register()` accepts the same target and
optional slug from `ready()` and uses the app label as its service name. The
suffix defaults to the model class name in `snake_case`. Hyphens in URL slugs
become underscores in permission names. `components`, `routes`, `routers`,
`ui_prefix` and `api_prefix` configure the rest of the application.

`ModelResource` accepts a mapped `model`, optional Pydantic `write_schema`,
`fields`, `readonly_fields`, `ordering`, `page_size`, `lookup_field` and
`load_options`. Set `search_fields`, `ordering_fields`, `filter_fields` or
`group_fields` to constrain collection queries on both adapters. Override
`get_queryset()` for scoped reads and `can()` and `get_writable_fields()` for
write policy. `prepare_write()` can supply trusted values after validation.

`ModelView` groups a `resource` with `slug` and custom `list_view`,
`detail_view`, `create_view`, `update_view`, `delete_view`, and `history_view` classes.
`GridView` accepts `fields`, `page_size`, and `view`. Use `template_name` for
a custom layout. `CreateView` and `UpdateView` accept `form_class` and `fieldsets`.

`ModelApi` accepts `resource`, `prefix`, `actions`, `permissions`,
`dependencies`, `default_limit` and `max_limit`. Call
`ProductApi.as_router("/v0/product")` to mount a custom adapter.

`AppConfig.routes` maps static paths to `TemplateView` subclasses. Set the view's
`template_name`, `title`, and `component_names` on the class. Routes may set
`permission` and `menu`. Templates declare components at their use site with
`{{ component("package.module.Class") }}`. The supported literal options are
`key`, `title`, and `filters`.

`Obox(app)` protects FastAPI's generated `/docs`, `/redoc`, and `/openapi.json`
routes with `site.view_api_docs`. Set `docs_permission` to use another named
permission. The scaffold enables docs while `DEBUG` is on.

Use `Depends(permission_required("app.action_model", html=True))` on HTML
routes and omit `html=True` for REST routes. The dependency checks the named
permission and handles CSRF on unsafe cookie-authenticated requests.
