# Release notes — 0.1.0

Obox uses `ModelResource` to share model CRUD, validation and access rules across
HTML and native FastAPI REST routes.

## Migration

1. Generate packages with `obox startapp`. Declare a `ModelResource` and call
   `obox.register(Resource)` for the default admin routes, or use
   `AppConfig.register()` for app-prefixed routes. Attach custom routes to
   FastAPI with a named permission.
2. Put shared validation, field selection and visibility on a `ModelResource`.
   Register either the resource or a `ModelView` that binds custom HTML views
   with `self.register(Resource)` or `self.register(ProductPages)` in `ready()`.
3. Registration exposes both surfaces with the same slug, defaulting to the
   model class name in `snake_case`. A `ProductResource` registered directly
   uses `/admin/product` and `/v0/admin/product`. Declare `write_schema` once
   for both create and PATCH.
4. Assign generated CRUD permissions through roles using `service.resource.action`.
   Installed apps use their label, for example `shop.product.list`. Direct
   registration uses `admin`. Review existing role grants and token scopes as
   part of upgrading, especially when multiple apps used the same old grant.
5. The project scaffold serves `/docs`, `/redoc`, and `/openapi.json` only while
   `DEBUG` is enabled. Obox protects FastAPI's generated docs routes with
   `site.view_api_docs` by default; pass `docs_permission=` to `Obox` to choose
   another permission. Set `DEBUG = False` in production to disable them.

### Forms, Grid and REST

- Use `Form[S]` with `field_options` for HTML controls and
  `ModelResource.create()` or `update()` for writes. Inline formsets and
  automatic ORM relationship selectors have been removed. Set control kinds
  and attributes with `Field(kind=..., attrs=...)` and use the Jinja
  `render_field` macro in custom templates. Supply defaults through `initial`
  or `get_form()` and put conditional write rules in the input schema or resource.
- Use `GridView` for registered HTML collections.
  Put query fields on the resource and bulk operations on application
  routes with their own permissions.
- Use `q`, `ordering` and a JSON `filter` for REST lists. The `:groups` route
  uses `group`. Query field names use Python casing. Use the action names
  `patch` and `delete` in `ModelApi` declarations.
- Use `@route` on `ModelApi` for custom resource endpoints with a
  `ctx: Context` parameter. Use `error_status_overrides` to map domain errors
  to HTTP statuses. Generated route names use `obox:api:<prefix>:<action>`.
- A `ModelApi.permissions` entry now replaces the default model permission.
  To preserve both checks, change
  `{"delete": "shop.archive_product"}` to
  `{"delete": ("shop.delete_product", "shop.archive_product")}`.
  Use `PUBLIC` for anonymous reads.
- Resource schemas are available in OpenAPI. The `/v0/meta` endpoint was removed.
- Use `ModelResource.on_commit` or `Context.on_commit` for callbacks that
  run after a successful unit of work.
- Bind a resource to the request explicitly with
  `Products().bind(ctx.session, ctx.principal)` in code that used
  `ModelApi.get_resource(ctx)`.

Invalid registered HTML forms return 422 and successful writes redirect with
303. Use `csrfmiddlewaretoken` in HTML forms and `X-CSRFToken` for REST writes
authenticated by cookies. Both accept the same masked token. See
[access control](features/access-control.md#csrf-protection).

Framework static assets are served under `/_static/` relative to the UI prefix.
Use `STATIC_ROOT` to configure a directory for collected assets.

See the [quickstart](examples/quickstart.md) and [Python API](reference/python-api.md).
