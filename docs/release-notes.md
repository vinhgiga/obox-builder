# Release notes — 0.1.0

Obox uses `ModelResource` to share model CRUD, validation and access rules across
HTML and native FastAPI REST routes.

## Migration

1. Generate packages with `obox startapp`. Use `obox.register(Model)` for the
   default admin routes or declare resources on `AppConfig` for app-prefixed
   routes. Attach custom views and routers to FastAPI with a named permission.
2. Put shared validation, field selection and visibility on a `ModelResource`.
   Attach HTML customizations through `ModelViewSet` in `AppConfig.views` and
   REST customizations through `AppConfig.apis`.
3. Choose a surface using `views=None` or `api=None`. Direct registration
   uses the model class name under `/admin` and the table name under `/v0/admin`.
   A `Product` with table `product` uses `/admin/product` and `/v0/admin/product`.
   Declare `write_schema` once for both create and PATCH.
4. Replace staff checks with operation permissions assigned through roles.
   The current superuser flag supplies administrator access.
5. The project scaffold serves `/docs`, `/redoc`, and `/openapi.json` only while
   `DEBUG` is enabled. Obox protects FastAPI's generated docs routes with
   `site.view_api_docs` by default; pass `docs_permission=` to `Obox` to choose
   another permission. Set `DEBUG = False` in production to disable them.

### Forms, Grid and REST

- Use `Form[S]` with `field_options` for HTML controls and
  `ModelResource.create()` or `update()` for writes. Inline formsets and
  automatic ORM relationship selectors have been removed.
- Use `GridView` for registered HTML collections.
  Put query fields on the resource and bulk operations on application
  routes with their own permissions.
- Use `q`, `ordering` and a JSON `filter` for REST lists. The `:groups` route
  uses `group`. Query field names use Python casing. Use the action names
  `patch` and `delete` in `ModelApi` declarations.
- Use `@route` on `ModelApi` for custom resource endpoints with a
  `ctx: Context` parameter.
- A `ModelApi.permissions` entry now replaces the default model permission.
  To preserve both checks, change
  `{"delete": "shop.archive_product"}` to
  `{"delete": ("shop.delete_product", "shop.archive_product")}`.
  Use `PUBLIC` for anonymous reads.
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
