# Changelog

## 0.1.0 — unreleased

- `obox startapp` creates an application package and prints its `INSTALLED_APPS`
  entry. Project directory names can include hyphens.
- Registered models expose HTML under `/admin` and REST under `/v0/admin`.
  Both slugs default to the model class name in `snake_case`. Set `slug` to
  override both.
- Registered resources default to `GridView` and `obox/generic/grid.html`.
- SQLite enforces foreign keys on runtime connections. Deleting a record still
  referenced by another returns 409.
- HTML collections resolve filter, sort, group, and search together. A JSON
  filter overrides flat filters. Invalid queries and invalid forms return `422`.
- HTML detail and edit lookups use `{pk}` and `ModelResource.lookup_field`.
  Detail pages show edit and delete links according to write permissions.
- Model REST lists now support bounded filters and sorting on readable fields,
  plus a `:groups` route with the same record scope and permissions as list.
- `ModelApi.permissions` replaces the default permission. Use a tuple to
  require every permission and `PUBLIC` for public reads. Declare custom
  actions on `ModelApi` with `@route`.
- `ModelResource.on_commit` and `Context.on_commit` schedule callbacks
  after a successful unit of work. Removed the unused `DomainEvent` class.
- REST search now splits on whitespace and requires every word to match a
  searchable field. A `None` field declaration infers eligible readable
  fields. An empty tuple disables the corresponding control.
- Oversized `limit` and `page_size` values are capped. Responses report the
  effective size.
- Replace `Page` with `AppConfig.routes` and template-owned component placement via
  `component("package.module.Class")`.
- Template component data routes now live under the owning app's UI prefix and
  require `<app>.components.access`, the component permission, and source policy.
- Route names use the `obox_route_<app>.<name>` namespace. Update reverse calls
  that referenced `obox_page_*` names.
- HTML forms and cookie-authenticated REST share the CSRF cookie and masked
  token. Send `X-CSRFToken` for REST writes. Sign-in rotates the cookie.
- Wheels store shared framework assets once and include compiled translations.
- Jinja macros render form controls configured with `kind` and `attrs`.
  Forms use field error messages. Widget classes, form prefixes, field error
  codes, and the `post_clean` hook were removed. `TreeChoiceField` remains
  available through the built-in template and validates submitted choices.
- Generated editors retain secondary save actions and URL prefills. Conditional
  fields and the GridView `view_name` override were removed.
- `HistoryView` now lives in `obox.contrib.activity.views`.
- Removed `/v0/meta` and `ModelApi.name_prefix`. Use
  `ModelApi.error_status_overrides` for custom domain error statuses.
- Reduced Python code in `obox/forms`, `obox/views`, and `obox/api.py` from
  2,732 to 2,134 lines while preserving GridView grouping, CSV, summaries, and
  list and gallery layouts.

### Redesign

Obox begins its current public contract as a native FastAPI and SQLAlchemy
toolkit. Install `obox-builder` and import `obox`. The earlier
`obox_builder` development changelog is available in the Git history.

- Settings use lazy uppercase configuration, OBOX_SETTINGS_MODULE, DATABASES,
  template configuration and REST API options. AppConfig owns discovery and
  startup order.
- HTML forms validate with Pydantic and expose cleaned data and field errors.
- Generic HTML views use per-request instances, native requests, unevaluated
  Select queries and standard object context. Invalid forms return 422 and
  successful writes redirect with 303.
- REST uses `ModelApi` and FastAPI routers. PUT replaces writable fields,
  PATCH updates supplied fields, and DELETE returns 204.
- Auth, files, activity, analytics, jobs, webhooks, and idempotency are available
  through `AppConfig` integration.
- Scaffold, demo, documentation, tests and package assets use the new contract.

This is a breaking redesign. Previous namespace, Settings dataclass, combined
ModelView/ModelApi/ModelSurface APIs, generic model inference, surface aliases and
public plugin lifecycle are removed.
See [migration guidance](docs/release-notes.md).
